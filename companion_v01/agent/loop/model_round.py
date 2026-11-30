"""Fresh generation parameters shared by initial and continuation rounds."""

from __future__ import annotations

from typing import Any, Generator
from contextlib import ExitStack
import time

from ..contracts import PreparedTurn
from ...prompts.contracts import ContextRequest
from .state import ToolRoundState
from ..completions.collection import collect_agent_messages, collect_turn_completions
from ...jobs.observations import observe
from ...model_runtime.contracts import ModelExecutionTarget
from ...model_runtime.providers.execution import observe_provider_response


def _generate_turn_round(
    engine: Any,
    turn: PreparedTurn,
    *,
    recent_raw: list[dict[str, Any]],
    allow_tool_call: bool,
    post_user_turns: list[dict[str, Any]] | None = None,
    state: ToolRoundState | None = None,
    continuation_options: dict[str, Any] | None = None,
) -> Generator[dict[str, Any], None, dict[str, Any]]:
    if state is not None:
        from ..controls.steering import apply_turn_controls
        control = yield from apply_turn_controls(engine, turn, state)
        if control.stopped_output is not None:
            state.stopped_output = control.stopped_output
            return control.stopped_output
        recent_raw = state.recent_raw_for_turn
    extra_user_context = turn.prompt.extra_user_context
    if continuation_options is not None:
        extra_user_context = engine._build_tool_round_extra_context(
            turn_extra_user_context=extra_user_context, tool_followups=state.tool_followups,
            **continuation_options)
    if state is not None and isinstance(turn.prompt.execution_target, ModelExecutionTarget):
        from ...initiative.activity_execution import append_wrap_up_reminder
        if append_wrap_up_reminder(engine, turn, state):
            post_user_turns = state.tool_history_turns
    # Initial and continuing calls share this fence. The round collects inside
    # generation, after cancellation and target admission, not while tools run.
    room_delivery = state.room_updates.for_round(engine, turn) if state is not None else None
    # Resolve mutable media, model target and projection state for every call.
    # Unavailable multimodal targets are explicit failure dictionaries and
    # short-circuit in generation; only resolved targets name a real model.
    if isinstance(turn.prompt.execution_target, ModelExecutionTarget):
        observe("model_request", {"model": turn.prompt.execution_target.model})
    iterator = engine._generate_round(
        mode=turn.request.mode,
        inputs=ContextRequest(
            session_id=turn.identity.session_id,
            profile_user_id=turn.identity.profile_user_id,
            user_message=turn.request.user_message,
            recent_raw=recent_raw,
            confirmed_snippets=turn.prompt.confirmed_snippets,
            now_ts=turn.request.now_ts,
            current_visual_payload=turn.request.payload.get("current_visual"),
            extra_user_context=extra_user_context,
            stable_extra_context=turn.prompt.stable_extra_context,
            client_context=turn.request.client_context,
            resource_manifest=turn.prompt.resource_manifest,
            character_pack_id=turn.identity.character_pack_id,
            native_user_images=turn.prompt.user_images,
            allow_tool_call=allow_tool_call,
            final_debug_enabled=turn.prompt.final_debug_enabled,
            chat_model_override=turn.prompt.chat_model_override,
            execution_target=turn.prompt.execution_target,
            prompt_exclude_source_ids=turn.prompt.exclude_source_ids,
            domain_profile_id=turn.identity.domain_profile_id,
            prompt_scope=turn.request.prompt_scope,
            stable_system_context="",
            request_projection_state=turn.prompt.request_projection_state,
            post_user_turns=post_user_turns,
            room_delivery=room_delivery,
        ),
    )
    work = state.completion_work if state is not None else None
    if state is not None:
        state.presentation_started = False
    scope = ExitStack()
    config = turn.request.payload.get("_agent_config")
    probe = bool(config is not None and config.recovery_context and state is not None and not state.recovery_probe_done)
    if probe:
        from ...model_runtime.retry import RequestBudget, request_budget_scope
        from ..subagents.recovery import EPISODE_SECONDS
        now = time.time()
        started = float(config.recovery_context.get("episode", {}).get("started_at", now))
        confirmed = config.recovery_context.get("confirm_current_route") is True
        reason = (config.recovery_admit() if config.recovery_admit is not None else "")
        now = time.time()  # Route/authority reads may themselves have waited.
        if not reason and not confirmed:
            reason = "clock_discontinuity" if now < started else ("episode_exhausted" if now >= started + EPISODE_SECONDS else "")
        if reason:
            # Local refusal is not a new provider failure or budget admission.
            # Close this hidden turn through the verified staged handoff while
            # preserving the previous failure facts and all request counters.
            state.recovery_probe_done = True
            iterator.close()
            scope.close()
            return {"speech": "", "reason": reason, "_transient_final_failure": True,
                "_model_recovery": dict(config.recovery_context.get("handoff") or {}),
                "_recovery_admission_blocked": reason}
        remaining = max(.001, min(120.0, started + EPISODE_SECONDS - now))
        # An explicit manual confirmation after the automatic window still gets
        # one finite probe, not a reset of the persisted failure episode.
        if confirmed and (now < started or started + EPISODE_SECONDS <= now):
            remaining = 120.0
        scope.enter_context(request_budget_scope(RequestBudget(window_s=remaining,
                            max_requests=1, include_first=True), independent=True))
        state.recovery_probe_done = True
    try:
        while True:
            try:
                if room_delivery is None:
                    event = next(iterator)
                else:
                    # Never leave the observer installed while yielding to another
                    # owner or into an unrelated host callback.
                    with observe_provider_response(room_delivery.provider_response):
                        event = next(iterator)
            except StopIteration as stop:
                output = stop.value
                break
            event_type = str(event.get("type") or "") if isinstance(event, dict) else ""
            if state is not None and turn.request.streaming and (event_type.startswith(("speech_", "utterance_"))
                or event_type in {"emotion", "assistant_emotion", "ui"}):
                state.presentation_started = True
            yield event
        if work is not None and isinstance(output, dict) and not output.get("_transient_final_failure"):
            work.commit()
        if probe and isinstance(output, dict) and not any(output.get(key) for key in (
                "_transient_final_failure", "_service_failure", "_memcore_failure")):
            if config.recovery_success is not None:
                config.recovery_success()
        return output
    finally:
        close = getattr(iterator, "close", None)
        try:
            if callable(close):
                close()
        finally:
            scope.close()


def generate_initial_round(
    engine: Any,
    turn: PreparedTurn,
    *, state: ToolRoundState | None = None,
) -> Generator[dict[str, Any], None, dict[str, Any]]:
    return (
        yield from _generate_turn_round(
            engine,
            turn,
            recent_raw=turn.prompt.recent_raw,
            allow_tool_call=not turn.persistence.speculative_voice_candidate,
            state=state,
        )
    )


def generate_continuation_round(
    engine: Any,
    turn: PreparedTurn,
    state: ToolRoundState,
    *,
    allow_more: bool,
    stop_reason: str | None = None,
    round_control_feedback: str | None = None,
    collect_completions: bool = True,
) -> Generator[dict[str, Any], None, dict[str, Any]]:
    if collect_completions:
        collect_turn_completions(engine, turn, state)
    collect_agent_messages(engine, turn, state)
    context_args = {"allow_more": allow_more}
    if stop_reason is not None:
        context_args["stop_reason"] = stop_reason
    if round_control_feedback is not None:
        context_args["round_control_feedback"] = round_control_feedback
    return (
        yield from _generate_turn_round(
            engine,
            turn,
            recent_raw=state.recent_raw_for_turn,
            allow_tool_call=allow_more,
            post_user_turns=state.tool_history_turns,
            state=state,
            continuation_options=context_args,
        )
    )
