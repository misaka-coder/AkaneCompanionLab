"""OneBot attachment bytes and trusted NapCat cache access."""

from __future__ import annotations
import base64
import binascii
import re
from pathlib import Path
from typing import Any
import config
from companion_v01.materials.ingest.contracts import QQ_ATTACHMENT_DEFAULT_MAX_BYTES
from companion_v01.materials.kinds import STORAGE_KIND_ALIASES, STORAGE_KINDS, normalize_material_kind


class QQAttachmentSourcesMixin:
    """OneBot retrieval uses the state of QQAttachmentIngestService."""

    def _copy_from_onebot_cache(
        self,
        *,
        item: dict[str, Any],
        payload: dict[str, Any],
        target_path: Path,
        origin_name: str,
    ) -> Path | None:
        payload["_materialization_route"] = "onebot"
        supplied_token = str(payload.get("file") or payload.get("file_id") or "").strip()
        file_token = self._safe_file_token(supplied_token, allow_path_shape=True)
        if not file_token:
            fallback_name = Path(
                str(payload.get("origin_name") or origin_name or item.get("origin_name") or "").replace("\\", "/")
            ).name
            file_token = self._safe_file_token(fallback_name)
        if not file_token:
            return None

        kind = normalize_material_kind(
            item.get("kind") or payload.get("kind"),
            allowed=STORAGE_KINDS,
            fallback="file",
            aliases=STORAGE_KIND_ALIASES,
        )
        endpoints = ["/get_image"] if kind == "image" else []
        endpoints.append("/get_file")
        timeout = float(getattr(config, "QQ_ATTACHMENT_DOWNLOAD_TIMEOUT", 20.0) or 20.0)
        for endpoint in endpoints:
            action_result = self._onebot_transport.call(endpoint, {"file": file_token}, timeout=timeout)
            if not action_result.ok:
                continue
            data = action_result.data
            encoded_file = data.get("base64")
            if isinstance(encoded_file, str) and encoded_file:
                max_bytes = int(getattr(config, "QQ_ATTACHMENT_MAX_BYTES", QQ_ATTACHMENT_DEFAULT_MAX_BYTES) or 0)
                max_encoded_bytes = ((max_bytes + 2) // 3) * 4 if max_bytes > 0 else 0
                if max_encoded_bytes <= 0 or len(encoded_file) <= max_encoded_bytes:
                    try:
                        decoded_file = base64.b64decode(encoded_file, validate=True)
                    except (ValueError, binascii.Error):
                        decoded_file = b""
                    if decoded_file and (max_bytes <= 0 or len(decoded_file) <= max_bytes):
                        self._write_bytes_atomically(target_path=target_path, payload=decoded_file)
                        return target_path
            for key in ("path", "local_path", "file"):
                cached_path = str(data.get(key) or "").strip()
                if not cached_path:
                    continue
                source = self._resolve_trusted_onebot_cache_path(cached_path)
                if source is None:
                    continue
                self._copy_trusted_file(source=source, target_path=target_path)
                return target_path
        return None

    def _resolve_trusted_onebot_cache_path(self, value: Any) -> Path | None:
        raw_path = str(value or "").strip()
        if not raw_path:
            return None
        try:
            source = Path(raw_path).resolve(strict=True)
        except OSError:
            return None
        if not source.is_file():
            return None
        raw_roots = str(getattr(config, "QQ_ONEBOT_CACHE_ROOTS", "") or "")
        for raw_root in re.split(r"[;\r\n]+", raw_roots):
            root_text = raw_root.strip()
            if not root_text:
                continue
            try:
                root_candidate = Path(root_text)
                if not root_candidate.is_absolute():
                    continue
                root = root_candidate.resolve(strict=True)
                if not root.is_dir():
                    continue
                source.relative_to(root)
            except (OSError, ValueError):
                continue
            return source
        return None
