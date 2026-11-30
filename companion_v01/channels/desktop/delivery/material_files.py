"""Resolve desktop content requests to existing scoped material files."""

from __future__ import annotations
from pathlib import Path
from typing import Any

DESKTOP_PET_AUDIO_EXTENSIONS = {"mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "webm"}


class DesktopMaterialFilesMixin:
    """Return real files for the desktop HTTP/transfer boundary."""

    def resolve_desktop_pet_audio_attachment(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        target: str,
    ) -> tuple[dict[str, Any], Path] | None:
        service = self._get_attachment_inbox_service()
        if service is None:
            return None
        item = service.resolve_attachment(
            profile_user_id=profile_user_id,
            session_id=session_id,
            target=target,
            kind="audio",
        )
        if not item or str(item.get("status") or "") != "ready" or str(item.get("kind") or "") != "audio":
            return None
        source_path = service.resolve_storage_path(item)
        if source_path is None:
            return None
        return item, source_path

    def resolve_desktop_pet_generated_audio(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        target: str,
    ) -> tuple[dict[str, Any], Path] | None:
        service = self._get_generated_file_service()
        if service is None:
            return None
        item = service._resolve_generated_file(
            profile_user_id=profile_user_id,
            session_id=session_id,
            target=target,
        )
        if not item or str(item.get("status") or "") != "ready":
            return None
        path = service.absolute_path(item)
        if not path.exists() or not path.is_file():
            return None
        ext = (
            str(item.get("file_ext") or item.get("output_format") or path.suffix.lstrip("."))
            .strip()
            .lower()
            .lstrip(".")
        )
        mime_type = str(item.get("mime_type") or "").strip().lower()
        if ext not in DESKTOP_PET_AUDIO_EXTENSIONS and not mime_type.startswith("audio/"):
            return None
        return item, path

    def resolve_desktop_pet_attachment_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        target: str,
    ) -> tuple[dict[str, Any], Path] | None:
        service = self._get_attachment_inbox_service()
        if service is None:
            return None
        item = service.resolve_attachment(
            profile_user_id=profile_user_id,
            session_id=session_id,
            target=target,
            kind="any",
        )
        if not item or str(item.get("status") or "") != "ready":
            return None
        source_path = service.resolve_storage_path(item)
        if source_path is None or not source_path.exists() or not source_path.is_file():
            return None
        return item, source_path

    def resolve_desktop_pet_generated_file(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        target: str,
    ) -> tuple[dict[str, Any], Path] | None:
        service = self._get_generated_file_service()
        if service is None:
            return None
        item = service._resolve_generated_file(
            profile_user_id=profile_user_id,
            session_id=session_id,
            target=target,
        )
        if not item or str(item.get("status") or "") != "ready":
            return None
        path = service.absolute_path(item)
        if not path.exists() or not path.is_file():
            return None
        return item, path
