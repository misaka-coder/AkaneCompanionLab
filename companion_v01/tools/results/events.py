"""Working-state events for admitted tool calls; not final assistant replies."""

from __future__ import annotations
from typing import Any




def build_tool_working_stream_event(tool_call: dict[str, Any]) -> dict[str, Any]:
    tool_type = str((tool_call or {}).get("type") or "unknown").strip() or "unknown"
    message = {
        "load_images": "我重新看一下原图。",
    }.get(tool_type, "我查一下。")
    return {
        "type": "assistant_working",
        "status": "running",
        "phase": "tool_call",
        "tool_type": tool_type,
        "message": message,
    }
