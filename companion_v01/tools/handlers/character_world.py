"""Character-pack context tools.

Legacy NPC, gift, artifact and persona-card controls were retired from the
model tool surface. Character-pack libraries remain the current opt-in source
for extra character context.
"""

from __future__ import annotations

import re
from typing import Any

from capcore import CapabilityResult

from ..definitions.memory import LOAD_CHARACTER_CONTEXT_TOOL_SPEC
from ...text_utils import normalize_text
from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult, ToolFollowupEnvelope


class LoadCharacterContextToolHandler(BaseToolHandler):
    tool_type = "load_character_context"

    def __init__(self, *, context_library_service: Any) -> None:
        self.context_library_service = context_library_service

    def tool_spec(self):
        return LOAD_CHARACTER_CONTEXT_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        raw_targets = value.get("targets")
        if raw_targets is None:
            raw_targets = value.get("files")
        if isinstance(raw_targets, str):
            candidates = [part.strip() for part in re.split(r"[,，;；、\n]+", raw_targets) if part.strip()]
        elif isinstance(raw_targets, (list, tuple, set)):
            candidates = [str(item or "").strip() for item in raw_targets]
        else:
            candidates = []
        targets: list[str] = []
        seen: set[str] = set()
        for candidate in candidates:
            target = normalize_text(candidate).strip()
            if not target or target in seen:
                continue
            seen.add(target)
            targets.append(target)
        if not targets:
            return None
        return {"type": self.tool_type, "targets": targets}

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        service = self.context_library_service
        targets = list(call.get("targets") or [])
        if service is None:
            return ToolExecutionResult(
                tool_type=self.tool_type,
                followup_context=(
                    "【角色资料读取结果】\n"
                    "status=unavailable\nreason=context_library_service_unavailable\n"
                    "请不要猜测缺失的角色设定，基于当前已经可见的信息自然回应。"
                ),
                state_updates={
                    "character_context": {
                        "status": "unavailable",
                        "loaded": [],
                        "failed": targets,
                    }
                },
                capability_result=CapabilityResult(
                    is_error=True,
                    status="unavailable",
                    reason="context_library_service_unavailable",
                    content={"ok": False, "status": "unavailable", "targets": targets},
                ),
            )
        result = service.load_context(
            str(context.character_pack_id or ""),
            targets,
        )
        loaded_entries = [
            {
                "target": str(item.get("target") or ""),
                "library": str(item.get("library") or ""),
                "name": str(item.get("name") or ""),
                "content": str(item.get("content") or ""),
            }
            for item in result.get("loaded") or []
            if isinstance(item, dict) and str(item.get("target") or "")
        ]
        loaded_targets = [str(item["target"]) for item in loaded_entries]
        failed_targets = [
            {
                "target": str(item.get("target") or ""),
                "status": str(item.get("status") or "unavailable"),
                "reason": str(item.get("reason") or ""),
            }
            for item in result.get("failed") or []
            if isinstance(item, dict)
        ]
        status = str(result.get("status") or "unavailable")
        followup_text = str(result.get("followup_context") or "")
        envelope = ToolFollowupEnvelope(
            content=followup_text,
            producer_bounded=True,
            complete=True,
            continuation=None,
            diagnostics={"loaded": len(loaded_targets), "failed": len(failed_targets)},
        )
        state_updates = {
            "character_context": {
                "status": status,
                "loaded": loaded_targets,
                "failed": failed_targets,
            }
        }
        if not loaded_entries:
            failure_reasons = sorted({item["reason"] for item in failed_targets if item["reason"]})
            raw_reason = failure_reasons[0] if len(failure_reasons) == 1 else "character_context_unavailable"
            reason = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw_reason)[:120] or "character_context_unavailable"
            return ToolExecutionResult(
                tool_type=self.tool_type,
                followup_context=followup_text,
                followup_envelope=envelope,
                state_updates=state_updates,
                capability_result=CapabilityResult(
                    is_error=True,
                    status=status,
                    reason=reason,
                    content={
                        "ok": False,
                        "status": status,
                        "targets": targets,
                        "failed": failed_targets,
                    },
                ),
            )
        business = {
            "ok": True,
            "status": status,
            "loaded": loaded_entries,
            "loaded_targets": loaded_targets,
            "failed": failed_targets,
        }
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=followup_text,
            followup_envelope=envelope,
            state_updates=state_updates,
            capability_result=CapabilityResult(
                is_error=False,
                status=status,
                content=business,
                value=business,
            ),
        )
