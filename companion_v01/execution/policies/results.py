"""Adapt actual policy failure details to the shared tool result."""

import json

from capcore import CapabilityResult


def policy_failure_tool_result(tool_id, status, reason, details):
    from companion_v01.tools.contracts import ToolExecutionResult
    result = CapabilityResult(is_error=True, status=status, reason=reason, content=details)
    return ToolExecutionResult(tool_type=tool_id, capability_result=result,
        followup_context=json.dumps(result.as_dict(), ensure_ascii=False),
        stream_events=[{"type": "capability_execution_result", "tool_type": tool_id,
                        "status": status, "reason": reason, "policy_failure": details}])
