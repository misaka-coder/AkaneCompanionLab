"""Host-owned scheduling parameters, separate from business tool contracts.

[关系说明] ../docs/execution_and_scheduling.md#调度字段与批次顺序
"""
from __future__ import annotations

import copy
from dataclasses import replace


# These calls already own a task lifecycle, or control one. Never wrap them.
DIRECT_TASK_TOOLS = frozenset({
    "run_command", "read_task_output", "cancel_task", "write_command_input", "exec_approve",
    "spawn_subagent", "manage_subagents", "subagent_status", "subagent_cancel",
    "agent_message", "agent_room",
})
BACKGROUND_PARAMETER = {
    "type": "boolean",
    "description": "Return a task ID immediately without foreground waiting. Defaults to false.",
}
TOOL_EXECUTION_HINT = (
    "[BACKGROUND TASKS]\n"
    "While a task is running, continue independent work. Completion results are added automatically to subsequent requests; "
    "do not poll just to check progress. When remaining work depends on the result, use `read_task_output` on the same "
    "`task_ref` with a bounded `wait_seconds` (10–60), or yield to a confirmed completion wakeup. "
    "Read available pages without waiting when needed; a continuation is an available operation, not an instruction to poll. "
    "Keep long commands observable: stream flushed phase output, using a tee when a log file is needed rather than "
    "capturing all output until exit. After successive waits with no new output, inspect the command's own log or process "
    "state before choosing another wait. Quiet output alone is no reason to cancel or restart a task."
)


def scheduling_parameter(spec, *, tool_name=""):
    name = str(getattr(spec, "capability_id", "") or tool_name)
    if name in DIRECT_TASK_TOOLS:
        return None
    schema = getattr(spec, "input_schema", {}) or {}
    properties = schema.get("properties", {})
    # Preserve a provider's existing business field; advertise an unambiguous
    # host name instead. Never steal it or send our parameter to the provider.
    if "background" in properties:
        parameter = "host_background"
        while parameter in properties:
            parameter = "host_" + parameter
        return parameter
    return "background"


def scheduled_tool_spec(spec):
    parameter = scheduling_parameter(spec)
    if parameter is None:
        return spec
    schema = copy.deepcopy(spec.input_schema)
    schema.setdefault("properties", {})[parameter] = dict(BACKGROUND_PARAMETER)
    return replace(spec, input_schema=schema, schema_hash="")


def extract_scheduling(value, *, spec=None, tool_name=""):
    """Peel the optional host flag before normalization/strict validation."""
    call = dict(value)
    parameter = scheduling_parameter(spec, tool_name=tool_name)
    background = call.get("_tool_background", False)
    error = str(call.get("_tool_scheduling_error") or "")
    if parameter:
        wire = call.get("_tool_model_arguments")
        if isinstance(wire, dict) and call.get("_tool_model_name") not in {"capability_invoke", "invoke_mcp"}:
            wire = dict(wire)
            if parameter in wire:
                flag = wire.pop(parameter)
                if isinstance(flag, bool):
                    background = flag
                else:
                    error = f"{parameter}_must_be_boolean"
            call["_tool_model_arguments"] = wire
        # Plugin compatibility calls use a business-arguments envelope; native
        # calls and ordinary built-ins put arguments at the outer level.
        args = dict(call["arguments"]) if isinstance(call.get("arguments"), dict) else None
        target = call if parameter in call else args
        if target is not None and parameter in target:
            flag = target.pop(parameter)
            if isinstance(flag, bool):
                background = flag
            else:
                error = f"{parameter}_must_be_boolean"
            if target is args:
                call["arguments"] = args
    if background:
        call["_tool_background"] = True
    if error:
        call["_tool_scheduling_error"] = error
    return call


def freeze_request_value(value):
    """Copy ordinary request containers, retain trusted services and scopes."""
    if isinstance(value, dict):
        return {key: freeze_request_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [freeze_request_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(freeze_request_value(item) for item in value)
    return value
