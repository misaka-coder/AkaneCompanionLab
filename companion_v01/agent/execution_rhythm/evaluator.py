"""Rule evaluation, state suppression, subagent origin detection, and tail injection."""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any, Mapping

from ..session_ledger import SessionLedger
from .contracts import (
    ExecutionRhythmConfig,
    ExecutionRhythmRuleConfig,
    REMINDER_PREFIX,
    RhythmEvaluationContext,
    RhythmTriggerEvent,
    ToolBatchTelemetry,
)

logger = logging.getLogger("akane.execution_rhythm")


def resolve_trigger_origin(turn: Any) -> tuple[str, bool]:
    """Classify the turn requester without trusting model-authored claims.

    Working sessions are treated as equivalent peers; only who triggered the
    current run distinguishes human-directed working sessions from runs
    delegated by a parent model or another subagent.
    """
    agent_session = getattr(turn, "agent_session", None)
    if agent_session is None:
        return "parent_chat", False
    req = getattr(turn, "request", None)
    event = getattr(req, "plugin_external_event", None)
    if isinstance(event, Mapping):
        source = str(event.get("source") or "").strip().lower()
        data = event.get("data")
        sender = str(data.get("agent_sender") or "").strip().lower() if isinstance(data, Mapping) else ""
        if source == "subagent.input" and sender in {"parent_model", "subagent", "host"}:
            return "delegated_by_agent", True
    return "human_working_session", True


def record_batch_into_round_state(
    round_state: dict[str, Any],
    telemetry: ToolBatchTelemetry,
) -> None:
    """Update per-turn streaks from one finished tool batch."""
    if not telemetry.tool_types:
        return
    if telemetry.has_anchoring:
        round_state["read_streak"] = 0
        round_state["rounds_since_anchor"] = 0
    else:
        round_state["rounds_since_anchor"] = int(round_state.get("rounds_since_anchor", 0)) + 1
        if telemetry.has_failure or telemetry.has_missing_result:
            round_state["read_streak"] = int(round_state.get("read_streak", 0))
        elif telemetry.read_only_only:
            round_state["read_streak"] = int(round_state.get("read_streak", 0)) + 1
        else:
            confirmed_exec = (
                telemetry.has_confirmed_execution
                if telemetry.has_confirmed_execution is not None
                else (telemetry.has_execution and not telemetry.has_failure)
            )
            if confirmed_exec:
                round_state["read_streak"] = 0
            else:
                round_state["read_streak"] = int(round_state.get("read_streak", 0))

    if telemetry.has_failure:
        round_state["error_streak"] = int(round_state.get("error_streak", 0)) + 1
        if telemetry.failure_summary:
            round_state["last_error_summary"] = telemetry.failure_summary
    else:
        round_state["error_streak"] = 0
        round_state["last_error_summary"] = ""

    # A continuing batch follows a new provider request whose captured input
    # already includes earlier batches. Only this batch is absent from that
    # snapshot; accumulating older results would count them again in pressure.
    round_state["pending_result_chars"] = max(0, int(telemetry.result_chars))


def _turn_memory_coordinates(turn: Any) -> dict[str, str]:
    """Use the prepared turn's own memory owner, including working sessions."""
    identity = turn.identity
    return {"profile_user_id": identity.profile_user_id,
            "session_id": identity.session_id,
            "character_pack_id": identity.character_pack_id}


def _query_has_active_goal(engine: Any, turn: Any) -> bool:
    goal_service = getattr(engine, "goal_service", None)
    get_current = getattr(goal_service, "get_current", None)
    if not callable(get_current):
        return False
    try:
        coords = _turn_memory_coordinates(turn)
        goal = get_current(**coords)
        if not isinstance(goal, Mapping):
            return False
        status = str(goal.get("status") or "").strip().lower()
        return status in {"active", "blocked"}
    except Exception as exc:
        logger.warning("execution_rhythm_query_failed operation=%s error_type=%s",
                       "active_goal", type(exc).__name__)
        return False


def _query_has_running_subagent(engine: Any, turn: Any) -> bool:
    runtime = getattr(engine, "host_subagent_jobs", None)
    if runtime is None:
        return False
    try:
        from companion_v01.jobs.contracts import HostJobOwner

        agent_session = getattr(turn, "agent_session", None)
        if agent_session is not None:
            coords = dict(agent_session.parent_coordinates)
            self_agent_id = str(agent_session.agent_id or "").strip()
        else:
            coords = dict(_turn_memory_coordinates(turn))
            self_agent_id = ""
        client_ctx = getattr(getattr(turn, "request", None), "client_context", None)
        mode = getattr(client_ctx, "effective_mode", None)
        channel = str(getattr(mode, "value", mode) or "desktop").strip() or "desktop"
        owner = HostJobOwner(str(coords.get("profile_user_id") or ""), str(coords.get("session_id") or ""))
        return runtime.store.has_running_subagent(
            owner=owner,
            character_pack_id=str(coords.get("character_pack_id") or ""),
            channel=channel,
            exclude_agent_id=self_agent_id,
        )
    except Exception as exc:
        logger.warning("execution_rhythm_query_failed operation=%s error_type=%s",
                       "running_subagent", type(exc).__name__)
        return False


def _query_chat_pressure(
    engine: Any,
    turn: Any,
    *,
    pending_result_chars: int,
) -> tuple[int, int, float, str, str]:
    manager = getattr(engine, "memcore_manager", None)
    reader = getattr(manager, "chat_input_pressure_snapshot", None)
    if not callable(reader):
        return 0, 0, 0.0, "unavailable", ""
    try:
        provider_profile = str(
            getattr(getattr(turn.prompt, "execution_target", None), "protocol", "") or ""
        ).strip().lower()
        snap = reader(provider_profile=provider_profile, **_turn_memory_coordinates(turn))
    except Exception as exc:
        logger.warning("execution_rhythm_query_failed operation=chat_input_pressure error_type=%s", type(exc).__name__)
        return 0, 0, 0.0, "unavailable", ""
    if not isinstance(snap, Mapping) or not snap.get("available"):
        return 0, 0, 0.0, "unavailable", ""
    trigger_tokens = int(snap.get("tool_card_input_token_trigger") or 0)
    reported = int(snap.get("reported_input_tokens") or 0)
    generation = (snap.get("compaction_generation"), snap.get("projection_generation"))
    gen_token = ":".join(map(str, generation)) if all(type(value) is int for value in generation) else ""
    if trigger_tokens <= 0:
        return reported, 0, 0.0, "disabled", gen_token
    if reported <= 0:
        return 0, trigger_tokens, 0.0, "none", gen_token

    # Pending result size is only a forecast for the next reminder. It is
    # never sent to MemCore as measured chat pressure.
    delta_tokens = int(max(0, pending_result_chars) / 3.5)
    source = "reported_plus_pending" if delta_tokens > 0 else "reported"
    current_tokens = reported + delta_tokens
    pct = round(min(999.9, (current_tokens * 100.0) / float(trigger_tokens)), 1)
    return current_tokens, trigger_tokens, pct, source, gen_token


def build_evaluation_context(
    engine: Any,
    turn: Any,
    state: Any,
) -> RhythmEvaluationContext:
    rhythm_state = state.execution_rhythm_state
    origin, is_subagent = resolve_trigger_origin(turn)
    pending_chars = int(rhythm_state.get("pending_result_chars", 0))
    current_tokens, trigger_tokens, pressure_pct, pressure_source, gen_token = _query_chat_pressure(
        engine, turn, pending_result_chars=pending_chars
    )
    return RhythmEvaluationContext(
        trigger_origin=origin,
        session_id=str(turn.identity.session_id or ""),
        is_subagent=is_subagent,
        tool_rounds=int(state.budget.round_index),
        read_streak=int(rhythm_state.get("read_streak", 0)),
        rounds_since_anchor=int(rhythm_state.get("rounds_since_anchor", 0)),
        error_streak=int(rhythm_state.get("error_streak", 0)),
        last_error_summary=str(rhythm_state.get("last_error_summary") or "执行失败"),
        has_active_goal=_query_has_active_goal(engine, turn),
        has_running_subagent=_query_has_running_subagent(engine, turn),
        current_tokens=current_tokens,
        trigger_tokens=trigger_tokens,
        pressure_pct=pressure_pct,
        pressure_source=pressure_source,
        working_generation_token=gen_token,
    )


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def render_rule_message(rule: ExecutionRhythmRuleConfig, ctx: RhythmEvaluationContext) -> str:
    values = _SafeFormatDict(
        pressure_pct=f"{ctx.pressure_pct:.1f}".rstrip("0").rstrip("."),
        current_tokens=f"{ctx.current_tokens:,}",
        trigger_tokens=f"{ctx.trigger_tokens:,}",
        tool_rounds=str(ctx.tool_rounds),
        read_streak=str(ctx.read_streak),
        rounds_since_anchor=str(ctx.rounds_since_anchor),
        error_streak=str(ctx.error_streak),
        last_error_summary=ctx.last_error_summary or "执行失败",
    )
    body = rule.prompt_template.format_map(values).strip()
    if not body:
        return ""
    if body.startswith(REMINDER_PREFIX):
        return body
    return f"{REMINDER_PREFIX}\n{body}"


def evaluate_rules(
    config: ExecutionRhythmConfig,
    ctx: RhythmEvaluationContext,
    round_state: dict[str, Any],
    *,
    now_ts: int | None = None,
) -> tuple[list[tuple[ExecutionRhythmRuleConfig, str]], list[RhythmTriggerEvent]]:
    """Evaluate all configured rules against live context and anti-spam gates."""
    if not config.enabled:
        return [], []
    ts = int(now_ts if now_ts is not None else time.time())
    rule_runtime = round_state.setdefault("rules", {})
    fired: list[tuple[ExecutionRhythmRuleConfig, str]] = []
    events: list[RhythmTriggerEvent] = []

    for rule in config.rules:
        if not rule.enabled:
            continue
        rstate = rule_runtime.setdefault(
            rule.id,
            {
                "count": 0,
                "last_round": -999,
                "latched": False,
                "last_gen_token": "",
            },
        )
        condition_met, detail = _rule_condition_met(rule, ctx, rstate)
        if not condition_met:
            continue

        suppressed_reason = _suppression_reason(rule, ctx, rstate)
        if suppressed_reason:
            events.append(
                RhythmTriggerEvent(
                    timestamp=ts,
                    session_id=ctx.session_id,
                    trigger_origin=ctx.trigger_origin,
                    rule_id=rule.id,
                    rule_title=rule.title,
                    outcome="suppressed",
                    reason=suppressed_reason,
                    injection_mode=rule.injection_mode,
                    delivery_channel="none",
                    detail=detail,
                )
            )
            continue

        message = render_rule_message(rule, ctx)
        if not message:
            continue

        rstate["count"] = int(rstate.get("count", 0)) + 1
        rstate["last_round"] = ctx.tool_rounds
        if rule.id == "context_pressure":
            rstate["latched"] = True
            rstate["last_gen_token"] = ctx.working_generation_token
        fired.append((rule, message))
        events.append(
            RhythmTriggerEvent(
                timestamp=ts,
                session_id=ctx.session_id,
                trigger_origin=ctx.trigger_origin,
                rule_id=rule.id,
                rule_title=rule.title,
                outcome="triggered",
                reason="matched",
                injection_mode=rule.injection_mode,
                delivery_channel=rule.injection_mode,
                detail=detail,
            )
        )
    return fired, events


def _rule_condition_met(
    rule: ExecutionRhythmRuleConfig,
    ctx: RhythmEvaluationContext,
    rstate: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    if rule.id == "context_pressure":
        if ctx.trigger_tokens <= 0 or ctx.pressure_pct <= 0:
            return False, {}
        # Release latch when working compaction advances or pressure drops below hysteresis.
        if rstate.get("latched"):
            gen_changed = (
                bool(ctx.working_generation_token)
                and ctx.working_generation_token != str(rstate.get("last_gen_token") or "")
            )
            if ctx.pressure_pct <= float(rule.hysteresis_pct) or (
                gen_changed and ctx.pressure_pct < float(rule.threshold_pct)
            ):
                rstate["latched"] = False
        if ctx.pressure_pct < float(rule.threshold_pct):
            return False, {}
        return True, {
            "pressurePct": ctx.pressure_pct,
            "currentTokens": ctx.current_tokens,
            "triggerTokens": ctx.trigger_tokens,
            "source": ctx.pressure_source,
        }

    if rule.id == "unanchored_read_streak":
        if ctx.read_streak < rule.streak_threshold:
            return False, {}
        detail: dict[str, Any] = {
            "readStreak": ctx.read_streak,
            "roundsSinceAnchor": ctx.rounds_since_anchor,
            "toolRounds": ctx.tool_rounds,
        }
        if rule.suppress_if_active_goal and ctx.has_active_goal and ctx.read_streak >= rule.streak_threshold * 2:
            detail["activeGoalGraceExceeded"] = True
        return True, detail

    if rule.id == "subagent_guidance":
        if ctx.rounds_since_anchor < rule.streak_threshold and ctx.tool_rounds < rule.streak_threshold:
            return False, {}
        if ctx.rounds_since_anchor < max(2, rule.streak_threshold // 2):
            return False, {}
        return True, {"toolRounds": ctx.tool_rounds, "roundsSinceAnchor": ctx.rounds_since_anchor}

    if rule.id == "repeated_tool_friction":
        if ctx.error_streak < rule.streak_threshold:
            return False, {}
        return True, {"errorStreak": ctx.error_streak, "lastError": ctx.last_error_summary}

    return False, {}


def _suppression_reason(
    rule: ExecutionRhythmRuleConfig,
    ctx: RhythmEvaluationContext,
    rstate: dict[str, Any],
) -> str:
    if ctx.trigger_origin not in rule.scopes:
        return f"scope_excluded:{ctx.trigger_origin}"
    if rule.suppress_if_active_goal and ctx.has_active_goal:
        if not (
            rule.id == "unanchored_read_streak"
            and ctx.read_streak >= rule.streak_threshold * 2
        ):
            return "active_goal_present"
    if rule.suppress_if_running_subagent and ctx.has_running_subagent:
        return "running_subagent_present"
    if rule.max_triggers_per_turn > 0 and int(rstate.get("count", 0)) >= rule.max_triggers_per_turn:
        return "turn_limit_reached"
    if rule.id == "context_pressure" and rstate.get("latched"):
        return "hysteresis_latched"
    if rule.cooldown_rounds > 0 and (ctx.tool_rounds - int(rstate.get("last_round", -999))) <= rule.cooldown_rounds:
        return "cooldown_active"
    return ""


def _append_event_to_tool_tail(
    engine: Any,
    turn: Any,
    state: Any,
    *,
    rule: ExecutionRhythmRuleConfig,
    message: str,
    sequence_index: int,
) -> bool:
    manager = getattr(engine, "memcore_manager", None)
    turn_id = str(getattr(getattr(turn, "memory", None), "turn_id", "") or "").strip()
    if (
        manager is None
        or not getattr(manager, "enabled", False)
        or not turn_id
        or not callable(getattr(manager, "append_standalone_event", None))
        or not callable(getattr(engine, "_append_tool_history_batch", None))
    ):
        return False

    now_ts = int(time.time())
    coords = _turn_memory_coordinates(turn)
    digest = hashlib.sha256(
        f"{turn_id}\0{state.budget.round_index}\0{rule.id}\0{sequence_index}".encode("utf-8")
    ).hexdigest()[:16]
    source_id = f"execution-rhythm:{digest}"
    recorded = manager.append_standalone_event(
        {
            "event_type": "execution_rhythm_reminder",
            "source": "host.execution_rhythm",
            "fields": {
                "rule_id": rule.id,
                "message": message,
            },
        },
        source_id=source_id,
        turn_id=turn_id,
        timestamp=max(int(getattr(turn.request, "now_ts", 0) or 0), now_ts),
        **coords,
    )
    if not isinstance(recorded, Mapping) or not recorded.get("ok"):
        logger.warning("execution_rhythm_append_rejected stage=event")
        return False

    provider_profile = str(
        getattr(getattr(turn.prompt, "execution_target", None), "protocol", "") or ""
    ).strip().lower()
    if not provider_profile and callable(getattr(engine, "_chat_provider_protocol_for_memcore", None)):
        provider_profile = str(
            engine._chat_provider_protocol_for_memcore(
                chat_model_override=getattr(turn.prompt, "chat_model_override", ""),
                execution_target=getattr(turn.prompt, "execution_target", None),
            )
            or ""
        ).strip().lower()

    projection = engine._append_tool_history_batch(
        tool_history_turns=state.tool_history_turns,
        items=[],
        trace_source_ids=[source_id],
        media_source_ids=[],
        model_image_inputs=[],
        append_only=True,
        memcore_turn_id=turn_id,
        provider_profile=provider_profile,
        current_user_source_id=str(getattr(turn.memory, "source_id", "") or ""),
        **coords,
    )
    if not isinstance(projection, Mapping) or not projection.get("ok"):
        logger.warning("execution_rhythm_append_rejected stage=projection")
        return False
    if source_id not in turn.prompt.exclude_source_ids:
        turn.prompt.exclude_source_ids.append(source_id)
    return True


def _rhythm_latches(engine: Any, turn: Any) -> dict[str, str]:
    """Cross-turn latch per session, keyed by rule id with the generation that latched it.

    ``ToolRoundState`` is rebuilt for every turn, so a latch kept only there
    would let the same reminder fire again on each new turn while its condition
    still holds. Only the latch and its generation cross the turn boundary; the
    per-round counters stay round-scoped.
    """
    return SessionLedger(engine).namespace(getattr(turn, "identity", None), "execution_rhythm")


def apply_execution_rhythm(
    engine: Any,
    turn: Any,
    state: Any,
) -> tuple[bool, list[str]]:
    """Evaluate execution rhythm after a tool round and deliver reminders.

    Returns ``(history_appended, ephemeral_messages)``.
    """
    service = getattr(engine, "execution_rhythm_service", None)
    if service is None:
        return False, []
    config, _rev = service.load_config()
    if not config.enabled:
        return False, []

    ctx = build_evaluation_context(engine, turn, state)
    latches = _rhythm_latches(engine, turn)
    rule_runtime = state.execution_rhythm_state.setdefault("rules", {})
    for rule_id, gen_token in latches.items():
        entry = rule_runtime.setdefault(rule_id, {"count": 0, "last_round": -999})
        entry["latched"] = True
        entry["last_gen_token"] = gen_token
    fired, events = evaluate_rules(config, ctx, state.execution_rhythm_state)
    # Persist what this turn decided, so a cleared latch also stays cleared.
    for rule_id, entry in rule_runtime.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("latched"):
            latches[rule_id] = str(entry.get("last_gen_token") or "")
        else:
            latches.pop(rule_id, None)
    history_appended = False
    ephemeral_messages: list[str] = []

    updated_events: list[RhythmTriggerEvent] = []
    fired_channels: dict[str, str] = {}
    for idx, (rule, message) in enumerate(fired):
        delivered_as = "ephemeral_once"
        if rule.injection_mode == "append_event":
            try:
                appended = _append_event_to_tool_tail(
                    engine, turn, state, rule=rule, message=message, sequence_index=idx)
            except Exception as exc:
                # A reminder is auxiliary: retain a visible fallback, not a failed turn.
                logger.warning("execution_rhythm_append_failed rule=%s error_type=%s",
                               rule.id, type(exc).__name__)
                appended = False
            if appended:
                history_appended = True
                delivered_as = "append_event"
            else:
                ephemeral_messages.append(message)
        else:
            ephemeral_messages.append(message)
        fired_channels[rule.id] = delivered_as

    for event in events:
        if event.outcome == "triggered" and event.rule_id in fired_channels:
            updated_events.append(
                RhythmTriggerEvent(
                    timestamp=event.timestamp,
                    session_id=event.session_id,
                    trigger_origin=event.trigger_origin,
                    rule_id=event.rule_id,
                    rule_title=event.rule_title,
                    outcome=event.outcome,
                    reason=("append_event_fallback" if event.injection_mode == "append_event"
                            and fired_channels[event.rule_id] != "append_event" else event.reason),
                    injection_mode=event.injection_mode,
                    delivery_channel=fired_channels[event.rule_id],
                    detail=event.detail,
                )
            )
        else:
            updated_events.append(event)

    if updated_events:
        service.record_events(updated_events)
        for ev in updated_events:
            if ev.outcome == "triggered":
                logger.info(
                    "execution_rhythm_triggered session=%s origin=%s rule=%s channel=%s",
                    ev.session_id,
                    ev.trigger_origin,
                    ev.rule_id,
                    ev.delivery_channel,
                )

    if history_appended:
        # Reset pending result estimate once events are synced into tool tail.
        state.execution_rhythm_state["pending_result_chars"] = 0
    return history_appended, ephemeral_messages


__all__ = [
    "apply_execution_rhythm",
    "build_evaluation_context",
    "evaluate_rules",
    "record_batch_into_round_state",
    "render_rule_message",
    "resolve_trigger_origin",
]
