"""Bound original image provenance from existing material records."""
from __future__ import annotations
import re
from typing import Any

def image_source_metadata(image: dict[str, Any]) -> dict[str, str]:
    """Keep only bounded original-source fields, never the requesting actor."""
    fields: dict[str, str] = {}
    for key, limit in (
        ("source_sender_id", 120),
        ("source_sender_label", 80),
        ("source_message_id", 120),
    ):
        value = image.get(key)
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            continue
        text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value)).strip()[:limit]
        if text:
            fields[key] = text
    return fields

def attachment_image_source_metadata(item: dict[str, Any]) -> dict[str, str]:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    return image_source_metadata(
        {
            "source_sender_id": (
                detail.get("qq_sender_id") or detail.get("source_sender_id") or detail.get("sender_id")
            ),
            "source_sender_label": (
                detail.get("qq_sender_label") or detail.get("source_sender_label") or detail.get("sender_label")
            ),
            "source_message_id": item.get("source_message_id"),
        }
    )
