"""Tool-batch classification and failure inspection for execution rhythm."""

from __future__ import annotations

import json
from typing import Any, Mapping

from .contracts import ToolBatchTelemetry

ANCHORING_TOOLS = frozenset({
    "write_file",
    "edit",
    "apply_patch",
    "manage_generated_file",
    "send_file",
    "render_card",
    "spawn_subagent",
    "manage_skill",
    "manage_extension",
    "mcp_manage",
})

READ_ONLY_TOOLS = frozenset({
    "project_inspect",
    "open_memory",
    "browse_memory",
    "read_memory_timeline",
    "list_memory_conversations",
    "inspect_attachment",
    "read_attachment_section",
    "list_material_directory",
    "read_material_files",
    "inspect_generated_file",
    "load_skill",
    "capability_list",
    "capability_load",
    "load_mcp",
    "load_character_context",
    "web_search",
    "read_task_output",
    "desktop_context_snapshot",
    "desktop_screenshot",
    "system_media_snapshot",
    "system_process_snapshot",
    "fetch_media_from_url",
})

_READ_ACTIONS_BY_TOOL: dict[str, frozenset[str]] = {
    "manage_goal": frozenset({"get", "list"}),
    "manage_subagents": frozenset({"list", "view", "history"}),
    "manage_question": frozenset({"get", "list"}),
    "browser_page": frozenset({"current", "read_text", "snapshot", "screenshot", "elements", "scroll", "capabilities", "download_status", "list_tabs", "status"}),
    "computer_use": frozenset({"list_windows", "observe", "read_element", "status"}),
    "system_volume": frozenset({"get", "read"}),
    "agent_message": frozenset({"read"}),
    "manage_skill": frozenset({"validate"}),
    "manage_extension": frozenset({"list", "market"}),
    "mcp_manage": frozenset({"list"}),
}

_ANCHOR_ACTIONS_BY_TOOL: dict[str, frozenset[str]] = {
    "manage_goal": frozenset({"create", "update", "pause", "resume", "complete", "cancel"}),
    "agent_message": frozenset({"send"}),
    "manage_question": frozenset({"publish", "update", "withdraw", "close"}),
    "manage_skill": frozenset({"publish"}),
    "manage_extension": frozenset({
        "stage_market",
        "stage_source",
        "stage_wheel",
        "install",
        "discard_stage",
        "enable",
        "disable",
        "rollback",
        "uninstall",
    }),
    "mcp_manage": frozenset({"configure", "discover", "enable", "disable", "restart", "remove"}),
}

_EXECUTION_ACTIONS_BY_TOOL: dict[str, frozenset[str]] = {
    "manage_extension": frozenset({"test_source"}),
}

_FAILURE_STATUSES = frozenset({
    "error",
    "failed",
    "failure",
    "unavailable",
    "unavailable_before_dispatch",
    "execution_unknown",
    "timed_out",
    "rejected",
    "denied",
    "blocked",
    "canceled",
    "cancelled",
    "approval_required",
    "permission_denied",
    "invalid",
    "revision_conflict",
})

_PENDING_STATUSES = frozenset({
    "accepted",
    "queued",
    "running",
    "paused",
    "pending",
    "cancelling",
})

_FAILURE_EVENT_TYPES = frozenset({
    "tool_execution_failed",
    "tool_execution_cancelled",
    "background_job_rejected",
    "capability_approval_required",
    "generated_files_manage_failed",
})

_TERMINAL_OK_EVENT_TYPES = frozenset({
    "capability_execution_result",
    "project_workspace_result",
    "background_job_accepted",
    "generated_file_ready",
    "generated_files_managed",
    "file_ready",
    "agent_message_accepted",
})

# Legacy producers that return a machine-written JSON receipt as the whole
# followup (``{"ok": ..., "status": ...}``). This path exists only for receipts;
# source/document/command output never qualifies, so text that merely looks like
# a status cannot decide an outcome.
_JSON_RECEIPT_TOOLS = frozenset({
    "write_file",
    "edit",
    "apply_patch",
    "manage_project_workspace",
    "manage_generated_file",
    "send_file",
    "render_card",
    "spawn_subagent",
    "agent_message",
    "manage_goal",
    "manage_question",
    "manage_subagents",
    "manage_skill",
    "manage_extension",
    "mcp_manage",
})


def classify_tool_call(
    call: Mapping[str, Any] | None,
    *,
    handler: Any = None,
) -> str:
    """Return one of 'anchoring', 'execution', 'read_only'."""
    call_map = call if isinstance(call, Mapping) else {}
    tool_type = str(call_map.get("type") or "").strip()
    action = str(call_map.get("action") or "").strip().lower()

    if tool_type in _ANCHOR_ACTIONS_BY_TOOL and action in _ANCHOR_ACTIONS_BY_TOOL[tool_type]:
        return "anchoring"
    if tool_type in _READ_ACTIONS_BY_TOOL and action in _READ_ACTIONS_BY_TOOL[tool_type]:
        return "read_only"
    if tool_type in _EXECUTION_ACTIONS_BY_TOOL and action in _EXECUTION_ACTIONS_BY_TOOL[tool_type]:
        return "execution"
    if tool_type == "project_inspect":
        return "read_only"
    if tool_type in ANCHORING_TOOLS:
        return "anchoring"
    if tool_type in READ_ONLY_TOOLS:
        return "read_only"
    if tool_type == "run_command" or tool_type == "write_command_input" or tool_type == "cancel_task":
        return "execution"
    if tool_type == "capability_invoke":
        cap_id = str(call_map.get("capability_id") or "").strip().lower()
        if any(token in cap_id for token in ("read", "list", "search", "discover", "get_", "analyze", "suggest")):
            return "read_only"
        return "execution"

    if handler is not None:
        meta_fn = getattr(handler, "tool_metadata", None)
        if callable(meta_fn):
            try:
                meta = meta_fn()
                operation = str(getattr(meta, "operation", "") or "").strip().lower()
                if operation == "read":
                    return "read_only"
                if operation in {"write", "control", "mixed", "external"}:
                    return "execution"
            except Exception:
                pass
    return "execution"


def inspect_tool_result_failure(result: Any) -> tuple[bool, str]:
    """Detect whether a ToolExecutionResult represents an execution/validation failure."""
    if result is None:
        return False, ""
    tool_type = str(getattr(result, "tool_type", "") or "").strip() or "tool"
    capability = getattr(result, "capability_result", None)
    if capability is not None and bool(getattr(capability, "is_error", False)):
        reason = str(
            getattr(capability, "reason", "") or getattr(capability, "status", "") or "failed"
        ).strip()
        return True, f"{tool_type}: {reason[:80]}"

    has_non_error_structured_event = False
    stream_events = getattr(result, "stream_events", None) or ()
    for event in stream_events:
        if not isinstance(event, Mapping):
            continue
        etype = str(event.get("type") or "").strip()
        status = str(event.get("status") or event.get("state") or "").strip().lower()
        if event.get("is_error") is True or etype in _FAILURE_EVENT_TYPES or status in _FAILURE_STATUSES:
            reason = str(event.get("reason") or event.get("error") or status or "failed").strip()
            return True, f"{tool_type}: {reason[:80]}"
        if etype in _TERMINAL_OK_EVENT_TYPES:
            has_non_error_structured_event = True

    state_updates = getattr(result, "state_updates", None)
    if isinstance(state_updates, Mapping):
        if "operation_failure" in state_updates:
            failure = state_updates.get("operation_failure")
            reason = ""
            if isinstance(failure, Mapping):
                reason = str(failure.get("reason") or failure.get("error") or failure.get("status") or "").strip()
            return True, f"{tool_type}: {(reason or 'operation_failure')[:80]}"
        cap_exec = state_updates.get("capability_execution")
        if isinstance(cap_exec, Mapping):
            status = str(cap_exec.get("status") or "").strip().lower()
            if status in _FAILURE_STATUSES:
                reason = str(cap_exec.get("reason") or status).strip()
                return True, f"{tool_type}: {reason[:80]}"
        proj_ws = state_updates.get("project_workspace")
        if isinstance(proj_ws, Mapping):
            status = str(proj_ws.get("status") or "").strip().lower()
            if status in _FAILURE_STATUSES:
                reason = str(proj_ws.get("reason") or proj_ws.get("error") or status).strip()
                return True, f"{tool_type}: {reason[:80]}"

    if capability is None and not has_non_error_structured_event and tool_type in _JSON_RECEIPT_TOOLS:
        followup = str(getattr(result, "followup_context", "") or "").strip()
        if followup.startswith("{"):
            try:
                parsed = json.loads(followup)
            except Exception:
                parsed = None
            if isinstance(parsed, Mapping):
                parsed_status = str(parsed.get("status") or "").strip().lower()
                if parsed.get("ok") is False or parsed_status in _FAILURE_STATUSES:
                    reason = str(parsed.get("reason") or parsed.get("error") or parsed.get("status") or "failed").strip()
                    return True, f"{tool_type}: {reason[:80]}"
    return False, ""


def _result_is_pending_acceptance(result: Any) -> bool:
    """Detect queued/accepted/in-progress handoffs from producer structured facts."""
    if result is None:
        return False
    capability = getattr(result, "capability_result", None)
    if capability is not None and not bool(getattr(capability, "is_error", False)):
        cap_status = str(getattr(capability, "status", "") or "").strip().lower()
        if cap_status in _PENDING_STATUSES:
            return True

    stream_events = getattr(result, "stream_events", None) or ()
    for event in stream_events:
        if not isinstance(event, Mapping):
            continue
        etype = str(event.get("type") or "").strip()
        status = str(event.get("status") or event.get("state") or "").strip().lower()
        if etype == "background_job_accepted":
            return True
        if etype == "capability_execution_result" and status in _PENDING_STATUSES:
            return True

    state_updates = getattr(result, "state_updates", None)
    if isinstance(state_updates, Mapping):
        cap_exec = state_updates.get("capability_execution")
        if isinstance(cap_exec, Mapping):
            status = str(cap_exec.get("status") or "").strip().lower()
            job_status = str(cap_exec.get("job_status") or "").strip().lower()
            if status in _PENDING_STATUSES or (not status and job_status in _PENDING_STATUSES):
                return True
    return False


def _is_successful_generated_event(event: Any) -> bool:
    if not isinstance(event, Mapping):
        return False
    etype = str(event.get("type") or "").strip()
    if etype not in {"generated_files_managed", "generated_file_ready"}:
        return False
    if event.get("is_error") is True:
        return False
    status = str(event.get("status") or event.get("state") or "").strip().lower()
    if status in _FAILURE_STATUSES or status in _PENDING_STATUSES:
        return False
    if etype == "generated_files_managed":
        managed = event.get("managed")
        if isinstance(managed, list) and not managed:
            return False
    return True


def _has_successful_generated_event(result: Any) -> bool:
    stream_events = getattr(result, "stream_events", None) or ()
    return any(_is_successful_generated_event(event) for event in stream_events)


def summarize_tool_batch(
    *,
    round_index: int,
    calls: list[dict[str, Any]],
    results: list[Any],
    handlers: list[Any] | None = None,
) -> ToolBatchTelemetry:
    """Summarize one completed tool batch for rhythm evaluation."""
    tool_types: list[str] = []
    has_anchoring = False
    has_execution = False
    has_confirmed_execution = False
    has_missing_result = False
    has_queued_only = False
    all_read_only = bool(calls)
    has_failure = False
    failure_summaries: list[str] = []
    result_chars = 0

    handler_list = list(handlers) if handlers is not None else [None] * len(calls)
    for idx, call in enumerate(calls):
        handler = handler_list[idx] if idx < len(handler_list) else None
        tool_type = str(call.get("type") or "").strip() or "tool"
        tool_types.append(tool_type)
        kind = classify_tool_call(call, handler=handler)
        if kind != "read_only":
            all_read_only = False
        if kind == "execution":
            has_execution = True

        res = results[idx] if idx < len(results) else None
        if res is None:
            has_missing_result = True
            continue
        result_chars += len(str(getattr(res, "followup_context", "") or ""))
        failed, summary = inspect_tool_result_failure(res)
        queued_only = _result_is_pending_acceptance(res)
        if failed:
            has_failure = True
            if summary and summary not in failure_summaries:
                failure_summaries.append(summary)
            if kind == "anchoring" and tool_type == "manage_generated_file" and _has_successful_generated_event(res):
                has_anchoring = True
            continue
        if queued_only:
            has_queued_only = True
            continue
        if kind == "anchoring":
            if tool_type != "manage_generated_file" or _has_successful_generated_event(res):
                has_anchoring = True
        elif kind == "execution":
            has_confirmed_execution = True

    for res in results[len(calls):]:
        if res is None:
            continue
        result_chars += len(str(getattr(res, "followup_context", "") or ""))
        failed, summary = inspect_tool_result_failure(res)
        if failed:
            has_failure = True
            if summary and summary not in failure_summaries:
                failure_summaries.append(summary)

    return ToolBatchTelemetry(
        round_index=round_index,
        tool_types=tuple(tool_types),
        read_only_only=all_read_only,
        has_anchoring=has_anchoring,
        has_execution=has_execution,
        has_failure=has_failure,
        failure_summary="；".join(failure_summaries)[:120],
        result_chars=result_chars,
        has_confirmed_execution=has_confirmed_execution,
        has_missing_result=has_missing_result,
        has_queued_only=has_queued_only,
    )


__all__ = [
    "ANCHORING_TOOLS",
    "READ_ONLY_TOOLS",
    "classify_tool_call",
    "inspect_tool_result_failure",
    "summarize_tool_batch",
]
