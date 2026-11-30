"""Trusted attachment materialization and host-private QQ retrieval sources."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from .contracts import AttachmentMaterializationError


logger = logging.getLogger("akane.attachment_ingest")


class AttachmentSourcesMixin:
    """Methods use the state owned by AttachmentIngestService."""

    def _safe_private_source_url(self, value: Any) -> str:
        url = str(value or "").strip()
        if not url or len(url) > 4096 or any(ord(char) < 32 for char in url):
            return ""
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        return url

    def _mark_private_source_attempt(
        self,
        *,
        item: dict[str, Any],
        payload: dict[str, Any],
        status: str,
        timestamp: int,
        reason: str = "",
        clear_locator: bool = False,
    ) -> None:
        if not bool(payload.get("_private_source_registered")):
            return
        try:
            self.store.mark_attachment_private_source_attempt(
                profile_user_id=str(item.get("profile_user_id") or ""),
                session_id=str(item.get("session_id") or ""),
                attachment_id=str(item.get("attachment_id") or ""),
                route=str(payload.get("_materialization_route") or "unavailable"),
                status=status,
                reason=reason,
                clear_locator=clear_locator,
                timestamp=timestamp,
            )
        except Exception as exc:
            logger.warning(
                "attachment private source attempt update failed: attachment_id=%s status=%s error_type=%s",
                str(item.get("attachment_id") or ""),
                str(status or ""),
                type(exc).__name__,
            )

    def _materialize_attachment_file(
        self,
        *,
        item: dict[str, Any],
        payload: dict[str, Any],
        trusted_local_source: Path | None = None,
    ) -> Path | None:
        workspace_uri = str(payload.get("workspace_uri") or "").strip()
        if workspace_uri:
            payload["_materialization_route"] = "managed_copy"
            if self.workspace_uri_resolver is None:
                raise RuntimeError("workspace file resolver is unavailable")
            source_path = self.workspace_uri_resolver(workspace_uri)
            if source_path is None or not source_path.exists() or not source_path.is_file():
                raise FileNotFoundError(workspace_uri)
            return source_path
        if trusted_local_source is not None:
            source = Path(trusted_local_source)
            if not source.exists() or not source.is_file():
                raise AttachmentMaterializationError("attachment_trusted_local_missing")
            # A retry already owns this validated copy. Do not allocate another
            # name and strand the previous bytes when processing fails again.
            # Other local imports still need their own independently owned copy.
            managed_source = self._resolve_managed_retry_source(item)
            if managed_source is not None and source.resolve() == managed_source:
                payload["_materialization_route"] = "managed_copy"
                return managed_source
        if self.ensure_storage_ready is not None:
            self.ensure_storage_ready()
        origin_name = self._clean_filename(
            payload.get("origin_name")
            or payload.get("name")
            or payload.get("file")
            or payload.get("filename")
            or item.get("origin_name")
            or ""
        )
        suffix = self._guess_suffix(origin_name=origin_name, payload=payload, kind=str(item.get("kind") or "file"))
        target_dir = self._workspace_date_dir(item)
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            target_dir.resolve().relative_to(self.base_dir.resolve())
        except Exception:
            raise RuntimeError("attachment destination escaped the managed workspace") from None
        handle = self._safe_path_part(item.get("attachment_handle") or item.get("attachment_id"))
        target_path = self._available_attachment_path(
            target_dir=target_dir,
            handle=handle,
            origin_name=origin_name,
            suffix=suffix,
        )
        try:
            target_path.resolve(strict=False).relative_to(self.base_dir.resolve())
        except Exception:
            raise RuntimeError("attachment destination escaped the managed workspace") from None

        if trusted_local_source is not None:
            payload["_materialization_route"] = "managed_copy"
            source = Path(trusted_local_source)
            if not source.exists() or not source.is_file():
                raise AttachmentMaterializationError("attachment_trusted_local_missing")
            self._copy_trusted_file(source=source, target_path=target_path, enforce_max_bytes=False)
            return target_path

        cached_source = (
            self.source_fetcher(
                item=item,
                payload=payload,
                target_path=target_path,
                origin_name=origin_name,
            )
            if self.source_fetcher is not None
            else None
        )
        if cached_source is not None:
            return cached_source

        url = str(payload.get("url") or "").strip()
        if url:
            payload["_materialization_route"] = "remote_url"
            self._download_to_path(url=url, target_path=target_path)
            return target_path
        return None

    def _safe_file_token(self, value: Any, *, allow_path_shape: bool = False) -> str:
        token = str(value or "").strip()
        if not token or len(token) > 512 or any(ord(char) < 32 for char in token):
            return ""
        if not allow_path_shape and ("/" in token or "\\" in token or ":" in token):
            return ""
        if token in {".", ".."}:
            return ""
        return token
