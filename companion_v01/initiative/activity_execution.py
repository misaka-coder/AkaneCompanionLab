"""Append a soft activity reminder inside the character's existing turn."""
from __future__ import annotations

import time


def prepare_activity_context(request, memory, targets, *, scope):
    """Capture host-issued options once when the queued character turn starts."""
    fire = request.payload.get("initiative_fire") or {}
    target = fire.get("target", "chat")
    if target == "chat":
        return None
    if targets is None:
        from .rules import InitiativeRuleError
        raise InitiativeRuleError("initiative_activity_unavailable")
    target, options = targets.normalize_execution(target, fire.get("options"))
    definition = targets.require(target)
    targets.check_scope(scope)
    targets.check_available(target, scope)
    return {"target": target, "read_only": bool(options.get("read_only")),
            "allowed_tools": definition.read_only_tools, "reminder_text": definition.wrap_up_message,
            "wrap_up_at": time.time() + options.get("wrap_up_after_minutes", 5) * 60,
            "reminder_source_id": "activity-wrap-up:" + memory.turn_id, "reminded": False}


def append_wrap_up_reminder(engine, turn, state):
    """Keep the frozen prefix and tool pairs; append at the next request boundary."""
    activity = turn.prompt.request_projection_state.get("_initiative_activity")
    if activity is None or activity["reminded"] or time.time() < activity["wrap_up_at"]:
        return False
    coordinates = {"profile_user_id": turn.identity.profile_user_id, "session_id": turn.identity.session_id,
                   "character_pack_id": turn.identity.character_pack_id}
    source_id = activity["reminder_source_id"]
    recorded = engine.memcore_manager.append_standalone_event(
        {"event_type": "activity.wrap_up", "source": "host.activities", "fields": {
            "message": activity["reminder_text"]}},
        source_id=source_id, turn_id=turn.memory.turn_id, timestamp=int(activity["wrap_up_at"]), **coordinates)
    if not recorded.get("ok"):
        raise RuntimeError("activity_wrap_up_trace_failed")
    projected = engine._append_tool_history_batch(
        tool_history_turns=state.tool_history_turns, items=[], trace_source_ids=[source_id],
        media_source_ids=[], model_image_inputs=[], append_only=True, memcore_turn_id=turn.memory.turn_id,
        provider_profile=turn.prompt.execution_target.protocol,
        current_user_source_id=turn.memory.source_id, **coordinates)
    if not projected.get("ok"):
        raise RuntimeError("activity_wrap_up_projection_failed")
    turn.prompt.exclude_source_ids.append(source_id)
    activity["reminded"] = True
    return True
