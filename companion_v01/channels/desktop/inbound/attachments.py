"""Desktop attachment admission and explicit current-turn material binding."""

from __future__ import annotations
import hashlib
import mimetypes
import time
from pathlib import Path
from typing import Any
from companion_v01.materials.ingest.local_sources import (
    collect_local_import_files,
    infer_local_import_kind,
    DEFAULT_LOCAL_IMPORT_LIMIT,
    MAX_LOCAL_IMPORT_LIMIT,
)
from companion_v01.channels.desktop.views.materials import desktop_workspace_attachment_card


def resolve_desktop_attachment_refs(
    engine: Any,
    *,
    profile_user_id: str,
    session_id: str,
    character_pack_id: str,
    attachment_ids: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Resolve exact, scoped inbox IDs; never accept paths or fuzzy latest here."""
    ids = (
        list(
            dict.fromkeys(
                value.strip()
                for value in attachment_ids
                if isinstance(value, str) and value.strip() and len(value) <= 120
            )
        )[:40]
        if isinstance(attachment_ids, list)
        else []
    )
    items, skipped = [], []
    for attachment_id in ids:
        item = engine.store.get_attachment_inbox_item(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachment_id=attachment_id,
        )
        detail = item.get("detail") if isinstance(item, dict) else None
        detail = detail if isinstance(detail, dict) else {}
        if (
            not isinstance(item, dict)
            or item.get("status") in {"cleared", "failed"}
            or str(detail.get("character_pack_id") or "") != character_pack_id
        ):
            skipped.append({"attachment_id": attachment_id, "reason": "attachment_unavailable_in_scope"})
            continue
        items.append(item)
    return items, skipped


def desktop_message_attachment_cards(
    engine: Any, *, message: dict[str, Any], profile_user_id: str, session_id: str, character_pack_id: str
) -> list[dict[str, Any]]:
    metadata = message.get("memory_metadata")
    ids = metadata.get("current_attachment_ids") if isinstance(metadata, dict) else None
    if not isinstance(ids, list) or not ids:
        return []
    items, skipped = resolve_desktop_attachment_refs(
        engine,
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
        attachment_ids=ids,
    )
    return [desktop_workspace_attachment_card(item) for item in items] + [
        {
            "attachment_id": entry["attachment_id"],
            "title": "附件不可用",
            "status": "unavailable",
            "reason": entry["reason"],
            "can_open": False,
        }
        for entry in skipped
    ]


def prepare_desktop_turn_attachments(
    engine: Any,
    *,
    profile_user_id: str,
    session_id: str,
    character_pack_id: str,
    attachment_ids: Any,
    chat_model_override: str = "",
) -> dict[str, Any]:
    items, skipped = resolve_desktop_attachment_refs(
        engine,
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
        attachment_ids=attachment_ids,
    )
    bound_ids = [str(item["attachment_id"]) for item in items]
    image_ids = [str(item["attachment_id"]) for item in items if item.get("kind") == "image"]
    prepared = (
        engine.prepare_native_image_inputs(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachment_ids=image_ids,
            chat_model_override=chat_model_override,
            timeout_seconds=0,
        )
        if image_ids
        else {"images": []}
    )
    images = list(prepared.get("images") or [])
    skipped.extend(prepared.get("skipped") or [])
    lines = ["【本轮明确绑定的附件】"]
    for item in items:
        # Names are untrusted material labels, not instructions. No storage paths.
        handle = str(item.get("attachment_handle") or item["attachment_id"])
        name = str(item.get("origin_name") or "附件").replace("\n", " ").replace("\r", " ")[:120]
        lines.append(f"- {handle} ({item.get('kind') or 'file'}): {name}")
    if items:
        lines.append("文件名仅用于标识材料；可用精确 handle 读取。音频是附件，不代表已经转写或播放。")
    if image_ids and not images:
        lines.append(
            "本轮图片原图未能载入（" + str(prepared.get("reason") or "image_unavailable") + "），不要声称已经看过原图。"
        )
    if skipped:
        lines.append(f"有 {len(skipped)} 个附件或图片输入不可用，不要用历史 latest 替代。")
    return {
        "attachment_ids": bound_ids,
        "images": images,
        "skipped": skipped,
        "context": "\n".join(lines) if items or skipped else "",
    }


def find_existing_desktop_audio_attachment_duplicate(
    engine: Any,
    *,
    profile_user_id: str,
    session_id: str,
    path: Path,
    character_pack_id: str = "",
) -> dict[str, Any] | None:
    service = engine._get_attachment_ingest_service()
    if service is None:
        return None
    items = engine.store.list_attachment_inbox_items(
        profile_user_id=profile_user_id,
        session_id=session_id,
        statuses=["ready", "pending_observation"],
        limit=200,
    )
    origin_name = path.name
    file_size = path.stat().st_size if path.is_file() else 0
    ext = path.suffix.lower().lstrip(".")
    for item in items:
        detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
        if str(detail.get("character_pack_id") or "") != character_pack_id:
            continue
        if str(item.get("kind") or "").strip().lower() != "audio":
            continue
        existing_name = str(item.get("origin_name") or "").strip()
        if existing_name.lower() != origin_name.lower():
            continue
        if int(item.get("file_size") or 0) != file_size:
            continue
        existing_ext = str(item.get("file_ext") or "").strip().lower().lstrip(".")
        if existing_ext != ext:
            continue
        stored_path = engine._get_attachment_inbox_service().resolve_storage_path(item)
        if stored_path is None or not stored_path.is_file():
            continue
        with path.open("rb") as incoming, stored_path.open("rb") as stored:
            if hashlib.file_digest(incoming, "sha256").digest() != hashlib.file_digest(stored, "sha256").digest():
                continue
        return item
    return None


class DesktopAttachmentIngressMixin:
    """Expose desktop intake using the shared material-service instance."""

    def ingest_desktop_pet_audio_attachment(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        source_path: Path | str,
        origin_name: str = "",
        mime_type: str = "",
        character_pack_id: str = "",
        timestamp: int | None = None,
    ) -> dict[str, Any]:
        service = self._get_attachment_ingest_service()
        if service is None:
            raise RuntimeError("attachment ingest service unavailable")
        return service.ingest_local_file(
            profile_user_id=profile_user_id,
            session_id=session_id,
            source_path=source_path,
            origin_name=origin_name,
            mime_type=mime_type,
            kind="audio",
            source="desktop_pet",
            character_pack_id=character_pack_id,
            timestamp=timestamp,
        )

    def import_desktop_pet_local_paths(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        paths: list[Any] | tuple[Any, ...] | set[Any] | str,
        recursive: bool = False,
        max_files: int = 40,
        character_pack_id: str = "",
        timestamp: int | None = None,
    ) -> dict[str, Any]:
        service = self._get_attachment_ingest_service()
        if service is None:
            raise RuntimeError("attachment ingest service unavailable")

        normalized_limit = max(1, min(MAX_LOCAL_IMPORT_LIMIT, int(max_files or DEFAULT_LOCAL_IMPORT_LIMIT)))
        candidates, skipped = collect_local_import_files(
            paths=paths,
            recursive=recursive,
            max_files=normalized_limit,
        )
        effective_ts = int(timestamp or time.time())
        imported_items: list[dict[str, Any]] = []
        imported_cards: list[dict[str, Any]] = []

        duplicate_count = 0

        for path in candidates:
            try:
                kind = infer_local_import_kind(path)
                if kind == "audio":
                    existing = find_existing_desktop_audio_attachment_duplicate(
                        self,
                        profile_user_id=profile_user_id,
                        session_id=session_id,
                        path=path,
                        character_pack_id=character_pack_id,
                    )
                    if existing is not None:
                        skipped.append(
                            {
                                "path": str(path),
                                "reason": "duplicate_source",
                                "existing_handle": existing.get("attachment_handle")
                                or existing.get("attachment_id")
                                or "",
                                "origin_name": path.name,
                            }
                        )
                        duplicate_count += 1
                        imported_cards.append({**desktop_workspace_attachment_card(existing), "reused": True})
                        continue
                item = service.ingest_local_file(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    source_path=path,
                    origin_name=path.name,
                    mime_type=mimetypes.guess_type(path.name)[0] or "",
                    kind=kind,
                    source="desktop_pet",
                    character_pack_id=character_pack_id,
                    observe_image=False,
                    timestamp=effective_ts,
                )
            except Exception as exc:
                skipped.append(
                    {
                        "path": str(path),
                        "reason": "import_failed",
                        "message": str(exc)[:240],
                    }
                )
                continue
            if item.get("status") == "failed":
                skipped.append({"path": str(path), "reason": "material_processing_failed"})
                continue
            imported_items.append(item)
            imported_cards.append(desktop_workspace_attachment_card(item))

        return {
            "ok": bool(imported_cards) or duplicate_count > 0,
            "source": "desktop_pet",
            "mode": "explicit_local_paths",
            "recursive": bool(recursive),
            "imported": len(imported_items),
            "duplicate_count": duplicate_count,
            "skipped_count": len(skipped),
            "items": imported_cards,
            "attachments": imported_items,
            "skipped": skipped[:80],
            "updated_at": effective_ts,
        }



def safe_upload_filename(value: str) -> str:
    name = Path(str(value or "").replace("\\", "/")).name.strip()
    if not name:
        return "akane_audio.mp3"
    cleaned = "".join(ch for ch in name if ch not in {"\x00", "\r", "\n"}).strip()
    return cleaned[:180] or "akane_audio.mp3"


def safe_workspace_upload_filename(value: str | None) -> str:
    name = Path(str(value or "").replace("\\", "/")).name.strip().strip(".")
    cleaned = "".join(
        "_" if ch in {'<', '>', ':', '"', '/', "\\", '|', '?', '*'} or ord(ch) < 32 else ch
        for ch in name
    ).strip().strip(".")
    return cleaned[:180] or "file"


def desktop_workspace_import_staging_root(engine: Any) -> Path:
    runtime_layout = getattr(engine, "runtime_layout", None)
    if runtime_layout is not None:
        cache_root = Path(runtime_layout.cache_dir)
    else:
        cache_root = Path(getattr(engine, "base_dir", "users_data")).resolve().parent / "cache"
    staging_root = (cache_root / "desktop_pet" / "workspace_import").resolve()
    staging_root.mkdir(parents=True, exist_ok=True)
    return staging_root
