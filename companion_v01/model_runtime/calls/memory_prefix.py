"""Internal memory calls on a captured chat request, without UI/tool dispatch."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from services import provider_continuation as continuation

from ..contracts import ModelBundle
from .memory_stream import collect_memcore_json


@dataclass(frozen=True)
class CapturedCompletionRequest:
    bundle: ModelBundle = field(repr=False)
    payload: dict[str, Any] = field(repr=False)
    context_window: int = 0
    history_message_indexes: tuple[tuple[int, int], ...] = ()
    persistent_message_indexes: tuple[int, ...] = ()

    @classmethod
    def capture(
        cls, bundle: ModelBundle, payload: dict[str, Any], *, context_window: int = 0,
    ) -> "CapturedCompletionRequest":
        return cls(
            ModelBundle(bundle.client, bundle.model), copy.deepcopy(dict(payload)), context_window,
            history_message_indexes=getattr(payload, "history_message_indexes", ()),
            persistent_message_indexes=getattr(payload, "persistent_message_indexes", ()),
        )

    def public_messages(self) -> list[dict[str, Any]]:
        return [continuation.public_message(message) for message in self.payload.get("messages", [])]


class MemoryPrefixCallsMixin:
    def call_memcore_prefix_json(
        self, *, chat_prefix: Any, contract: str, fallback: dict[str, Any], request_timeout_s: float = 30.0
    ) -> dict[str, Any]:
        snapshot = chat_prefix.snapshot.transport
        if not isinstance(snapshot, CapturedCompletionRequest):
            raise ValueError("memcore_chat_prefix_transport_unavailable")
        payload = dict(snapshot.payload)
        # Preserve route, model, reasoning controls, tool definitions and cache
        # identity. Only the internal output/task controls and tail change.
        payload["messages"] = [
            *snapshot.payload["messages"][: chat_prefix.prefix_end],
            {"role": "user", "content": chat_prefix.instruction(contract)},
        ]
        payload["stream"] = True
        if payload.get("tools"):
            payload["tool_choice"] = "none"
        payload["timeout"] = max(0.1, float(request_timeout_s))
        # The soft pressure policy may cross its trigger. Only the actual
        # model window limits this internal request.
        window = snapshot.context_window
        if window and self._estimate_prompt_payload_tokens(payload) + int(payload.get("max_tokens") or 0) > window:
            raise ValueError("memcore_prefix_prompt_exceeds_context_window")
        # Internal maintenance is not a new user/chat turn. Keep the same
        # cache identity on the wire without mixing it into chat usage charts.
        self._record_metric("memcore_prefix_calls")
        return collect_memcore_json(self, bundle=snapshot.bundle, payload=payload, fallback=fallback)
