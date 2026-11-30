"""Record the prepared tool batch as actual memory evidence."""

from __future__ import annotations

import logging
from typing import Any

from ...conversation.private.scope import memory_scope

logger = logging.getLogger("akane.memcore")

class MemcoreToolWritesMixin:
    @memory_scope
    def record_tool_batch(
        self,
        *,
        exchanges: list[dict[str, Any]],
        turn_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        """Append one logical parallel batch as all actions followed by all observations."""

        operation = "record_tool_batch"
        resolved_turn_id = str(turn_id or "").strip()
        if not resolved_turn_id:
            return {**self._status(operation, False, "invalid_record", reason="turn_id_required"), "exchanges": []}
        normalized = [dict(item) for item in exchanges if isinstance(item, dict) and item]
        if not normalized:
            return {**self._status(operation, False, "invalid_record", reason="exchanges_required"), "exchanges": []}
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return {**self._status(operation, False, "unavailable", reason=self._reason), "exchanges": []}
        try:
            if self.reference_store is not None:
                from companion_v01.tools.protocol.references import memory_reference_scope
                # memory_scope has resolved private aliases before allocating:
                # delivery profile/session must not own a shared memory alias.
                scope = memory_reference_scope(profile_user_id=profile_user_id, session_id=session_id,
                    character_pack_id=character_pack_id)
                for item in normalized:
                    prefix = item.get("source_id_prefix")
                    if not prefix:
                        continue
                    action = self.reference_store.tool_reference(scope=scope, kind="mem", target=prefix + ":tool_use")
                    observation = self.reference_store.tool_reference(scope=scope, kind="mem", target=prefix + ":tool_result")
                    item["action_references"] = {"memory_ref": action, "related_ref": observation}
                    item["result_references"] = {"memory_ref": observation, "related_ref": action}
            # Construct every exchange first: a construction-visible schema or
            # identity problem in any one of them must abort the whole batch
            # before a single append, so no action/observation half-record survives.
            prepared = [self._build_tool_entry_pair(item) for item in normalized]
            self._validate_tool_batch_prepared(prepared, operation=operation)
            stored_actions = [system.append_entry(action, turn_id=resolved_turn_id) for action, _ in prepared]
            stored_observations = [
                system.append_entry(observation, turn_id=resolved_turn_id) for _, observation in prepared
            ]
            recorded = [
                {
                    "correlation_id": action.correlation_id,
                    "tool_use_source_id": action.source_id,
                    "tool_result_source_id": observation.source_id,
                }
                for action, observation in zip(stored_actions, stored_observations)
            ]
            return {
                **self._status(operation, True, "recorded"),
                "turn_id": resolved_turn_id,
                "exchanges": recorded,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore tool batch record failed: %s", reason)
            return {**self._status(operation, False, "failed", reason=reason), "exchanges": []}
