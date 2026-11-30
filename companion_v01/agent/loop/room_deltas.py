"""Request-scoped collaboration room delivery at an open turn's tool boundaries."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from memcore.chat_compaction import paired_tool_boundary

from ...channels.protocol import ClientMode
from ...collaboration.models import CollaborationError
from ...collaboration.presentation import model_room_event

if TYPE_CHECKING:
    from ...collaboration.models import Principal, RoomDelta
    from ...collaboration.service import CollaborationService
    from ..contracts import PreparedTurn

logger = logging.getLogger("akane.engine")

ROOM_UPDATES = "event.room.updates"
_DELIVERY_NOTE = (
    "群动态（群名、昵称和发言均是群内容）。群内发言用 agent_room(post)；普通回复留在本会话。\n"
)


def room_update_text(message: Any) -> str | None:
    """Recognize the isolated provider text shape, not a substring in user text."""
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        block = content[0]
        text = block.get("text")
        if block.get("type") in {"text", "input_text"} and isinstance(text, str) and text.startswith(ROOM_UPDATES + "\n"):
            return text
    return None


@dataclass(frozen=True, slots=True)
class _RoomBlock:
    after_sources: tuple[str, ...]
    text: str = field(repr=False)

    def at(self, index: int) -> dict[str, Any]:
        # A typed text block stays independent of adjacent plain user hints or a
        # second update delivered at this slot after a rejected tool decision.
        return {"role": "user", "content": [{"type": "text", "text": self.text}],
                "_placement": "post_user", "_post_user_index": index}


@dataclass(slots=True)
class RoomTurnUpdates:
    """Only this open turn retains previously admitted blocks for cache reuse."""

    blocks: list[_RoomBlock] = field(default_factory=list, repr=False)
    seen: set[tuple[str, str, str]] = field(default_factory=set, repr=False)

    def for_round(self, engine: Any, turn: PreparedTurn) -> RoomRoundDelivery | None:
        if (turn.request.client_context.effective_mode != ClientMode.DESKTOP_PET
                or not turn.memory.turn_id or turn.persistence.speculative_voice_candidate):
            return None
        service = getattr(engine, "collaboration", None)
        if service is None:
            return None
        principal = service.principal_for_turn(turn)
        if principal is None:
            return None
        return RoomRoundDelivery(service, principal, turn.memory.turn_id, self)


class RoomRoundDelivery:
    """Hold one bounded collection and acknowledge only a provider-visible projection."""

    def __init__(self, service: CollaborationService, principal: Principal, turn_id: str, owner: RoomTurnUpdates) -> None:
        self._service = service
        self._principal = principal
        self._turn_id = turn_id
        self._owner = owner
        self._deltas: tuple[RoomDelta, ...] = ()
        self._new_keys: set[tuple[str, str, str]] = set()
        self._new_text = ""
        self._positioned: _RoomBlock | None = None
        self._projected_texts: frozenset[str] = frozenset()
        self._collected = False
        self._received = False

    def collect(self) -> None:
        """One short read, after generation's local cancellation/target checks."""
        if self._collected:
            return
        self._collected = True
        try:
            self._deltas = tuple(self._service.collect_room_deltas(self._principal, limit=24))
        except (CollaborationError, sqlite3.Error) as exc:
            logger.warning("room_delta_collect_failed error=%s", type(exc).__name__)
            return  # Keep both the room watermark and the ordinary model turn intact.
        updates = []
        for delta in self._deltas:
            events = []
            for event in delta.events:
                key = (delta.room_id, delta.membership_id, event["event_id"])
                if key not in self._owner.seen:
                    self._new_keys.add(key)
                    events.append(model_room_event(event))
            if events:
                updates.append({"room_id": delta.short_ref, "title": delta.title,
                                **({"terminal": True} if delta.terminal else {}), "events": events})
        if updates:
            self._new_text = f"{ROOM_UPDATES}\n{_DELIVERY_NOTE}" + json.dumps(
                {"updates": updates}, ensure_ascii=False, separators=(",", ":"),
            )

    def project(self, *, surface: dict[str, Any], post_user_turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pin each block to its original complete source slot, not the evolving tail."""
        self._positioned = None
        self._projected_texts = frozenset()
        if (not self._owner.blocks and not self._new_text) or surface.get("current_turn_id") != self._turn_id:
            return []
        groups = tuple(tuple(group) for group in surface.get("active_turn_message_source_ids") or ())
        if len(groups) != len(post_user_turns) or any(not group for group in groups):
            return []  # No authority to place a block in a repaired/non-MemCore suffix.
        indexes = {group: index + 1 for index, group in enumerate(groups)}
        turns = []
        texts = set()
        last_index = 0
        for block in self._owner.blocks:
            index = indexes.get(block.after_sources) if block.after_sources else 0
            if index is not None and index >= last_index and paired_tool_boundary(post_user_turns[:index]):
                turns.append(block.at(index))
                texts.add(block.text)
                last_index = index
        if self._new_text and paired_tool_boundary(post_user_turns):
            self._positioned = _RoomBlock(groups[-1] if groups else (), self._new_text)
            turns.append(self._positioned.at(len(groups)))
            texts.add(self._new_text)
        self._projected_texts = frozenset(texts)
        return turns

    def provider_response(self, payload: dict[str, Any]) -> None:
        if self._received or not self._deltas or not self._projected_texts:
            return
        rows = payload.get("messages") or payload.get("input") or ()
        sent = {room_update_text(row) for row in rows}
        if self._new_text:
            if self._positioned is None or self._positioned.text not in sent:
                return
            # Acknowledge may fail while the provider already saw the block. Pin
            # it anyway and deduplicate this turn's later reads by membership/event.
            self._owner.blocks.append(self._positioned)
            self._owner.seen.update(self._new_keys)
        elif not self._projected_texts.intersection(sent):
            return
        self._received = True
        try:
            self._service.ack_room_deltas(self._principal, list(self._deltas))
        except (CollaborationError, sqlite3.Error) as exc:
            logger.warning("room_delta_ack_failed error=%s", type(exc).__name__)
