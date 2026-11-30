"""Small shared checks for action-specific fields; the ToolSpec remains the schema authority."""
from __future__ import annotations

import json
from capcore import validate_tool_spec_args


def action_usage(actions):
    """Render the same required/optional field table used at admission."""
    return "；".join(
        f"{action}: 必填 {', '.join(required) or '无'}，可选 {', '.join(optional) or '无'}"
        for action, (required, optional) in actions.items()
    ) + "。未列出的字段不适用于该 action。"


def argument_issue(tool, action, field, reason, hint):
    return json.dumps({"tool": tool, "action": action, "executed": False,
                       "field": field, "reason": reason, "hint": hint},
                      ensure_ascii=False, separators=(",", ":"))


def action_argument_error(value, spec, actions):
    """Explain a bad field without echoing input bodies or dumping the full schema."""
    if not isinstance(value, dict):
        return argument_issue(spec.capability_id, "", "arguments", "invalid_type", "使用参数对象。")
    properties = spec.input_schema["properties"]
    action = value.get("action", properties["action"].get("default"))
    if not isinstance(action, str) or action not in actions:
        return argument_issue(spec.capability_id, "", "action", "invalid_action", "可用 action: " + ", ".join(actions))
    required, optional = actions[action]
    unexpected = sorted(set(value) - {"type", "action"} - set(required) - set(optional))
    if unexpected:
        return argument_issue(spec.capability_id, action, unexpected[0], "field_not_applicable",
                              f"从 {action} 参数中删掉 {unexpected[0]}。")
    for field in required:
        if field not in value or value[field] is None or value[field] == "" or value[field] == [] or value[field] == {}:
            return argument_issue(spec.capability_id, action, field, "required_field", f"{action} 必须提供非空 {field}。")
    validation = validate_tool_spec_args(spec, {k: v for k, v in value.items() if k != "type"})
    if not validation.ok:
        error = validation.errors[0]
        field = str(error.argument or "arguments")
        return argument_issue(spec.capability_id, action, field, str(error.code), str(error.detail))
    return ""
