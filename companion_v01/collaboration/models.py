"""Scope-local participant references, delivery receipts and validation."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any


MAX_JS_INT = 2**53 - 1
MAX_PAGE_SIZE = 100
MAX_BATCH_SIZE = 50
_SUBAGENT_REF = re.compile(r"subagent_[a-f0-9]{32}")


def room_wake_final_text(frame: dict[str, Any]) -> str:
    """Only an actual successful spoken final can become a desk chat message."""
    if frame.get("status") in ("stopped", "failed", "cancelled") or any(frame.get(key) for key in (
        "_tool_finished_turn", "_deliberate_silence", "_transient_final_failure", "_notification_suppressed",
    )):
        return ""
    speech = frame.get("speech")
    return speech if isinstance(speech, str) and speech.strip() else ""


class CollaborationError(ValueError):
    def __init__(self, status_code: int, reason: str) -> None:
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _key(*parts: str) -> str:
    return hashlib.sha256(canonical_json(parts).encode("ascii")).hexdigest()


def desktop_space_key(bot_id: str, profile_user_id: str, session_id: str, character_pack_id: str) -> str:
    return _key("collaboration/desktop_pet/v1", bot_id, profile_user_id, session_id, character_pack_id)


def participant_key(space_key: str, participant_ref: str) -> str:
    return _key("collaboration/participant/v1", space_key, participant_ref)


def participant_kind(ref: str) -> str:
    if ref in ("human", "parent_model"):
        return ref
    if isinstance(ref, str) and _SUBAGENT_REF.fullmatch(ref):
        return "subagent"
    raise CollaborationError(422, "invalid_participant_ref")


@dataclass(frozen=True, slots=True)
class Principal:
    """Constructed by the authenticated desktop ingress or a trusted PreparedTurn."""

    bot_id: str
    profile_user_id: str
    session_id: str
    character_pack_id: str
    participant_ref: str

    @property
    def is_human(self) -> bool:
        return self.participant_ref == "human"

    @property
    def space_key(self) -> str:
        return desktop_space_key(self.bot_id, self.profile_user_id, self.session_id, self.character_pack_id)

    @property
    def key(self) -> str:
        return participant_key(self.space_key, self.participant_ref)


@dataclass(frozen=True, slots=True)
class Participant:
    participant_ref: str
    kind: str
    display_name: str
    status: str = "idle"
    model: str = ""
    archived: bool = False


@dataclass(frozen=True, slots=True)
class RoomDelta:
    """One bounded interval snapshot; terminal acknowledgement does not mean old messages were read."""

    room_id: str
    membership_id: str
    previous_seq: int
    through_seq: int
    terminal: bool
    events: tuple[dict[str, Any], ...]
    short_ref: str
    title: str


def text(value: Any, *, name: str, max_bytes: int, required: bool = True) -> str:
    if not isinstance(value, str) or "\0" in value or (required and not value.strip()):
        raise CollaborationError(422, f"invalid_{name}")
    try:
        if len(value.encode("utf-8")) > max_bytes:
            raise CollaborationError(422, f"invalid_{name}")
    except UnicodeEncodeError as exc:
        raise CollaborationError(422, f"invalid_{name}") from exc
    return value


def integer(value: Any, *, name: str, minimum: int = 0, maximum: int = MAX_JS_INT) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise CollaborationError(422, f"invalid_{name}")
    return value


def limit_value(value: Any) -> int:
    return integer(value, name="limit", minimum=1, maximum=MAX_PAGE_SIZE)


def refs(values: Any, *, name: str, required: bool = False) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)) or len(values) > MAX_BATCH_SIZE or (required and not values):
        raise CollaborationError(422, f"invalid_{name}")
    items = tuple(text(value, name=name, max_bytes=96) for value in values)
    if len(items) != len(set(items)):
        raise CollaborationError(422, f"duplicate_{name}")
    return items
