"""Queue an explicitly selected activity in the character's existing conversation."""
from __future__ import annotations

import uuid

from ..conversation.intents import HostJobTurnIntent
from .rules import InitiativeRuleError


class InitiativeActivities:
    def __init__(self, *, engine, targets, reference_issuer):
        self.engine, self.targets, self.reference_issuer = engine, targets, reference_issuer

    def start(self, *, context, target, options=None, request_id="", task=""):
        from ..agent.subagents.policy import is_subagent_operator
        from .rules import channel_for_client
        target, options = self.targets.normalize_execution(target, options)
        definition = self.targets.require(target)
        scope = {"profile_user_id": context.profile_user_id, "session_id": context.session_id,
            "character_pack_id": context.character_pack_id,
            "channel": channel_for_client(context.client_mode, session_id=context.session_id)}
        self.targets.check_scope(scope)
        if not is_subagent_operator(self.engine, channel=context.client_mode,
                                    actor_id=context.request_context.get("actor_stable_id", "")):
            raise InitiativeRuleError("activity_owner_required")
        self.targets.check_available(target, scope)
        if definition.manual_defaults is not None:
            _, options = self.targets.normalize_execution(target, {**definition.manual_defaults(scope), **options})
        reference = self.reference_issuer(context)
        if not reference:
            return {"ok": False, "reason": "activity_conversation_unavailable"}
        body = "[你自己的日常活动提醒]\n" + self.targets.guidance(target, options)
        if task:
            body += "\n这次想做的事：" + task
        intent = HostJobTurnIntent(message=body, data={"target": target, "manual": True},
            source="host.initiative", event_type="host.initiative.manual", conversation_ref=reference,
            trace_id=uuid.uuid4().hex, idempotency_key="initiative:manual:" + (request_id or uuid.uuid4().hex),
            requires_queue=True, memory_mode="current_turn", turn_kind="qq_initiative",
            initiative_fire={"target": target, "options": options})
        result = self.engine.agent_messages.submit_host_turn(intent)
        if result is None:
            return {"ok": False, "reason": "activity_conversation_unavailable"}
        return {"ok": result.ok, "status": result.status, "reason": result.reason, "item_id": result.item_id,
                "execution_mode": "conversation"}
