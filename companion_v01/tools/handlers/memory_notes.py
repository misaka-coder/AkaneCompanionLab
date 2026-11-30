"""Bind a recollection to the calling Agent's actual memory turn and author."""

from __future__ import annotations

import json

from ..contracts import BaseToolHandler, operation_tool_result
from ..definitions.memory_notes import REMEMBER_EXPERIENCE_TOOL_SPEC
from ..results.continuation import bind_result_followup


class RememberExperienceToolHandler(BaseToolHandler):
    tool_type = "remember_experience"

    def __init__(self, *, manager):
        self.manager = manager

    def tool_spec(self):
        return REMEMBER_EXPERIENCE_TOOL_SPEC

    def normalize_call(self, value):
        if not isinstance(value, dict) or value.get("type") != self.tool_type:
            return None
        content = value.get("content")
        sources = value.get("sources", [])
        if (not isinstance(content, str) or not content.strip() or len(content) > 12000
                or not isinstance(sources, list) or len(sources) > 16
                or any(not isinstance(source, str) or not source.strip() or len(source) > 2048 for source in sources)):
            return None
        finish = value.get("finish_turn", False)
        if type(finish) is not bool:
            return None
        return {"type": self.tool_type, "content": content, "sources": sources, "finish_turn": finish}

    def execute(self, *, call, context):
        turn_id = str(context.request_context.get("_host_origin_turn_id") or "")
        if self.manager is None or not self.manager.enabled:
            result = {"ok": False, "status": "unavailable", "reason": "memcore_not_enabled"}
        elif not turn_id or not context.invocation_id:
            result = {"ok": False, "status": "failed", "reason": "memory_note_turn_context_required"}
        else:
            result = self.manager.accept_experience_note(**context.memory_coordinates,
                turn_id=turn_id, invocation_id=context.invocation_id, content=call["content"],
                sources=call.get("sources", []), timestamp=context.now_ts,
                author={"character_pack_id": context.character_pack_id,
                        "agent_id": context.agent_session.agent_id if context.agent_session else "",
                        "channel": context.client_mode})
        result["followup_context"] = json.dumps({key: value for key, value in result.items() if key != "ok"}, ensure_ascii=False)
        return bind_result_followup(operation_tool_result(tool_type=self.tool_type, operation_result=result),
            context=context, default="auto", allow_end=call.get("finish_turn", False), delivery_managed=result["ok"])
