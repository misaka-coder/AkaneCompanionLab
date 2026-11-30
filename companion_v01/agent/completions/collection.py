"""Collect host terminal facts at the same boundary for both model transports."""
import logging
import re
import time

from companion_v01.jobs.contracts import HostJobOwner
from ..controls.cancellation import cancellation_requested, current_cancellation_check

logger = logging.getLogger("akane.turn_completions")


def completion_boundary_source_id(completion_event_id, turn_id):
    """A request-bound presentation is not the Job's one terminal identity."""
    if not turn_id or not re.fullmatch(r"[A-Za-z0-9_.:-]+", turn_id):
        raise ValueError("completion_boundary_turn_id_invalid")
    source_id = completion_event_id + ":boundary:" + turn_id
    if not completion_boundary_job_id(source_id):
        raise ValueError("completion_boundary_event_id_invalid")
    return source_id


def completion_boundary_job_id(source_id):
    """Parse only host boundary sources; retain the legacy frozen format."""
    match = re.fullmatch(r"job-completed:(job_[0-9a-f]{32}):boundary(?::[A-Za-z0-9_.:-]+)?", source_id)
    return match.group(1) if match else ""


def collect_agent_messages(engine, turn, state):
    """Admit explicit messages at a safe boundary, without requiring a reply."""
    if turn.agent_session is not None:
        from ..subagents.inputs import collect_session_inputs
        return collect_session_inputs(engine, turn, state)
    from companion_v01.conversation.agent_messages import AgentMessageScope
    service = getattr(engine, "agent_messages", None)
    if service is None:
        return False
    event = turn.request.plugin_external_event or {}
    # The queue owns this input; it must not also be appended as live steering.
    current_id = (event.get("data") or {}).get("message_id", "")
    scope = AgentMessageScope(profile_user_id=turn.identity.profile_user_id, session_id=turn.identity.session_id,
        character_pack_id=turn.identity.character_pack_id, actor_stable_id=turn.identity.actor_stable_id,
        channel=str(turn.request.client_context.effective_mode.value))
    added = False
    for record in service.pending_parent_messages(scope):
        message = record["question"]
        if message["message_id"] == current_id:
            continue
        # A different actual caller cannot inject model decisions into a more
        # privileged running turn. Its accepted input stays in the normal queue.
        fields = message["request"]
        if fields.get("actor", "") != turn.identity.actor_stable_id:
            continue
        recorded = engine.memcore_manager.append_standalone_event(
            {"event_type": "agent.message", "source": "host.agent_messages", "fields": fields},
            source_id="agent-message:" + message["message_id"], turn_id=turn.memory.turn_id,
            profile_user_id=scope.profile_user_id, session_id=scope.session_id,
            character_pack_id=scope.character_pack_id)
        if not recorded.get("ok"):
            raise RuntimeError("agent_message_trace_failed")
        receipt = service.record_parent_message(message["message_id"], owner=HostJobOwner(scope.profile_user_id, scope.session_id))
        if not receipt.get("ok"):
            raise RuntimeError("agent_message_receipt_failed")
        state.tool_followups.append(engine._render_external_event_memory_content(
            {"event_type": "agent.message", "source": "host.agent_messages", "data": fields}))
        added = True
    return added


def begin_turn_work(engine, turn):
    runtime = getattr(engine, "host_tool_jobs", None)
    registry = getattr(runtime, "completion_work", None)
    if registry is None or turn.persistence.speculative_voice_candidate:
        return None
    coordinator = getattr(engine, "turn_coordinator", None)
    def cancelled():
        return bool(cancellation_requested() or (coordinator is not None and turn.request.turn_control_id
            and coordinator.stop_requested(turn.request.turn_control_id)))
    coordinates = turn.agent_session.parent_coordinates if turn.agent_session else {
        "profile_user_id": turn.identity.profile_user_id, "session_id": turn.identity.session_id,
        "character_pack_id": turn.identity.character_pack_id}
    config = turn.prompt.request_projection_state.get("_agent_config")
    model = config.model_client if config else engine.llm
    return registry.begin(owner=HostJobOwner(coordinates["profile_user_id"], coordinates["session_id"]),
        character_pack_id=coordinates["character_pack_id"],
        channel=str(turn.request.client_context.effective_mode.value), turn_id=turn.memory.turn_id,
        agent_id=turn.agent_session.agent_id if turn.agent_session else "",
        request_bound=bool(getattr(model, "supports_request_observer", False)),
        cancelled=cancelled)


def seed_idle_completion_results(engine, turn, state):
    """Resolve trusted queue job IDs after the original scope was restored."""
    from companion_v01.jobs.results import completion_result
    from companion_v01.tools.results.continuation import job_followup
    store = getattr(engine, "job_store", None)
    evidence = []
    from companion_v01.jobs.agent_sessions import restore_session
    coordinates = turn.agent_session.parent_coordinates if turn.agent_session else {
        "profile_user_id": turn.identity.profile_user_id, "session_id": turn.identity.session_id,
        "character_pack_id": turn.identity.character_pack_id}
    for job_id in turn.request.payload.get("_host_completion_job_ids", []):
        job = store.get(job_id, owner=HostJobOwner(coordinates["profile_user_id"], coordinates["session_id"]))
        if (job is None or job.scope_revoked_reason or job.cancel_requested or job.model_consumed_by
            or job.status not in {"succeeded", "failed", "cancelled"} or job.payload.get("task_scope")
            or not job_followup(job).requires_model
            or job.character_pack_id != coordinates["character_pack_id"]
            or job.channel != turn.request.client_context.effective_mode.value):
            continue
        destination = restore_session(job)
        if (destination.agent_id if destination else "") != (turn.agent_session.agent_id if turn.agent_session else ""):
            continue
        evidence.append((job, completion_result(job, store=store)))
    if not evidence:
        return
    turn.prompt.user_images = engine._merge_tool_model_image_inputs(
        turn.prompt.user_images, [result for _, result in evidence])
    _append_completion_evidence(engine, turn, state, evidence)
    work = state.completion_work
    if work is not None:
        for job, _result in evidence:
            # Register only after successful presentation. Native observers
            # still replace candidates from the actual request; legacy clients
            # retain their explicit queried-input (not provider-wire) contract.
            work.query(job)


def collect_turn_completions(engine, turn, state):
    work = state.completion_work
    if work is None:
        return False
    started = time.monotonic()
    evidence = work.collect()
    if not evidence:
        return False
    _append_completion_evidence(engine, turn, state, [(item.job, item.result) for item in evidence])
    logger.info("tool_completion_boundary count=%s bytes=%s duration_ms=%.3f", len(evidence),
        sum(len(item.result.followup_context.encode("utf-8")) for item in evidence),
        (time.monotonic() - started) * 1000)
    return True


def _append_completion_evidence(engine, turn, state, evidence):
    """Publish a per-turn presentation of the original terminal evidence."""
    manager = getattr(engine, "memcore_manager", None)
    source_ids = []
    results = []
    for job, result in evidence:
        source_id = completion_boundary_source_id(job.completion_event_id, turn.memory.turn_id)
        if source_id in turn.prompt.exclude_source_ids:
            continue
        recorded = manager.append_completion_boundary_event(
            {"event_type": "task.work.completed", "source": "host.jobs",
             "fields": {"job_id": job.job_id, "completion_event_id": job.completion_event_id,
                        "result": engine._sanitize_tool_trace_text(result.followup_context)}},
            source_id=source_id, turn_id=turn.memory.turn_id,
            profile_user_id=turn.identity.profile_user_id, session_id=turn.identity.session_id,
            character_pack_id=turn.identity.character_pack_id,
            timestamp=int(job.finished_at or time.time()),
        )
        if not recorded.get("ok"):
            raise RuntimeError("completion_trace_not_saved:" + str(recorded.get("reason") or recorded.get("status") or "unknown"))
        source_ids.append(source_id)
        results.append(result)
    if not results:
        return
    images = engine._merge_tool_model_image_inputs([], results)
    if images:
        turn.prompt.execution_target = engine._recompute_turn_execution_target(
            current_target=turn.prompt.execution_target, tool_results=results,
            chat_model_override=turn.prompt.chat_model_override)
    media_ids = engine._record_memcore_tool_media_input(model_image_inputs=images,
        related_source_ids=source_ids, profile_user_id=turn.identity.profile_user_id,
        session_id=turn.identity.session_id, character_pack_id=turn.identity.character_pack_id,
        now_ts=turn.request.now_ts, memcore_turn_id=turn.memory.turn_id) if images else []
    if images and not media_ids:
        raise RuntimeError("completion_media_trace_failed")
    projected = engine._append_tool_history_batch(
        tool_history_turns=state.tool_history_turns, items=[], trace_source_ids=source_ids,
        media_source_ids=media_ids, model_image_inputs=images,
        append_only=True, memcore_turn_id=turn.memory.turn_id,
        provider_profile=str(getattr(turn.prompt.execution_target, "protocol", "") or ""),
        current_user_source_id=turn.memory.source_id, profile_user_id=turn.identity.profile_user_id,
        session_id=turn.identity.session_id, character_pack_id=turn.identity.character_pack_id,
    )
    if not projected.get("ok"):
        raise RuntimeError("completion_projection_failed")
    state.tool_results.extend(results)
    state.tool_events.extend(event for result in results for event in result.stream_events)
    record_completion_dialogues(engine, turn, state, results)
    turn.prompt.exclude_source_ids.extend(source_id for source_id in [*source_ids, *media_ids]
                                         if source_id not in turn.prompt.exclude_source_ids)


def record_completion_dialogues(engine, turn, state, results):
    raw_turns = [raw for result in results for raw in result.raw_turns]
    if raw_turns:
        engine._record_tool_dialogue_turns(raw_turns=raw_turns,
            tool_turns=state.tool_turns, recent_raw_for_turn=state.recent_raw_for_turn,
            profile_user_id=turn.identity.profile_user_id, session_id=turn.identity.session_id,
            character_pack_id=turn.identity.character_pack_id, now_ts=turn.request.now_ts)


def turn_wait_cancelled(engine, turn):
    check = current_cancellation_check()
    coordinator = getattr(engine, "turn_coordinator", None)
    def cancelled():
        return bool((check is not None and check()) or (coordinator is not None
            and turn.request.turn_control_id and coordinator.has_pending_controls(turn.request.turn_control_id)))
    return cancelled
