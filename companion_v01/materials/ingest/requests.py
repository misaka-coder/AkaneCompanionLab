"""Local and workspace material admission and shared provenance."""

from __future__ import annotations

from ...conversation.private.scope import private_asset_scope

import logging
import mimetypes
import time
from pathlib import Path
from typing import Any
from .contracts import AUDIO_MEDIA_SUFFIXES
from ..kinds import STORAGE_KIND_ALIASES, STORAGE_KINDS, normalize_material_kind


logger = logging.getLogger("akane.attachment_ingest")


class AttachmentIngestCallsMixin:
    """Methods use the state owned by AttachmentIngestService."""

    @private_asset_scope
    def ingest_local_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        source_path: Path | str,
        origin_name: str = "",
        mime_type: str = "",
        kind: str = "",
        source: str = "local",
        character_pack_id: str = "",
        observe_image: bool = True,
        timestamp: int | None = None,
    ) -> dict[str, Any]:
        """Synchronously copy a trusted local file into the attachment inbox."""

        effective_ts = int(timestamp or time.time())
        local_path = Path(source_path)
        if not local_path.exists() or not local_path.is_file():
            raise FileNotFoundError(str(local_path))

        clean_name = self._clean_filename(origin_name or local_path.name)
        guessed_mime = str(mime_type or mimetypes.guess_type(clean_name or str(local_path))[0] or "").strip()
        suffix = local_path.suffix.lower() or Path(clean_name).suffix.lower()
        normalized_kind = normalize_material_kind(kind, allowed=STORAGE_KINDS, fallback="file", aliases=STORAGE_KIND_ALIASES)
        if not kind:
            normalized_kind = "audio" if suffix in AUDIO_MEDIA_SUFFIXES or guessed_mime.startswith("audio/") else "file"

        item = self.attachment_service.create_pending(
            profile_user_id=profile_user_id,
            session_id=session_id,
            source=str(source or "local").strip() or "local",
            kind=normalized_kind,
            origin_name=clean_name,
            mime_type=guessed_mime,
            file_ext=suffix,
            file_size=local_path.stat().st_size,
            source_event_id="",
            source_message_id="",
            detail=self._material_context_detail(character_pack_id=character_pack_id),
            timestamp=effective_ts,
        )
        self._process_attachment(
            item,
            {
                "origin_name": clean_name,
                "mime_type": guessed_mime,
                "file_ext": suffix,
                "kind": normalized_kind,
                "character_pack_id": character_pack_id,
                "_observe_image": bool(observe_image),
            },
            effective_ts,
            trusted_local_source=local_path,
        )
        return (
            self.store.get_attachment_inbox_item(
                profile_user_id=profile_user_id,
                session_id=session_id,
                attachment_id=str(item.get("attachment_id") or ""),
            )
            or item
        )

    @private_asset_scope
    def register_workspace_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        workspace_uri: str,
        character_pack_id: str = "",
        timestamp: int | None = None,
    ) -> dict[str, Any]:
        normalized_uri = str(workspace_uri or "").strip()
        if not normalized_uri.lower().startswith("workspace:"):
            raise ValueError("workspace registration requires a workspace:/ URI")
        if self.workspace_uri_resolver is None:
            raise RuntimeError("workspace file resolver is unavailable")
        source_path = self.workspace_uri_resolver(normalized_uri)
        if source_path is None or not source_path.exists() or not source_path.is_file():
            raise FileNotFoundError(normalized_uri)

        effective_ts = int(timestamp or time.time())
        mime_type = str(mimetypes.guess_type(source_path.name)[0] or "").strip()
        file_ext = source_path.suffix.lower()
        kind = self._infer_local_kind(source_path=source_path, mime_type=mime_type)
        existing = self.store.get_attachment_inbox_item_by_storage_relpath(
            profile_user_id=profile_user_id,
            session_id=session_id,
            storage_relpath=normalized_uri,
            statuses=["ready", "pending_observation", "failed"],
        )
        if existing is not None and str(existing.get("status") or "") == "pending_observation":
            return {
                "status": "already_registered",
                "workspace_uri": normalized_uri,
                "item": existing,
            }

        if existing is None:
            item = self.attachment_service.create_pending(
                profile_user_id=profile_user_id,
                session_id=session_id,
                source="workspace",
                kind=kind,
                origin_name=self._clean_filename(source_path.name),
                mime_type=mime_type,
                file_ext=file_ext,
                file_size=source_path.stat().st_size,
                storage_relpath=normalized_uri,
                detail=self._material_context_detail(character_pack_id=character_pack_id),
                timestamp=effective_ts,
            )
            registration_status = "registered"
        else:
            item = (
                self.store.update_attachment_inbox_item(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    attachment_id=str(existing.get("attachment_id") or ""),
                    status="pending_observation",
                    short_hint="正在重新读取这个工作区文件。",
                    detail=self._merge_item_detail(
                        existing,
                        self._material_context_detail(character_pack_id=character_pack_id),
                    ),
                    error_message="",
                    mime_type=mime_type,
                    file_ext=file_ext,
                    file_size=source_path.stat().st_size,
                    storage_relpath=normalized_uri,
                    updated_at=effective_ts,
                )
                or existing
            )
            registration_status = "refreshed"

        self._process_attachment(
            item,
            {
                "workspace_uri": normalized_uri,
                "origin_name": source_path.name,
                "mime_type": mime_type,
                "file_ext": file_ext,
                "kind": kind,
                "character_pack_id": character_pack_id,
            },
            effective_ts,
        )
        latest = (
            self.store.get_attachment_inbox_item(
                profile_user_id=profile_user_id,
                session_id=session_id,
                attachment_id=str(item.get("attachment_id") or ""),
            )
            or item
        )
        return {
            "status": registration_status,
            "workspace_uri": normalized_uri,
            "item": latest,
        }

    def _merge_item_detail(self, item: dict[str, Any], detail: dict[str, Any] | None) -> dict[str, Any]:
        base = item.get("detail") if isinstance(item.get("detail"), dict) else {}
        merged = dict(base)
        if isinstance(detail, dict):
            merged.update(detail)
        return merged

    def _material_context_detail(self, *, character_pack_id: str = "") -> dict[str, Any]:
        text = str(character_pack_id or "").strip()
        return {"character_pack_id": text[:120]} if text else {}

    def _with_material_context_detail(
        self,
        detail: dict[str, Any] | None,
        *,
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        merged = dict(detail) if isinstance(detail, dict) else {}
        merged.update(self._material_context_detail(character_pack_id=character_pack_id))
        return merged
