"""Bind a normal provider request and its input usage to the used MemCore projection."""

from __future__ import annotations

from typing import Any

from ..contracts import resolve_memcore_provider_profile


class MemcoreChatPrefixMixin:
    def capture_compaction_request(
        self,
        *,
        request: dict[str, Any],
        generation_context: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        system = self._get_system_or_none(
            operation="capture_compaction_request",
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        captured = request.get("_compaction_request")
        if system is None or captured is None:
            return {"ok": True, "status": "disabled"}
        from memcore import ChatContextSnapshot

        projection = generation_context.get("memcore_projection_read") or {}
        profile = resolve_memcore_provider_profile(request.get("protocol"))
        if not profile or profile != projection.get("provider_profile"):
            return self._status("capture_compaction_request", True, "skipped", reason="projection_profile_mismatch")
        compaction_generation = projection.get("compaction_generation")
        projection_generation = projection.get("projection_generation")
        if any(type(value) is not int or value < 0 for value in (compaction_generation, projection_generation)):
            return self._status("capture_compaction_request", True, "skipped", reason="projection_generations_missing")
        start = int(generation_context.get("memcore_history_start_index") or 0)
        history = generation_context.get("history_turns") or []
        history_count = len(history) - start
        source_groups = projection.get("history_message_source_ids") or []
        messages = captured.public_messages()
        groups: list[tuple[str, ...]] = [() for _ in messages]
        # The prompt builder prepends host context and may trim the oldest
        # projection groups for the hard window. Runtime slots follow the
        # surviving history through normalization and tool isolation. Text
        # equality alone cannot distinguish a host block with the same text.
        if 0 < history_count <= len(source_groups):
            offset = len(source_groups) - history_count
            for original, sent in captured.history_message_indexes:
                if start <= original < len(history):
                    groups[sent] = tuple(source_groups[offset + original - start])
        current = request.get("_compaction_current_source_groups") or ()
        if len(current) == len(captured.persistent_message_indexes):
            for sent, ids in zip(captured.persistent_message_indexes, current, strict=True):
                groups[sent] = ids
        snapshot = ChatContextSnapshot(
            profile,
            tuple(messages),
            tuple(groups),
            captured,
            tuple(str(item) for item in request.get("_pending_task_ids") or []),
            projection_generations=(compaction_generation, projection_generation),
            request_background_source_groups=tuple(tuple(ids) for ids in projection.get("request_background_source_groups") or ()),
        )
        system.capture_chat_context(snapshot)

        def report_usage(input_tokens: int) -> None:
            # The closure owns this exact namespace/route/input. A late usage
            # callback cannot drive a replacement capture or another session.
            if system.report_chat_input_usage(snapshot, input_tokens):
                self.compact_due_background(
                    profile_user_id=profile_user_id, session_id=session_id,
                    character_pack_id=character_pack_id, provider_profile=profile,
                )

        request["_compaction_usage_observer"] = report_usage
        # Missing usage is normal. No local estimate or extra request can
        # replace a provider callback for this exact captured input.
        return {
            **self._status("capture_compaction_request", True, "awaiting_usage"),
            "provider_profile": profile,
        }
