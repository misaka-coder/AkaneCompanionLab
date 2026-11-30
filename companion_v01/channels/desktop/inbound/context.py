"""Normalize reported desktop input values without collecting new device state."""
from __future__ import annotations

from typing import Any


def sanitize_desktop_context_text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").replace("\x00", " ").split())
    if limit > 0 and len(text) > limit:
        return text[:limit]
    return text


def coerce_activity_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def safe_activity_seconds(value: Any) -> float:
    try:
        return max(0.0, float(value or 0))
    except Exception:
        return 0.0



def coerce_optional_int(value) -> int | None:
    try:
        number = int(float(value))
    except Exception:
        return None
    return number if number > 0 else None
