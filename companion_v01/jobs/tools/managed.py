"""Join foreground waits, explicit background calls and task controls to the same runner.

[关系说明] ../docs/execution_lifecycle.md#前台等待与查询
"""
from __future__ import annotations

import copy
import threading
import time
from contextvars import copy_context
from dataclasses import dataclass, field, replace

from companion_v01.execution.contracts import normalize_status_wait_seconds, EXEC_STATUS_RESULT_MAX_BYTES
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.results import completion_result
from companion_v01.jobs.tools.receipts import (
    _job_accepted_result,
    _job_failure_result,
    _program_capability_result,
)
from companion_v01.tools.contracts import ToolExecutionResult, ToolFollowupEnvelope
from companion_v01.tools.protocol.references import (
    task_reference, resolve_task_call, reference_error_result, page_reference,
)
from companion_v01.tools.scheduling.wait import foreground_wait_seconds, batch_wait_seconds


_CANCEL_CONFIRM_GRACE_SECONDS = 3.0


@dataclass
class ManagedCall:
    context: object
    dispatch: object
    variables: object = field(default_factory=copy_context)
    completed: threading.Event = field(default_factory=threading.Event)
    released: bool = False
    result: ToolExecutionResult | None = None


class ManagedToolMixin:
    def invoke(self, *, handler, capability_id, invocation_id, call, context,
               dispatch, domain_profile_id="", background=False):
        started = time.monotonic()
        execution = ManagedCall(context, dispatch)
        # submit performs adapter admission/approval and retains the exact
        # implementation before the worker can start. Context stays in process.
        accepted = self.submit(handler=handler, capability_id=capability_id, invocation_id=invocation_id,
            call=call, context=context, domain_profile_id=domain_profile_id, managed=execution)
        job_id = accepted.state_updates.get("capability_execution", {}).get("job_id")
        if not job_id:
            return accepted
        owner = HostJobOwner(context.profile_user_id, context.session_id)
        with self._lock:
            execution = self._managed_calls.get(job_id, execution)
        admitted_ms = (time.monotonic() - started) * 1000
        waiting = time.monotonic()
        remaining = 0 if background else foreground_wait_seconds(batch_wait_seconds())
        deadline = waiting + remaining
        while not background and not execution.completed.is_set():
            if context.cancel_requested and context.cancel_requested():
                self.store.request_cancel(job_id, owner=owner)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            execution.completed.wait(min(remaining, .1))
        with self._lock:
            job = self.store.get(job_id, owner=owner)
            direct = not background and job is not None and job.status in {"succeeded", "failed", "cancelled"}
            execution.released = True
            if execution.completed.is_set():
                self._managed_calls.pop(job_id, None)
        if job is None:
            return _job_failure_result(capability_id, "host_job_not_found", context=context)
        if direct:
            # The next successful model response acknowledges this actual
            # result. Recovery cannot notify it a second time in the meantime.
            if context.parent_task_scope is None and context.result_consumer != "program":
                self.completion_work.query(job, consumed_by=job.turn_id)
            for scope in (context.execution_scope, context.parent_task_scope):
                if scope is not None and scope.pending_work is not None:
                    scope.pending_work.acknowledge(job_id)
            result = copy.deepcopy(execution.result) if execution.result is not None else completion_result(job, identity=False)
            if context.parent_task_scope is not None or getattr(context, "result_consumer", "model") == "program":
                reference = task_reference(self.store, context, job_id)
                updates = dict(result.state_updates) if isinstance(result.state_updates, dict) else {}
                exec_state = updates.get("capability_execution")
                exec_updates = dict(exec_state) if isinstance(exec_state, dict) else {}
                exec_updates.setdefault("tool_type", capability_id)
                exec_updates.setdefault("status", job.status)
                if not exec_updates.get("job_id"):
                    exec_updates["job_id"] = job_id
                if not exec_updates.get("task_ref"):
                    exec_updates["task_ref"] = reference
                updates["capability_execution"] = exec_updates
                result.state_updates = updates
                if (
                    execution.result is None
                    and result.capability_result is None
                    and getattr(context, "result_consumer", "model") == "program"
                ):
                    reason = str(job.last_error or ("host_job_cancelled" if job.status == "cancelled" else ""))
                    terminal_payload = {
                        "status": job.status,
                        "job_id": job_id,
                        "task_ref": reference,
                        "summary": result.followup_context,
                    }
                    if reason:
                        terminal_payload["reason"] = reason
                    result.capability_result = _program_capability_result(
                        context,
                        is_error=job.status in {"failed", "cancelled"},
                        status=job.status,
                        reason=reason,
                        content=terminal_payload,
                    )
        else:
            result = _job_accepted_result(capability_id, job_id=job_id,
                task_ref=task_reference(self.store, context, job_id),
                duplicate=accepted.state_updates.get("capability_execution", {}).get("duplicate", False),
                job_status=job.status, control_state=job.control_state,
                context=context)
            # No new implicit window after control was handed back.
            if (
                job.completion_status == "pending"
                and not (job.completion_mode == "silent" and job.memory_mode == "current_turn")
                and context.parent_task_scope is None
                and context.result_consumer != "program"
            ):
                self._schedule_completion(job)
        result.execution_timing.update(admission_ms=round(admitted_ms, 3),
            foreground_wait_ms=round((time.monotonic() - waiting) * 1000, 3))
        return result

    def _execute_managed(self, job, execution):
        from companion_v01.tools.scheduling.batch import cancelled_tool_result
        from companion_v01.tools.results.continuation import bind_result_followup
        with self._lock:
            handler = self._admitted_handlers.get(job.job_id)
        context = execution.context
        original_cancel = context.cancel_requested
        cancelled = lambda: self._cancel_requested(job) or bool(original_cancel and original_cancel())
        context = replace(context, cancel_requested=cancelled,
            followup_default=job.payload["followup"]["default"])
        def run():
            if cancelled():
                return cancelled_tool_result(job.capability_id)
            check = getattr(handler, "invocation_grant_active", None)
            if callable(check) and not check():
                self.store.revoke_job_capability(job.job_id, owner=job.owner)
                return cancelled_tool_result(job.capability_id)
            result = execution.dispatch(context, dict(job.payload["call"]), handler)
            if not isinstance(result, ToolExecutionResult):
                raise TypeError("tool_result_required")
            if callable(check) and not check():
                self.store.revoke_job_capability(job.job_id, owner=job.owner)
            return bind_result_followup(result, context=context,
                default=result.followup.mode if result.followup is not None else context.followup_default,
                allow_end=job.payload["call"].get("finish_turn") is True, delivery_managed=True)
        started = time.monotonic()
        result = execution.variables.run(run)
        result.execution_timing["business_execution_ms"] = round((time.monotonic() - started) * 1000, 3)
        execution.result = result
        return result

    def task_control(self, *, tool_type, call, context):
        """Use the same public job ID; controls never enter the business pool."""
        if tool_type not in {"read_task_output", "cancel_task"}:
            return None
        try:
            call = resolve_task_call(self.store, context, call)
        except ValueError as error:
            return reference_error_result(tool_type, error, context=context)
        job_id = str(call.get("run_id") or "")
        if not job_id.startswith("job_") or tool_type not in {"read_task_output", "cancel_task"}:
            return None
        owner = HostJobOwner(context.profile_user_id, context.session_id)
        job = self.store.get(job_id, owner=owner)
        actor = str(context.request_context.get("actor_stable_id") or "")
        task_id = getattr(context.execution_scope, "task_id", "")
        if (job is None or job.capability_source not in {"tool", "subagent"} or job.character_pack_id != context.character_pack_id
            or job.channel != context.client_mode
            or (job.payload.get("task_scope") or {}).get("task_id", "") != task_id
            or (job.capability_source == "tool" and (job.payload.get("agent_session") or {}).get("agent_id", "")
                != (context.agent_session.agent_id if context.agent_session else ""))
            or (str((job.payload.get("request_context") or job.payload.get("execution_context") or {}).get("actor_stable_id") or "") not in {"", actor})):
            return ToolExecutionResult(tool_type=tool_type,
                capability_result=_program_capability_result(
                    context,
                    is_error=True,
                    status="unknown",
                    reason="host_job_not_found",
                    content={"status": "unknown", "reason": "host_job_not_found"},
                ),
                followup_context="<tool_use_error>Task unavailable in this execution scope.</tool_use_error>",
                stream_events=[{"type": "tool_execution_failed", "status": "unknown", "reason": "host_job_not_found"}])
        reference = task_reference(self.store, context, job_id)
        if tool_type == "cancel_task":
            subagents = getattr(self.engine, "host_subagent_jobs", None)
            cancelled = subagents.control(job_id, owner=owner, action="stop") if (
                job.capability_source == "subagent" and subagents is not None) else self.store.request_cancel(job_id, owner=owner)
            job = self.store.get(job_id, owner=owner)
            if cancelled.get("ok"):
                # Drop the live result reference immediately; terminal storage
                # remains queryable, but cancellation cannot wake this consumer.
                self.completion_work.hold(job)
                deadline = time.monotonic() + _CANCEL_CONFIRM_GRACE_SECONDS
                with self._job_condition:
                    while job.status == "running":
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self._job_condition.wait(min(.1, remaining))
                        job = self.store.get(job_id, owner=owner)
                if job.status in {"succeeded", "failed", "cancelled"}:
                    cancelled = {"ok": True, "status": job.status,
                        "reason": "host_job_cancelled" if job.status == "cancelled" else "host_job_already_terminal"}
                    for scope in (context.execution_scope, context.parent_task_scope):
                        if scope is not None and scope.pending_work is not None:
                            scope.pending_work.acknowledge(job_id)
                elif job.status == "running":
                    cancelled = {"ok": False, "status": "cancel_failed", "reason": "termination_not_confirmed"}
            cancel_payload = {
                "status": cancelled["status"],
                "reason": cancelled["reason"],
                "task_ref": reference,
                "ok": bool(cancelled.get("ok")),
            }
            return ToolExecutionResult(tool_type=tool_type,
                capability_result=_program_capability_result(
                    context,
                    is_error=not bool(cancelled.get("ok")),
                    status=str(cancelled["status"]),
                    reason=str(cancelled["reason"]),
                    content=cancel_payload,
                ),
                followup_context=f"task_ref={reference}; status={cancelled['status']}; reason={cancelled['reason']}",
                stream_events=([{"type": "tool_execution_failed", "status": cancelled["status"], "reason": cancelled["reason"]}]
                    if not cancelled.get("ok") else []),
                state_updates={"capability_execution": {"job_id": job_id, "task_ref": reference,
                    "status": cancelled["status"], "reason": cancelled["reason"],
                    "completion_suppressed": job.completion_mode == "silent" and job.memory_mode == "current_turn"}})
        seconds = normalize_status_wait_seconds(call.get("wait_seconds"))
        deadline = time.monotonic() + seconds
        with self._job_condition:
            while job.status in {"queued", "running", "paused"}:
                if context.cancel_requested and context.cancel_requested():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._job_condition.wait(min(.2, remaining))
                job = self.store.get(job_id, owner=owner)
        if job.status in {"queued", "running", "paused"}:
            running_payload = {
                "status": job.status,
                "task_ref": reference,
                "control_state": job.control_state,
            }
            return ToolExecutionResult(tool_type=tool_type,
                capability_result=_program_capability_result(
                    context,
                    is_error=False,
                    status=job.status,
                    content=running_payload,
                ),
                followup_context=f"task_ref={reference}; status={job.status}; control_state={job.control_state}",
                state_updates={"capability_execution": {"job_id": job_id, "task_ref": reference, "status": job.status}})
        result = completion_result(job, store=self.store)
        result.tool_type = tool_type
        body = job.result_summary or job.last_error or "(no output)"
        cursor = str(call.get("cursor") or "")
        offset = 0
        if cursor:
            try:
                prefix, position = cursor.rsplit(":", 1)
                offset = int(position)
                if prefix != job_id or not 0 <= offset <= len(body):
                    raise ValueError("invalid_cursor")
            except ValueError:
                return _job_failure_result(tool_type, "invalid_task_cursor", context=context)
        # Preserve a producer's logical page only while its final presentation
        # fits. The durable body lets us sub-page an oversized promise losslessly.
        from companion_v01.paged_reading import slice_page
        producer_page = result.followup_envelope is not None and result.followup_envelope.producer_bounded
        producer_envelope = result.followup_envelope
        fits = len(result.followup_context.encode("utf-8")) <= EXEC_STATUS_RESULT_MAX_BYTES
        end = len(body) if producer_page and fits else slice_page(
            body, start=offset, budget_chars=len(body) if producer_page else 12000,
            budget_lines=max(1000, body.count("\n") + 1) if producer_page else 1000,
            budget_bytes=EXEC_STATUS_RESULT_MAX_BYTES - 2048)[1]
        next_cursor = f"{job_id}:{end}" if end < len(body) else None
        public_cursor = page_reference(self.store, context, tool="read_task_output", target=job_id, cursor=next_cursor)
        suppress_completion_work = context.parent_task_scope is not None or context.result_consumer == "program"
        work = self.completion_work.current(owner=owner, character_pack_id=job.character_pack_id,
            channel=job.channel, turn_id=str(context.request_context.get("_host_origin_turn_id") or "")) if not suppress_completion_work else None
        previously_offered = work is not None and (job_id in work.offered or job_id in work.queried)
        if offset or job.model_consumed_by or previously_offered or job.scope_revoked_reason:
            result.stream_events, result.state_updates, result.model_image_inputs, result.raw_turns = [], {}, [], []
        if next_cursor or offset:
            header = f"task_ref={reference}; status={job.status}; next_cursor={public_cursor}"
            if public_cursor:
                import json
                header += "; next_call: read_task_output(" + json.dumps({"task_ref": reference, "cursor": public_cursor}, separators=(",", ":")) + ")"
            if len((header + "\n").encode("utf-8")) > 2048:
                return _job_failure_result(tool_type, "task_page_framing_exceeds_byte_budget", context=context)
            result.followup_context = header + "\n" + body[offset:end]
            result.followup_envelope = ToolFollowupEnvelope(content=result.followup_context,
                producer_bounded=True, complete=next_cursor is None and (producer_envelope is None or producer_envelope.complete),
                continuation=({"tool": "read_task_output", "task_ref": reference, "cursor": public_cursor} if next_cursor
                    else producer_envelope.continuation if producer_envelope is not None else None))
        result.state_updates["capability_execution"] = {"job_id": job_id, "task_ref": reference, "status": job.status, "next_cursor": public_cursor}
        if call.get("output_view", "since") != "since":
            from companion_v01.execution.runs.views import normalize_output_query, output_view_feedback, select_output_view
            options = normalize_output_query(call)
            encoded = body.encode("utf-8")
            page = select_output_view(encoded, view=options["output_view"],
                total_lines=body.count("\n") + int(bool(body) and not body.endswith("\n")),
                **{key: options[key] for key in ("line_count", "start_line", "query", "context_lines")})
            next_position = len(encoded[:page["next_byte_offset"]].decode("utf-8"))
            view_cursor = f"{job_id}:{next_position}" if next_position < len(body) else None
            view_cursor = page_reference(self.store, context, tool="read_task_output", target=job_id, cursor=view_cursor)
            page.update(task_status=job.status, exit_code=None, output_source="tool_result", next_cursor=view_cursor)
            result.followup_context = output_view_feedback(page, reference, call)
            result.followup_envelope = ToolFollowupEnvelope(content=result.followup_context, producer_bounded=True,
                complete=view_cursor is None, continuation={"type": "read_task_output", "task_ref": reference, "cursor": view_cursor} if view_cursor else None)
            result.state_updates["capability_execution"].update(output=page["output"], output_view=page, next_cursor=view_cursor)
        if not suppress_completion_work:
            self.completion_work.query(job, consumed_by=str(context.request_context.get("_host_origin_turn_id") or context.current_user_source_id or context.invocation_id))
        for scope in (context.execution_scope, context.parent_task_scope):
            if scope is not None and scope.pending_work is not None:
                scope.pending_work.acknowledge(job_id)
        if getattr(context, "result_consumer", "model") == "program":
            # Query results obey read_task_output's contract, never the saved
            # business capability's output schema. Preserve original text as
            # the paged output rather than merging business fields at top level.
            exec_state = result.state_updates["capability_execution"]
            reason = str(job.last_error or ("host_job_cancelled" if job.status == "cancelled" else ""))
            terminal_payload = {
                "status": job.status,
                "task_ref": reference,
                "output": exec_state.get("output", body[offset:end]),
                "next_cursor": exec_state.get("next_cursor"),
            }
            if reason:
                terminal_payload["reason"] = reason
            if "output_view" in exec_state:
                terminal_payload["output_view"] = {
                    key: value for key, value in exec_state["output_view"].items()
                    if key not in {"output", "next_byte_offset"}
                }
            result.capability_result = _program_capability_result(
                context, is_error=False,
                status="ok", reason=reason, content=terminal_payload,
            )
        return result
