"""Reference presentation and resolution; execution authority stays with owners."""
from __future__ import annotations

import json
import re
from typing import Any

from ..contracts import ToolExecutionContext, ToolExecutionResult


TASK_REFERENCE = re.compile(r"(?:cmd|task)[1-9][0-9]*\Z")
PAGE_REFERENCE = re.compile(r"page[1-9][0-9]*\Z")
MEMORY_REFERENCE = re.compile(r"mem[1-9][0-9]*\Z")


def memory_reference_scope(*, profile_user_id: str, session_id: str, character_pack_id: str) -> str:
    # Evidence is shared according to the memory namespace, not the actor's
    # authority to control a running process.
    return json.dumps([1, "memory", profile_user_id, session_id, character_pack_id], ensure_ascii=False, separators=(",", ":"))


def object_reference_scope(*, profile_user_id: str, session_id: str, character_pack_id: str) -> str:
    """Durable domain objects follow their real Agent coordinates, not a Job."""
    return json.dumps([1, "objects", profile_user_id, session_id, character_pack_id], ensure_ascii=False, separators=(",", ":"))


def object_reference(store, *, kind: str, identifier: str, coordinates: dict) -> str:
    """Present a known domain identity; storage and authorization stay unchanged."""
    if not identifier or store is None:
        return identifier
    return store.tool_reference(scope=object_reference_scope(**coordinates), kind=kind, target=identifier)


def resolve_object_reference(store, *, kind: str, reference: str, coordinates: dict) -> str:
    if not re.fullmatch(re.escape(kind) + r"[1-9][0-9]*", reference):
        return reference  # Existing histories may still supply the original ID.
    target = store.resolve_tool_reference(scope=object_reference_scope(**coordinates), reference=reference,
                                          kind=kind) if store is not None else None
    if target is None:
        raise ValueError(kind + "_reference_unknown")
    return target


def task_argument(call) -> str:
    value = call.get("task_ref", call.get("run_id", ""))
    if not isinstance(value, str) or ("task_ref" in call and "run_id" in call and value != call["run_id"]):
        return ""
    return value.strip()


def reference_scope(context) -> str:
    actor = str((context.request_context or {}).get("actor_stable_id") or "")
    if not context.session_id.startswith("qq_group_shared_"):
        actor = ""
    return json.dumps([1, context.profile_user_id, context.session_id, context.character_pack_id,
        context.client_mode, actor, context.agent_session.agent_id if context.agent_session else "",
        context.execution_scope.task_id if context.execution_scope else ""], ensure_ascii=False, separators=(",", ":"))


def task_reference(store, context, identifier: str) -> str:
    if store is None:
        return identifier
    kind = "cmd" if identifier.startswith("execrun_") else "task"
    return store.tool_reference(scope=reference_scope(context), kind=kind, target=identifier)


def resolve_task_reference(store, context, reference: str) -> str:
    if not TASK_REFERENCE.fullmatch(reference):
        return reference
    kind = "cmd" if reference.startswith("cmd") else "task"
    target = store.resolve_tool_reference(scope=reference_scope(context), reference=reference, kind=kind) if store is not None else None
    if target is None:
        raise ValueError("task_reference_unknown")
    return target


def page_reference(store, context, *, tool: str, target: str, cursor: str | None) -> str | None:
    if not cursor or store is None:
        return cursor
    payload = json.dumps([tool, target, cursor], ensure_ascii=False, separators=(",", ":"))
    return store.tool_reference(scope=reference_scope(context), kind="page", target=payload)


def resolve_page_reference(store, context, *, tool: str, target: str, cursor: str) -> str:
    if not PAGE_REFERENCE.fullmatch(cursor):
        return cursor
    value = store.resolve_tool_reference(scope=reference_scope(context), reference=cursor, kind="page") if store is not None else None
    if value is None:
        raise ValueError("page_reference_unknown")
    saved_tool, saved_target, original = json.loads(value)
    if (saved_tool, saved_target) != (tool, target):
        raise ValueError("page_reference_mismatch")
    return original


def resolve_task_call(store, context, call):
    """Resolve before routing a job or command; never bypass owner validation."""
    resolved = dict(call)
    reference = task_argument(call)
    if not reference:
        raise ValueError("task_reference_required")
    resolved["run_id"] = resolve_task_reference(store, context, reference)
    resolved.pop("task_ref", None)
    if call.get("cursor"):
        resolved["cursor"] = resolve_page_reference(store, context, tool="read_task_output",
            target=resolved["run_id"], cursor=str(call["cursor"]))
    return resolved


def reference_error_result(tool: str, error: ValueError, *, context: Any = None) -> ToolExecutionResult:
    reason = str(error)
    capability_result = None
    if getattr(context, "result_consumer", "model") == "program":
        from capcore import CapabilityResult
        payload = {"status": "unknown", "reason": reason, "executed": False}
        capability_result = CapabilityResult(
            is_error=True,
            status="unknown",
            reason=reason,
            content=payload,
        )
    return ToolExecutionResult(
        tool_type=tool,
        capability_result=capability_result,
        followup_context=json.dumps({"status": "unknown", "reason": reason}, separators=(",", ":")),
        state_updates={"capability_execution": {"status": "unknown", "reason": reason}},
        stream_events=[{"type": "capability_execution_result", "tool_type": tool,
                        "status": "unknown", "reason": reason}],
    )


def job_reference_context(job) -> ToolExecutionContext:
    """Restore only the coordinates used when this job's reference was issued."""
    from ...agent.contracts import AgentSessionScope
    from ...tools.contracts import TaskExecutionScope

    agent = job.payload.get("agent_session")
    task = job.payload.get("task_scope")
    return ToolExecutionContext(profile_user_id=job.owner.profile_user_id, session_id=job.owner.session_id,
        character_pack_id=job.character_pack_id, client_mode=job.channel, now_ts=0, visual_payload={},
        request_context=job.payload.get("request_context") or job.payload.get("execution_context") or {},
        agent_session=AgentSessionScope(**agent) if agent else None,
        execution_scope=TaskExecutionScope(task_id=task["task_id"], working_directory=task.get("working_directory", "")) if task else None)


def present_job_identity(result: ToolExecutionResult, *, job, store) -> ToolExecutionResult:
    """Re-render the producer's identity header, keeping its body byte-for-byte."""
    header, separator, body = result.followup_context.partition("\n")
    expected = f"job_id={job.job_id}; tool={job.capability_id}; status={job.status}"
    if header != expected and not header.startswith(expected + ";"):
        return result
    identifier = job.payload["run_id"] if job.capability_source == "execution" else job.job_id
    reference = task_reference(store, job_reference_context(job), identifier)
    result.followup_context = "task_ref=" + reference + header[len("job_id=" + job.job_id):] + separator + body
    if result.followup_envelope is not None:
        result.followup_envelope = result.followup_envelope.with_content(result.followup_context)
    return result
