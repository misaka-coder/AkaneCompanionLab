from __future__ import annotations

from pathlib import Path
from typing import Any
import re
import tempfile
import time


class GeneratedFileStorageMixin:
    """Allocate and locate files inside the existing managed storage roots."""

    def absolute_path(self, generated: dict[str, Any]) -> Path:
        relpath = str(generated.get("storage_relpath") or "").strip()
        if not relpath:
            return self.base_dir
        relative_path = Path(relpath)
        if relative_path.is_absolute():
            return self.base_dir
        storage_roots = [self.base_dir, *self.legacy_base_dirs]
        fallback = self.base_dir
        for index, storage_root in enumerate(storage_roots):
            candidate = (storage_root / relative_path).resolve()
            try:
                candidate.relative_to(storage_root.resolve())
            except Exception:
                continue
            if index == 0:
                fallback = candidate
            if candidate.exists():
                return candidate
        return fallback

    def is_managed_storage_path(self, path: Path) -> bool:
        try:
            resolved = Path(path).resolve()
        except Exception:
            return False
        for storage_root in [self.base_dir, *self.legacy_base_dirs]:
            try:
                resolved.relative_to(storage_root.resolve())
                return True
            except Exception:
                continue
        return False

    def _build_output_path(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        title: str,
        output_format: str,
        timestamp: int,
    ) -> Path:
        if self.ensure_storage_ready is not None:
            self.ensure_storage_ready()
        local_time = time.localtime(timestamp)
        date_slug = time.strftime("%Y-%m-%d", local_time)
        time_slug = time.strftime("%H%M%S", local_time)
        readable_title = self._safe_filename(title)[:60] or "akane_output"
        date_dir = self.base_dir / date_slug
        try:
            date_dir.resolve(strict=False).relative_to(self.base_dir.resolve())
        except Exception:
            raise RuntimeError("generated output destination escaped the managed workspace") from None
        date_dir.mkdir(parents=True, exist_ok=True)
        # Reserve a namespace atomically, not merely a currently absent filename.
        # Every writer (including other processes sharing this root) owns its
        # directory before yielding to I/O. The final file itself stays absent
        # for writers that use exclusive creation or atomic replacement.
        output_dir = Path(tempfile.mkdtemp(prefix=f"{time_slug}_", dir=date_dir))
        return output_dir / f"{readable_title}.{output_format}"

    def _storage_relpath(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.base_dir)).replace("\\", "/")
        except ValueError:
            return str(path)

    def _safe_filename(self, value: Any) -> str:
        text = str(value or "").strip()
        text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text)
        text = re.sub(r"\s+", "_", text).strip("._ ")
        return text or "untitled"

    def _mime_type_for_format(self, output_format: str) -> str:
        return {
            "txt": "text/plain; charset=utf-8",
            "md": "text/markdown; charset=utf-8",
            "html": "text/html; charset=utf-8",
            "json": "application/json",
            "csv": "text/csv; charset=utf-8",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "pdf": "application/pdf",
            "png": "image/png",
            "srt": "application/x-subrip; charset=utf-8",
            "vtt": "text/vtt; charset=utf-8",
            "mp3": "audio/mpeg",
            "wav": "audio/wav",
            "flac": "audio/flac",
            "m4a": "audio/mp4",
            "aac": "audio/aac",
            "ogg": "audio/ogg",
            "opus": "audio/opus",
            "zip": "application/zip",
        }.get(output_format, "application/octet-stream")
