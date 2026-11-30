"""Normalize existing comma-separated file references at caller-owned limits."""
from __future__ import annotations

from typing import Any


def normalize_file_targets(value: Any, *, limit: int) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = [item.strip() for item in value.replace("，", ",").replace("、", ",").split(",")]
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = [value]
    targets: list[str] = []
    for item in raw_items:
        text = str(item or "").strip()
        if text and text not in targets:
            targets.append(text[:120])
    return targets[:limit]
