"""Shared message identity and character-scope contracts for the host Store."""
from __future__ import annotations

import re
from typing import Any

CHARACTER_PACK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")


class MessageSourceIdCollisionError(ValueError):
    """A caller-owned message source ID points at different immutable content."""
    status = "collision"
    reason = "message_source_id_collision"

    def __init__(self) -> None:
        super().__init__(self.reason)


def normalize_character_pack_id(value: Any) -> str:
    pack_id = str(value or "").strip()
    if not pack_id or not CHARACTER_PACK_ID_PATTERN.fullmatch(pack_id):
        return ""
    return pack_id
