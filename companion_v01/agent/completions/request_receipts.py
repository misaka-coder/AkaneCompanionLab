"""Identify task terminal evidence in actual model input before successful-response consumption."""
from __future__ import annotations

import json
import re
from contextlib import nullcontext

from companion_v01.jobs.results import completion_result
from companion_v01.jobs.agent_sessions import invocation_key
from companion_v01.jobs.tools.receipts import _registered_failure_result
from companion_v01.tools.protocol.schema import native_tool_model_name_map
from companion_v01.tools.results.feedback import append_structured_artifact_receipts, shape_tool_followup
from services.tool_history import isolate_tool_history
from companion_v01.tools.protocol.names import canonical_tool_name
from companion_v01.tools.protocol.references import resolve_task_reference, job_reference_context
from .collection import completion_boundary_job_id


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(block.get("text") or "") for block in content
                         if isinstance(block, dict) and block.get("type") == "text")
    return ""


def _exchanges(messages):
    """Read intact native pairs, retaining call identity in both protocols."""
    calls, results = {}, {}
    for message in isolate_tool_history(messages).messages:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                function = call["function"]
                try:
                    arguments = json.loads(function["arguments"])
                except (ValueError, TypeError):
                    continue
                calls[call["id"]] = (function["name"], arguments)
            blocks = message.get("content") if isinstance(message.get("content"), list) else []
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls[block["id"]] = (block["name"], block["input"])
        elif message.get("role") == "tool":
            results[message["tool_call_id"]] = _text(message.get("content"))
        elif message.get("role") == "user" and isinstance(message.get("content"), list):
            for block in message["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    results[block["tool_use_id"]] = _text(block.get("content"))
    return [(call_id, *call, results[call_id]) for call_id, call in calls.items() if call_id in results]


def _direct_result_text(engine, job):
    result = completion_result(job, identity=False)
    # A live managed result can be empty; completion_result's no-output label
    # is for the idle presenter, not the original tool-history projection.
    if not job.result_summary and not job.last_error:
        result.followup_context = ""
    text = append_structured_artifact_receipts(result.followup_context, stream_events=result.stream_events)
    shaped = shape_tool_followup(result.followup_envelope.with_content(text)
        if result.followup_envelope is not None else text, tool_type=job.capability_id)
    return engine._sanitize_tool_trace_text(shaped)


def _projection_visible_text(text):
    """Return the form the model actually saw after projection-side masking.

    A receipt is confirmed against real model input, so the comparison has to
    allow for projection-layer masking that the host did not apply itself:
    literal key formats are still hidden there.  Anything the projection layer
    rewrote by name would diverge from the host's own evidence, which is why
    that guessing was removed from the projection instead of being mirrored
    here.
    """

    try:
        from memcore import sanitize_timeline_value
    except Exception:
        return None
    try:
        sanitized, _status = sanitize_timeline_value(text)
    except Exception:
        return None
    return sanitized if isinstance(sanitized, str) else None


def _receipt_text_matches(text, expected):
    if text == expected:
        return True
    projected = _projection_visible_text(expected)
    return projected is not None and text == projected


def _matches_direct_result(engine, job, text):
    if _receipt_text_matches(text, _direct_result_text(engine, job)):
        return True
    # Admission can fail after the durable job was created. Its original
    # public failure receipt differs from the later idle result presenter.
    if job.status == "failed" and job.last_error:
        result = _registered_failure_result(job.capability_id, job_id=job.job_id, job=job, reason=job.last_error)
        return _receipt_text_matches(text, engine._sanitize_tool_trace_text(result.followup_context))
    return False


def _shell_terminal_text(job, run_id, text, *, task_ref=""):
    """Recognize producer-owned terminal markers, never a running output page."""
    lines = text.splitlines()
    try:
        facts = json.loads(lines[0]) if lines else None
    except ValueError:
        facts = None
    if isinstance(facts, dict) and facts.get("task_ref", facts.get("run_id")) in {run_id, task_ref or run_id}:
        status = facts.get("task_status", facts.get("status"))
        if job.status == "succeeded":
            return status == "completed" and facts.get("exit_code") == 0
        if job.status == "failed":
            return status in {"failed", "timed_out"}
        if job.status == "cancelled":
            return status == "cancelled"
    if isinstance(facts, dict):
        return False
    if any(line.startswith("[running:") for line in lines):
        return False
    if job.status == "succeeded":
        marker = f"[exit code: 0; run_id={run_id}]"
        return marker in lines
    if job.status == "failed":
        return any(re.fullmatch(r"\[(?:exit code: -?\d+; reason=[^\r\n]+|timed out; reason=[^\r\n]+; process_group=terminated)\]", line)
                   for line in lines)
    if job.status == "cancelled":
        return any(re.fullmatch(r"\[cancelled; reason=[^\r\n]+\]", line) for line in lines)
    return False


def request_completion_jobs(engine, work, context, request, *, reference_context=None):
    """Return scope-verified jobs whose terminal evidence is actually present.

    Direct managed results resolve through the existing invocation index and
    must equal the durable terminal presentation (an accepted/running result
    must not consume a job that happened to finish later). Explicit status
    queries resolve their authorized public job ID and terminal header. Host
    boundary events resolve their trusted source IDs and exact visible text.
    No result-body search or pending-completion-library scan occurs.
    """
    owner, pack, channel, _turn_id = work.key
    store = work.registry.store
    jobs = {}
    aliases = native_tool_model_name_map(context.get("native_tools"))
    projection = context.get("memcore_projection_read") or {}
    descriptors = [item for item in projection.get("current_turn_messages") or [] if isinstance(item, dict)]
    # Closed earlier turns can also be replayed as history in a later request.
    history = list(context.get("history_turns") or [])
    start = int(context.get("memcore_history_start_index") or 0)
    projected_history = history[start:]
    source_groups = list(projection.get("history_message_source_ids") or [])
    # The high-water protection trims oldest complete history groups while
    # retaining the original surface metadata. Align the surviving suffix,
    # not the old first source IDs, before identifying boundary events.
    source_groups = source_groups[-len(projected_history):] if projected_history else []
    for payload, sources in zip(projected_history, source_groups):
        descriptors.append({"payload": payload, "source_ids": sources})
    actual = list(request.get("history_messages") or [])
    authoritative = [item.get("payload") or {} for item in descriptors if item.get("source_ids")]
    owned_pairs = set((call_id, name, json.dumps(args, sort_keys=True), text)
                      for call_id, name, args, text in _exchanges(authoritative))
    # A transient host turn or narrow current-turn recovery may deliberately
    # have no durable freeze observer. Its already-authorized, in-memory tool
    # history is still a real input, but it can only confirm live references;
    # it cannot recover arbitrary jobs without source-owned descriptors.
    live_pairs = set((call_id, name, json.dumps(args, sort_keys=True), text)
                     for call_id, name, args, text in _exchanges(context.get("post_user_turns") or []))
    live_ids = set(work.queried) | set(work.offered)

    def eligible(job):
        return (job is not None and job.owner == owner and job.character_pack_id == pack and job.channel == channel
                and job.status in {"succeeded", "failed", "cancelled"} and not job.model_consumed_by
                and (job.payload.get("agent_session") or {}).get("agent_id", "") == work.agent_id
                and not job.scope_revoked_reason and not job.payload.get("task_scope"))

    read_scope = getattr(store, "read_connection_scope", None)
    with (read_scope() if callable(read_scope) else nullcontext()):
        for call_id, name, arguments, text in _exchanges(actual):
            identity = (call_id, name, json.dumps(arguments, sort_keys=True), text)
            source_owned = identity in owned_pairs
            if not source_owned and identity not in live_pairs:
                continue
            capability_id = canonical_tool_name(aliases.get(name, name))
            if capability_id == "capability_invoke":
                # Execution routes the carrier to this target, while native
                # history retains the original name and outer arguments. Match
                # that intact pair first, then resolve the same job identity.
                target = arguments.get("capability_id") if isinstance(arguments, dict) else None
                values = arguments.get("arguments") if isinstance(arguments, dict) else None
                if not isinstance(target, str) or not target or not isinstance(values, dict):
                    continue
                capability_id, arguments = canonical_tool_name(target), values
            if capability_id == "read_task_output" and isinstance(arguments, dict):
                reference = str(arguments.get("task_ref") or arguments.get("run_id") or "")
                try:
                    public_id = resolve_task_reference(store, reference_context, reference) if reference_context else reference
                except ValueError:
                    continue
                job = (store.get(public_id, owner=owner) if public_id.startswith("job_") else
                    store.execution_job(owner=owner, run_id=public_id))
                if not eligible(job) or (not source_owned and job.job_id not in live_ids):
                    continue
                producer_context = job_reference_context(job)
                try:
                    first = text.partition("\n")[0]
                    facts = json.loads(first) if first.startswith("{") else {}
                    produced_ref = str(facts.get("task_ref") or "") if isinstance(facts, dict) else ""
                    if not produced_ref and first.startswith("task_ref="):
                        produced_ref = first[len("task_ref="):].split(";", 1)[0]
                    if produced_ref and resolve_task_reference(store, producer_context, produced_ref) != public_id:
                        continue
                except ValueError:
                    continue
                if job.capability_source == "execution":
                    if job.payload.get("run_id") == public_id and _shell_terminal_text(job, public_id, text, task_ref=produced_ref or reference):
                        jobs[job.job_id] = job
                    continue
                header = f"job_id={job.job_id}; tool={job.capability_id}; status={job.status}"
                page_header = f"job_id={job.job_id}; status={job.status}; next_cursor="
                short_header = f"task_ref={produced_ref}; tool={job.capability_id}; status={job.status}"
                short_page = f"task_ref={produced_ref}; status={job.status}; next_cursor="
                try:
                    facts = json.loads(text.partition("\n")[0])
                except ValueError:
                    facts = {}
                view_terminal = (isinstance(facts, dict) and facts.get("task_ref") == (produced_ref or reference)
                    and facts.get("task_status") == job.status and facts.get("output_source") == "tool_result")
                if (text.startswith(header + "\n") or text.startswith(header + "; reason=") or text.startswith(page_header)
                    or text.startswith(short_header + "\n") or text.startswith(short_header + ";")
                    or text.startswith(short_page) or view_terminal):
                    jobs[job.job_id] = job
            else:
                job = store.get_by_key(owner=owner, capability_source="tool", capability_id=capability_id,
                    idempotency_key=invocation_key(work.agent_id, call_id))
                if (eligible(job) and (source_owned or job.job_id in live_ids)
                    and job.tool_call_id == call_id and _matches_direct_result(engine, job, text)):
                    jobs[job.job_id] = job

        actual_texts = {_text(message.get("content")) for message in actual
                        if isinstance(message, dict) and message.get("role") == "user"}
        for descriptor in descriptors:
            payload = descriptor.get("payload") or {}
            if payload.get("role") != "user" or _text(payload.get("content")) not in actual_texts:
                continue
            for source_id in descriptor.get("source_ids") or []:
                source_id = str(source_id)
                job_id = completion_boundary_job_id(source_id)
                if not job_id:
                    continue
                job = store.get(job_id, owner=owner)
                if eligible(job) and source_id.partition(":boundary")[0] == job.completion_event_id:
                    jobs[job.job_id] = job
    return list(jobs.values())
