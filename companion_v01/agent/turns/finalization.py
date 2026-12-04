"""Reply shaping, memory settlement and final event delivery for a turn."""

from __future__ import annotations

import time
import uuid
from typing import Any, Generator
from services import provider_continuation as continuation

from companion_v01.memcore_integration.writes import metadata as reply_memory_fields
from companion_v01.memcore_integration.contracts import safe_memcore_failure_code

from ...channels.qq.delivery.plugin_notifications import apply_plugin_notification_output_policy
from companion_v01.channels.protocol import ClientMode
from ...plugins.results.text import apply_plugin_text_presentation_policy
from ...text_utils import extract_semantic_tags
from ..contracts import AgentSessionConfig, PreparedTurn
from ..loop.state import ToolRoundState


def model_recovery_candidate(turn: PreparedTurn, state: ToolRoundState) -> bool:
    """Generation eligibility is not a persisted handoff or a public wait."""
    from ..controls.cancellation import cancellation_requested
    from ..subagents.recovery import eligible_handoff
    config = turn.request.payload.get("_agent_config")
    handoff = state.final_output.get("_model_recovery")
    return bool(turn.agent_session is not None and turn.memory.turn_id
        and isinstance(config, AgentSessionConfig) and config.recovery_stage is not None
        and state.final_output.get("_transient_final_failure")
        and isinstance(handoff, dict) and type(handoff.get("version")) is int
        and (handoff["version"] == 1 or (handoff["version"] == 2 and eligible_handoff(handoff)))
        and handoff.get("action") == "finish" and handoff.get("eligible_for_defer") is True
        and isinstance(handoff.get("partial"), dict)
        and handoff["partial"].get("presented") is False
        and not state.presentation_started and not cancellation_requested())


def _stage_model_recovery(turn: PreparedTurn, state: ToolRoundState) -> None:
    if not model_recovery_candidate(turn, state):
        return
    config = turn.request.payload["_agent_config"]
    anchors = {"input_source_id": turn.memory.source_id, "turn_id": turn.memory.turn_id}
    if config.recovery_context:
        anchors["input_source_id"] = config.recovery_context["anchors"]["input_source_id"]
    try:
        receipt = config.recovery_stage({"handoff": dict(state.final_output["_model_recovery"]),
            "anchors": anchors, "route_ref": config.recovery_route_ref,
            "blocked_reason": state.final_output.get("_recovery_admission_blocked", "")})
    except Exception:
        # A rejected/failed write keeps the original failure settlement. Never
        # advertise waiting on the strength of eligibility alone.
        return
    if (isinstance(receipt, dict) and receipt.get("ok") is True
            and type(receipt.get("stage_revision")) is int and receipt["stage_revision"] > 0):
        state.final_output["_recovery_stage_receipt"] = dict(receipt)


def _with_initiative_metadata(memory_metadata: dict[str, Any], turn: PreparedTurn) -> dict[str, Any]:
    """Tag an assistant timeline entry with why it was I who started talking."""
    payload = getattr(turn.request, "payload", None)
    if not isinstance(payload, dict):
        return memory_metadata
    rule_id = str(payload.get("initiative_rule_id") or "").strip()
    if not rule_id:
        return memory_metadata
    fire = payload.get("initiative_fire")
    fire = fire if isinstance(fire, dict) else {}
    data = payload.get("data")
    trigger = str(data.get("trigger") or "") if isinstance(data, dict) else ""
    return {
        **memory_metadata,
        "initiative": {
            "rule_id": rule_id,
            "reason": str(fire.get("reason") or "")[:200],
            "trigger": trigger[:120],
        },
    }


def _prepare_completed_output(
    engine: Any,
    turn: PreparedTurn,
    state: ToolRoundState,
) -> tuple[dict[str, Any], str]:
    """Shape the real reply and stage metadata before settling its memory owner."""
    pending = state.final_output.pop(continuation.RESULT_FIELD, None)
    if isinstance(pending, dict) and pending.get("calls") == []:
        state.final_provider_continuation = pending
    user_record = turn.memory.user_record
    if turn.agent_session is not None:
        from companion_v01.jobs.results import _artifact_references
        state.final_output["tool_events"] = state.tool_events
        state.final_output["artifacts"] = list({item["handle"]: item
            for result in state.tool_results for item in _artifact_references(result)}.values())
        state.provider_output_raw = str(state.final_output.pop("_provider_output_raw", state.provider_output_raw) or "")
        engine._attach_nonfatal_memcore_failure(state.final_output, turn.memory.failure)
        return {}, "missing"
    if not turn.persistence.speculative_voice_candidate:
        state.final_output = engine._apply_persona_state_to_final_output(
            profile_user_id=turn.identity.profile_user_id,
            session_id=turn.identity.session_id,
            final_output=state.final_output,
            now_ts=turn.request.now_ts,
            source_id=turn.memory.source_id,
            tool_result=state.tool_result,
        )
    if turn.request.external_event_turn:
        state.final_output["_provider_output_raw"] = state.provider_output_raw
        apply_plugin_text_presentation_policy(
            state.final_output,
            strip_leading_addresses_from=turn.request.payload.get(
                "plugin_text_strip_leading_addresses",
                (),
            ),
        )
        apply_plugin_notification_output_policy(
            state.final_output,
            {**turn.request.payload, "plugin_external_event": turn.request.plugin_external_event},
        )
    engine._attach_nonfatal_memcore_failure(state.final_output, turn.memory.failure)
    state.final_output["tool_events"] = state.tool_events
    state.final_output["npc_turns"] = state.tool_turns
    state.final_output["dialogue_turns"] = engine._build_dialogue_turns(
        preface_turn=state.preface_turns,
        npc_turns=state.tool_turns,
        final_speech=state.final_output.get("speech"),
        final_speech_segments=state.final_output.get("speech_segments"),
        speaker_name=engine._resolve_turn_speaker_identity(
            turn.request.client_context,
            turn.identity.character_pack_id,
        )["assistant_name"],
    )
    # A self-scheduled wake-up is settled by the channel that really delivers
    # it, not here: "generated a sentence" is not "said it out loud".
    care = getattr(engine, "care_feature", None)
    if not turn.persistence.speculative_voice_candidate and care is not None:
        from companion_v01.conversation.private.scope import current_private_scope
        care.settle_turn(
            state.final_output,
            turn.request.client_context,
            scope=current_private_scope(engine),
            profile_user_id=turn.identity.profile_user_id,
            character_pack_id=turn.identity.character_pack_id,
            payload=turn.request.payload,
            now_ts=turn.request.now_ts,
            event_id=turn.memory.source_id or turn.identity.trace_id,
        )
    state.provider_output_raw = str(state.final_output.pop("_provider_output_raw", state.provider_output_raw) or "")
    memory_annotation_status = engine._pop_memory_annotation_status(state.final_output)
    memory_tags = reply_memory_fields.extract_memory_search_terms(state.final_output)
    memory_metadata = state.final_output.get("memory_metadata")
    if not isinstance(memory_metadata, dict):
        memory_metadata = reply_memory_fields.normalize_memory_metadata(engine, None)
    else:
        memory_metadata = dict(memory_metadata)
    state.final_output["memory_metadata"] = memory_metadata
    state.final_output.pop("memory_tags", None)
    if not turn.persistence.transient_user_turn and not turn.request.external_event_turn:
        user_record = engine._apply_memory_metadata_to_user_record(
            user_record=user_record,
            memory_metadata=memory_metadata,
        )
    if turn.memory.turn_id and not turn.persistence.externally_managed_memcore_turn:
        engine._stage_memcore_turn_metadata(
            source_id=turn.memory.source_id,
            memory_metadata=memory_metadata,
            profile_user_id=turn.identity.profile_user_id,
            session_id=turn.identity.session_id,
            character_pack_id=turn.identity.character_pack_id,
            actor_stable_id=""
            if turn.persistence.current_input_transient or turn.request.external_event_turn
            else turn.identity.actor_stable_id,
            actor_display_name=""
            if turn.persistence.current_input_transient or turn.request.external_event_turn
            else turn.identity.actor_display_name,
        )
    if memory_tags and not turn.persistence.transient_user_turn and not turn.request.external_event_turn:
        user_record = engine._apply_memory_tags_to_user_record(
            user_record=user_record,
            memory_tags=memory_tags,
        )
    if turn.request.client_context.effective_mode != ClientMode.DESKTOP_PET:
        engine._schedule_visual_observations_for_payload(payload=state.final_output)
    return memory_metadata, memory_annotation_status


def _settle_completed_memory(
    engine: Any,
    turn: PreparedTurn,
    state: ToolRoundState,
    *,
    memory_metadata: dict[str, Any],
    memory_annotation_status: str,
) -> None:
    """Persist visible/silent output or abort without taking over external voice ownership."""
    memory_metadata = _with_initiative_metadata(memory_metadata, turn)
    persist_assistant_turn = turn.persistence.persist_assistant_turn
    persist_assistant_turn = engine._should_persist_completed_assistant(
        persist_assistant_turn,
        state.final_output,
    )
    deliberate_silence = bool(state.final_output.get("_deliberate_silence"))
    if persist_assistant_turn:
        assistant_record = engine.store.add_message(
            profile_user_id=turn.identity.profile_user_id,
            session_id=turn.identity.session_id,
            character_pack_id=turn.identity.character_pack_id,
            role="assistant",
            content=state.final_output.get("speech", ""),
            timestamp=int(time.time()),
            semantic_tags=extract_semantic_tags(state.final_output.get("speech", "")),
            index_in_vector=False,
            memory_metadata={
                **engine._build_assistant_timeline_metadata(state.final_output),
                **(
                    {"owner_private_shared": True, "channel": turn.persistence.memory_channel}
                    if turn.persistence.private_scope and turn.persistence.private_scope.shared
                    else {}
                ),
            },
        )
        if turn.memory.turn_id:
            if engine._finalize_memcore_input_turn_for_delivery(
                final_output=state.final_output,
                capture_workbench_source=turn.request.client_context.effective_mode == ClientMode.DESKTOP_PET,
                turn_id=turn.memory.turn_id,
                assistant_record=assistant_record,
                memory_metadata=memory_metadata,
                provider_output_raw=state.provider_output_raw,
                provider_continuation=state.final_provider_continuation,
                chat_model_override=turn.prompt.chat_model_override,
                execution_target=turn.prompt.execution_target,
                annotation_status=memory_annotation_status,
                profile_user_id=turn.identity.profile_user_id,
                session_id=turn.identity.session_id,
                character_pack_id=turn.identity.character_pack_id,
            ):
                engine._schedule_memcore_compaction(
                    profile_user_id=turn.identity.profile_user_id,
                    session_id=turn.identity.session_id,
                    character_pack_id=turn.identity.character_pack_id,
                    chat_model_override=turn.prompt.chat_model_override,
                )
        elif turn.request.prompt_scope == "qq_attention":
            standalone_result = engine._append_memcore_standalone_assistant(
                assistant_record=assistant_record,
                profile_user_id=turn.identity.profile_user_id,
                session_id=turn.identity.session_id,
                character_pack_id=turn.identity.character_pack_id,
            )
            if standalone_result and bool(standalone_result.get("ok")):
                engine._schedule_memcore_compaction(
                    profile_user_id=turn.identity.profile_user_id,
                    session_id=turn.identity.session_id,
                    character_pack_id=turn.identity.character_pack_id,
                    chat_model_override=turn.prompt.chat_model_override,
                )
            elif standalone_result:
                engine._attach_nonfatal_memcore_failure(
                    state.final_output,
                    {
                        "status": str(standalone_result.get("status") or "failed"),
                        "reason": "assistant_timeline_append_failed",
                        "detail": safe_memcore_failure_code(
                            standalone_result.get("reason"),
                            fallback="standalone_assistant_rejected",
                        ),
                    },
                )
    elif (
        (deliberate_silence or state.final_output.get("_notification_suppressed"))
        and turn.memory.turn_id
        and not turn.persistence.externally_managed_memcore_turn
    ):
        # Preserve an actual silent provider envelope; a host-completed
        # action closes without appending any assistant entry. Neither path
        # creates a blank legacy bubble. Tool pairs remain replayable.
        silent_assistant_record = {
            "source_id": f"assistant_silent_{uuid.uuid4().hex}",
            "role": "assistant",
            "content": "",
            "timestamp": int(time.time()),
            "semantic_tags": [],
            "memory_metadata": engine._build_assistant_timeline_metadata(state.final_output),
        }
        if engine._finalize_memcore_input_turn_for_delivery(
            final_output=state.final_output,
            turn_id=turn.memory.turn_id,
            assistant_record=silent_assistant_record,
            memory_metadata=memory_metadata,
            provider_output_raw=state.provider_output_raw,
            provider_continuation=state.final_provider_continuation,
            chat_model_override=turn.prompt.chat_model_override,
            execution_target=turn.prompt.execution_target,
            annotation_status=memory_annotation_status,
            profile_user_id=turn.identity.profile_user_id,
            session_id=turn.identity.session_id,
            character_pack_id=turn.identity.character_pack_id,
        ):
            engine._schedule_memcore_compaction(
                profile_user_id=turn.identity.profile_user_id,
                session_id=turn.identity.session_id,
                character_pack_id=turn.identity.character_pack_id,
                chat_model_override=turn.prompt.chat_model_override,
            )
    elif turn.memory.turn_id and not turn.persistence.externally_managed_memcore_turn:
        aborted = engine._abort_memcore_input_turn(
            turn_id=turn.memory.turn_id,
            reason="assistant_turn_not_persisted",
            chat_model_override=turn.prompt.chat_model_override,
            profile_user_id=turn.identity.profile_user_id,
            session_id=turn.identity.session_id,
            character_pack_id=turn.identity.character_pack_id,
        )
        if state.final_output.get("_recovery_stage_receipt") and not (
                isinstance(aborted, dict) and aborted.get("ok") is True
                and aborted.get("status") in {"aborted", "already_aborted"}
                and aborted.get("turn_id") == turn.memory.turn_id):
            # The generic guard intentionally logs/swallow failures. A staged
            # recovery cannot use that best-effort cleanup as release evidence.
            raise RuntimeError("subagent_recovery_turn_close_unconfirmed")

    if persist_assistant_turn:
        engine.store.append_eval_turn(
            trace_id=turn.identity.trace_id,
            session_id=turn.identity.session_id,
            profile_user_id=turn.identity.profile_user_id,
            character_pack_id=turn.identity.character_pack_id,
            user_message=turn.request.user_message,
            router_json=turn.diagnostics.router_output,
            verifier_json=turn.diagnostics.verifier_output,
            final_json=state.final_output,
        )


def _build_completion_debug(engine: Any, turn: PreparedTurn, state: ToolRoundState) -> dict[str, Any]:
    debug_payload = engine._build_retrieval_debug_payload(
        router_output=turn.diagnostics.router_output,
        router_timing=turn.diagnostics.router_timing,
        retrieval_result=turn.diagnostics.retrieval_result,
        verifier_output=turn.diagnostics.verifier_output,
        verifier_timing=turn.diagnostics.verifier_timing,
        confirmed_snippets=turn.prompt.confirmed_snippets,
    )
    memory_tool_updates = [
        result.state_updates.get("memory_retrieval")
        for result in state.tool_results
        if isinstance(result.state_updates, dict) and result.state_updates.get("memory_retrieval")
    ]
    if memory_tool_updates:
        debug_payload["memory_tool"] = memory_tool_updates[-1]
        debug_payload["memory_tool_rounds"] = memory_tool_updates
    character_context_debug = engine._build_character_context_debug_payload(
        character_pack_id=turn.identity.character_pack_id,
        user_message=turn.request.user_message,
        tool_results=state.tool_results,
    )
    if character_context_debug:
        debug_payload["character_context"] = character_context_debug
    return debug_payload


def complete_turn(
    engine: Any,
    turn: PreparedTurn,
    state: ToolRoundState,
) -> Generator[dict[str, Any], None, dict[str, Any]]:
    """Settle memory, emit final_ui, then add diagnostics and emit final."""
    memory_metadata, memory_annotation_status = _prepare_completed_output(engine, turn, state)
    # Persist the safe resume boundary while the old MemCore turn is still
    # open. Ordinary settlement/guard then closes it and releases its resources.
    _stage_model_recovery(turn, state)
    _settle_completed_memory(
        engine,
        turn,
        state,
        memory_metadata=memory_metadata,
        memory_annotation_status=memory_annotation_status,
    )
    if turn.request.streaming and not state.final_output.get("_recovery_stage_receipt"):
        ui_final_payload = dict(state.final_output)
        yield {"type": "final_ui", "payload": ui_final_payload}
    state.final_output["trace_id"] = turn.identity.trace_id
    state.final_output["_debug"] = _build_completion_debug(engine, turn, state)
    if turn.request.streaming:
        yield {"type": "final", "payload": state.final_output}
    return state.final_output
