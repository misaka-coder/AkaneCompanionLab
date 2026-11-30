"""The authoritative main turn used by synchronous and streaming entries."""
from __future__ import annotations
from typing import Any, Generator
from .contracts import DeferredTurn
from .turns.preparation import prepare_turn
from .turns.finalization import complete_turn
from .loop.rounds import run_turn_rounds


def initiative_coordinates(engine, payload):
    scope = payload.get("_agent_session_scope")
    if scope is not None:
        return scope.memory_coordinates
    character = engine._resolve_payload_character_pack_id(payload)
    profile = str(payload.get("real_user_id") or payload.get("user_id") or "")
    session = str(payload.get("user_id") or "")
    policy = getattr(engine, "owner_private_policy", None)
    if policy is not None:
        profile, session = policy.resolve(payload, character=character).memory_identity
    return {"profile_user_id": profile, "session_id": session, "character_pack_id": character}


def run_turn(
    self,
    payload: dict[str, Any],
    *,
    mode: str,
    _precommitted_memcore_turn: dict[str, str] | None = None,
    _voice_playback_context: str = "",
) -> Generator[dict[str, Any], None, dict[str, Any]]:
    """Single authoritative turn mainline shared by sync and stream entries.

    ``process_turn`` drains this generator and returns its value; the
    streaming entry forwards every yielded event and returns the same value.
    Only streaming mode emits user-visible events; sync mode must never
    yield (the sync drain raises if that invariant breaks).
    """
    if payload.get("initiative_rule_id"):
        decision = self.initiative_wake_is_current(payload=payload, **initiative_coordinates(self, payload))
        if not decision.get("ok"):
            output = {"status": "stopped", "speech": "", "reason": decision.get("reason", "initiative_wake_expired"),
                      "_initiative_wake_skipped": True}
            if str(mode or "").strip() == "stream":
                yield {"type": "final", "payload": output}
            return output
        payload["turn_kind"] = "qq_initiative"
    continuation = getattr(self, "goal_continuation", None)
    if continuation is not None and not continuation.before_model(payload):
        output = {"status": "stopped", "speech": "", "reason": "goal_continuation_expired",
                  "_goal_continuation_skipped": True}
        if str(mode or "").strip() == "stream":
            yield {"type": "final", "payload": output}
        return output
    turn = prepare_turn(
        self, payload, mode=mode,
        _precommitted_memcore_turn=_precommitted_memcore_turn,
        _voice_playback_context=_voice_playback_context,
    )
    if isinstance(turn, DeferredTurn):
        if str(mode or "").strip() == "stream":
            yield {"type": "final", "payload": turn.output}
        return turn.output
    if (turn.agent_session is not None and turn.agent_session.run_id
            and not turn.request.payload["_agent_config"].recovery_context):
        from companion_v01.jobs.contracts import HostJobOwner
        runtime = self.host_subagent_jobs
        runtime.store.mark_subagent_input_recorded(turn.agent_session.run_id,
            owner=HostJobOwner(turn.agent_session.parent_profile_user_id, turn.agent_session.parent_session_id))
    if turn.agent_session is None and turn.request.plugin_external_event is not None:
        event = turn.request.plugin_external_event
        service = getattr(self, "agent_messages", None)
        if event.get("event_type") == "agent.message" and service is not None:
            from companion_v01.jobs.contracts import HostJobOwner
            service.record_parent_message((event.get("data") or {})["message_id"],
                owner=HostJobOwner(turn.identity.profile_user_id, turn.identity.session_id))
    outcome = yield from run_turn_rounds(self, turn)
    if outcome.stopped_output is not None:
        if continuation is not None:
            continuation.note_outcome(payload, outcome.stopped_output)
        return outcome.stopped_output
    output = yield from complete_turn(self, turn, outcome.state)
    if continuation is not None:
        continuation.note_outcome(payload, output)
    return output
