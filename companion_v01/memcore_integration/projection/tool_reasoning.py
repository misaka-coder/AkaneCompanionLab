"""Process-local provider replay keyed by the source IDs of a closed assistant message."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import json
import logging
from threading import Lock
from typing import Any

from services.provider_continuation import (
    HISTORY_REASONING_FIELD,
    ClosedProviderMessage,
)

logger = logging.getLogger(__name__)

def tool_reasoning_scope(profile_user_id: str, session_id: str, character_pack_id: str) -> str:
    material = "\0".join(str(value or "") for value in (profile_user_id, session_id, character_pack_id))
    return hashlib.sha256(material.encode("utf-8", errors="ignore")).hexdigest()


@dataclass(slots=True)
class _Entry:
    turn_id: str
    size: int
    replay: ClosedProviderMessage = field(repr=False)
    closed: bool = False


class ClosedToolReasoningCache:
    """Only the actual history projection can request a previously closed slot."""

    _MAX_ENTRIES = 2048
    _MAX_BYTES = 64 * 1024 * 1024
    _MAX_BLOCK_BYTES = 2 * 1024 * 1024

    def __init__(self) -> None:
        self._entries: OrderedDict[tuple[str, frozenset[str]], _Entry] = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    def remember(self, *, scope: str, turn_id: str, trace_source_ids: list[str],
                 assistant_source_ids: tuple[str, ...], state: dict[str, Any], call_ids: list[str]) -> None:
        calls = state.get("calls")
        if (not call_ids or not all(call_ids) or len(set(call_ids)) != len(call_ids)
                or not isinstance(calls, list) or [call.get("id") for call in calls] != call_ids
                or len(trace_source_ids) != 2 * len(call_ids)
                or not all(trace_source_ids) or len(set(trace_source_ids)) != len(trace_source_ids)
                or not set(trace_source_ids[::2]).issubset(assistant_source_ids)):
            return
        self._remember(scope, turn_id, assistant_source_ids, ClosedProviderMessage(state))

    def remember_final(self, *, scope: str, turn_id: str, source_id: str, content: str,
                       state: dict[str, Any]) -> None:
        if not source_id or state.get("calls") != [] or not content:
            return
        self._remember(scope, turn_id, (source_id,), ClosedProviderMessage(state, final_content=content))

    def _remember(self, scope: str, turn_id: str, source_ids: tuple[str, ...], replay: ClosedProviderMessage) -> None:
        state = replay.state
        if (state.get("closed_reasoning_candidate") is not True or not state.get("data")
                or not scope or not turn_id or not state.get("route")):
            return
        try:
            size = len(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except (TypeError, ValueError, UnicodeError):
            return
        if size > self._MAX_BLOCK_BYTES:
            logger.warning("provider_history_replay_block_limit")
            return
        entry = _Entry(turn_id, size, replay)
        key = scope, frozenset(source_ids)
        with self._lock:
            if key in self._entries:
                return  # do not replace the original record on replay or reuse
            self._entries[key] = entry
            self._bytes += size
            evicted = 0
            while len(self._entries) > self._MAX_ENTRIES or self._bytes > self._MAX_BYTES:
                _, expired = self._entries.popitem(last=False)
                self._bytes -= expired.size
                evicted += 1
            if evicted:
                logger.warning("provider_history_replay_capacity evicted=%s", evicted)

    def close(self, scope: str, turn_id: str) -> None:
        with self._lock:
            for (stored_scope, _), entry in self._entries.items():
                if scope == stored_scope and turn_id == entry.turn_id:
                    entry.closed = True

    def clear(self, scope: str, turn_id: str | None = None) -> None:
        with self._lock:
            for key, entry in tuple(self._entries.items()):
                if key[0] == scope and (turn_id is None or entry.turn_id == turn_id):
                    self._bytes -= self._entries.pop(key).size

    def overlay(self, *, scope: str, history: list[dict], metadata: list[dict],
                history_start: int, retired_slots: frozenset[int]) -> list[dict]:
        if history_start < 0 or len(history) - history_start != len(metadata):
            return history
        result = list(history)
        with self._lock:
            for index, meta in enumerate(metadata):
                message = history[history_start + index]
                if index in retired_slots or message.get("role") != "assistant":
                    continue
                source_ids = meta.get("source_ids") or ()
                entry = self._entries.get((scope, frozenset(source_ids)))
                if (entry is not None and entry.closed and entry.turn_id == meta.get("turn_id")
                        and entry.replay.matches(message)):
                    result[history_start + index] = {**message, HISTORY_REASONING_FIELD: entry.replay}
        return result
