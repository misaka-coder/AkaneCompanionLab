"""Images for AttachmentInboxService."""

from __future__ import annotations

from ...conversation.private.scope import private_asset_scope

import base64
import mimetypes
import time
from dataclasses import replace
from typing import Any
from .images import sniff_supported_image_media_type
from .image_normalize import (
    ImageSource,
    OptimizeLimits,
    detect_unsupported_container,
    image_load_notice,
    optimize_set,
)
from companion_v01.materials.references.image_sources import attachment_image_source_metadata
from ..inbox.contracts import NATIVE_IMAGE_MEDIA_TYPES


class AttachmentImagesMixin:
    @private_asset_scope
    def build_native_image_inputs(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        attachment_ids: list[str],
        timeout_seconds: float = 8.0,
        max_count: int = 5,
        max_bytes_per_image: int = 8 * 1024 * 1024,
        max_total_bytes: int = 20 * 1024 * 1024,
        optimize_limits: OptimizeLimits | None = None,
        detail: str = "auto",
    ) -> dict[str, Any]:
        normalized_ids = list(
            dict.fromkeys(str(item or "").strip() for item in attachment_ids or [] if str(item or "").strip())
        )
        image_limit = max(1, min(5, int(max_count or 5)))
        per_image_limit = max(128 * 1024, int(max_bytes_per_image or 0))
        total_limit = max(per_image_limit, int(max_total_bytes or 0))
        deadline = time.time() + max(0.0, min(30.0, float(timeout_seconds or 0.0)))
        latest: dict[str, dict[str, Any]] = {}

        while normalized_ids:
            latest = self._load_attachment_items_by_id(
                profile_user_id=profile_user_id,
                session_id=session_id,
                attachment_ids=normalized_ids,
            )
            waiting = False
            for attachment_id in normalized_ids:
                item = latest.get(attachment_id)
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("kind") or "").strip().lower()
                if kind in {"file", "document"}:
                    # File segments may contain images. The materializer commits
                    # storage and byte-verified kind together; don't decide from
                    # the initial filename/MIME while that operation is pending.
                    if item.get("status") == "pending_observation" and not item.get("storage_relpath"):
                        waiting = True
                        break
                    continue
                if kind != "image":
                    continue
                source_path = self._resolve_storage_path(item)
                if source_path is not None and source_path.exists() and source_path.is_file():
                    continue
                if str(item.get("status") or "").strip().lower() not in {"failed", "cleared"}:
                    waiting = True
                    break
            if not waiting or time.time() >= deadline:
                break
            time.sleep(min(0.2, max(0.0, deadline - time.time())))

        limits = optimize_limits or OptimizeLimits()
        if max_bytes_per_image:
            limits = replace(limits, max_output_bytes=max(64 * 1024, int(max_bytes_per_image)))
        # Raw admission uses the input bound, not the output ceiling: a large
        # photograph must reach the optimizer instead of being rejected for a
        # limit the optimizer exists to satisfy.
        input_limit = max(128 * 1024, int(limits.max_input_bytes or 0))
        total_limit = max(input_limit, int(max_total_bytes or 0))

        sources: list[ImageSource] = []
        by_id: dict[str, dict[str, Any]] = {}
        skipped: list[dict[str, str]] = []
        admitted_bytes = 0
        for attachment_id in normalized_ids:
            item = latest.get(attachment_id)
            if not isinstance(item, dict):
                skipped.append({"attachment_id": attachment_id, "reason": "missing_attachment"})
                continue
            if str(item.get("kind") or "").strip().lower() != "image":
                continue
            if len(sources) >= image_limit:
                skipped.append({"attachment_id": attachment_id, "reason": "image_count_limit"})
                continue
            source_path = self._resolve_storage_path(item)
            if source_path is None or not source_path.exists() or not source_path.is_file():
                skipped.append({"attachment_id": attachment_id, "reason": "image_not_materialized"})
                continue
            try:
                file_size = int(source_path.stat().st_size)
            except OSError:
                skipped.append({"attachment_id": attachment_id, "reason": "image_unreadable"})
                continue
            if file_size <= 0 or file_size > input_limit:
                skipped.append({"attachment_id": attachment_id, "reason": "image_input_size_limit"})
                continue
            if admitted_bytes + file_size > total_limit:
                skipped.append({"attachment_id": attachment_id, "reason": "image_total_size_limit"})
                continue
            try:
                image_bytes = source_path.read_bytes()
            except OSError:
                skipped.append({"attachment_id": attachment_id, "reason": "image_unreadable"})
                continue
            declared_media_type = str(item.get("mime_type") or mimetypes.guess_type(source_path.name)[0] or "").lower()
            if declared_media_type == "image/jpg":
                declared_media_type = "image/jpeg"
            media_type = sniff_supported_image_media_type(image_bytes) or declared_media_type
            if media_type not in NATIVE_IMAGE_MEDIA_TYPES:
                skipped.append(
                    {
                        "attachment_id": attachment_id,
                        "reason": "image_heif_unsupported"
                        if detect_unsupported_container(image_bytes)
                        else "unsupported_image_type",
                    }
                )
                continue
            admitted_bytes += file_size
            by_id[attachment_id] = item
            sources.append(
                ImageSource(identity=attachment_id, data=image_bytes, declared_media_type=media_type, detail=detail)
            )

        images: list[dict[str, Any]] = []
        payload_bytes = 0
        for identity, optimized, failure in optimize_set(sources, limits=limits):
            item = by_id.get(identity)
            if item is None:
                continue
            if optimized is None:
                skipped.append(
                    {
                        "attachment_id": identity,
                        "reason": str((failure or {}).get("reason") or "image_compress_exceeded"),
                        "detail": str((failure or {}).get("detail") or ""),
                    }
                )
                continue
            images.append(
                {
                    "attachment_id": identity,
                    "attachment_handle": str(item.get("attachment_handle") or identity).strip(),
                    "title": self._display_name(item),
                    "media_type": optimized.media_type,
                    **attachment_image_source_metadata(item),
                    "data_url": (
                        f"data:{optimized.media_type};base64,{base64.b64encode(optimized.data).decode('ascii')}"
                    ),
                    "optimized": optimized.losses(),
                }
            )
            payload_bytes += int(optimized.output_bytes or 0)

        total_image_items = len([item for item in latest.values() if item.get("kind") == "image"])
        return {
            "ok": bool(images),
            "status": "ready" if images and len(images) >= total_image_items else "partial",
            "images": images,
            "image_count": len(images),
            "total_bytes": payload_bytes,
            "skipped": skipped,
            "sent_count": len(images),
            "failed_count": len(skipped),
            "notice": image_load_notice(
                images=images, failures=skipped, id_keys=("attachment_handle", "attachment_id"), max_images=image_limit
            ),
        }
