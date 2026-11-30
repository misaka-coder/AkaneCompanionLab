"""Owner-controlled installed extension lifecycle tool."""

from __future__ import annotations

import json
from typing import Any

from capcore import CapabilityResult

from ..definitions.extensions import MANAGE_EXTENSION_TOOL_SPEC
from ..contracts import (
    BaseToolHandler,
    ToolExecutionContext,
    ToolExecutionResult,
    ToolFollowupEnvelope,
    tool_reason_token,
)
from .management_permissions import can_manage_extensions, gate_extension_mutation


# A change that reports one of these statuses did not take effect. ``list`` and
# ``market`` replies carry no ``ok`` at all, so a missing ``ok`` stays neutral.
_EXTENSION_FAILURE_STATUSES = frozenset(
    {
        "error",
        "failed",
        "invalid",
        "invalid_request",
        "not_found",
        "unavailable",
        "rejected",
        "blocked",
        "permission_denied",
        "busy",
        "staged_failed",
        "install_failed",
    }
)


def _result(payload: dict[str, Any]) -> ToolExecutionResult:
    content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    program_value = dict(payload)
    status = str(payload.get("status") or ("ok" if payload.get("ok") else "error"))
    is_error = payload.get("ok") is False or status.strip().lower() in _EXTENSION_FAILURE_STATUSES
    capability_kwargs: dict[str, Any] = {
        "is_error": is_error,
        "status": status,
        "content": program_value,
    }
    if is_error:
        capability_kwargs["reason"] = tool_reason_token(
            payload.get("reason") or status, default="extension_management_failed"
        )
    else:
        capability_kwargs["value"] = program_value
    return ToolExecutionResult(
        tool_type="manage_extension",
        stream_events=[
            {
                "type": "extension_management",
                "status": str(payload.get("status") or "error"),
                "plugin_id": str(payload.get("plugin_id") or ""),
                "reason": str(payload.get("reason") or ""),
            }
        ],
        followup_context=content,
        followup_envelope=ToolFollowupEnvelope(content=content, producer_bounded=True, complete=True),
        capability_result=CapabilityResult(**capability_kwargs),
    )


class ManageExtensionToolHandler(BaseToolHandler):
    tool_type = "manage_extension"

    def __init__(self, *, service: Any, approval_store: Any = None, config_base_dir: Any = None) -> None:
        self.service = service
        self.approval_store = approval_store
        self.config_base_dir = config_base_dir

    def tool_spec(self):
        return MANAGE_EXTENSION_TOOL_SPEC

    def capability_status(self, **_kwargs: Any) -> dict[str, Any]:
        return {"enabled": self.service is not None, "status": "ready" if self.service is not None else "unavailable"}

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        action = str(value.get("action") or "").strip().lower()
        if action not in {
            "list",
            "market",
            "stage_market",
            "test_source",
            "stage_source",
            "stage_wheel",
            "install",
            "discard_stage",
            "enable",
            "disable",
            "rollback",
            "uninstall",
        }:
            return None
        plugin_id = str(value.get("plugin_id") or "").strip()
        if action in {"stage_market", "enable", "disable", "rollback", "uninstall"} and not plugin_id:
            return None
        normalized = {"type": self.tool_type, "action": action}
        if plugin_id:
            normalized["plugin_id"] = plugin_id
        if action == "stage_market":
            digest = str(value.get("digest") or "")
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                return None
            normalized["digest"] = digest
        if action in {"test_source", "stage_source", "stage_wheel"}:
            path = str(value.get("path") or "").strip()
            if not path:
                return None
            normalized["path"] = path
        if action in {"install", "discard_stage"}:
            stage_id = str(value.get("stage_id") or "").strip()
            if not stage_id:
                return None
            normalized["stage_id"] = stage_id
        if action == "install":
            permissions = value.get("approved_permissions")
            if not isinstance(permissions, list) or any(not isinstance(item, str) for item in permissions):
                return None
            normalized["approved_permissions"] = [str(item).strip() for item in permissions]
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        if not can_manage_extensions(context):
            return _result(
                {
                    "ok": False,
                    "status": "permission_denied",
                    "reason": "extension_management_requires_owner",
                }
            )
        action = str(call.get("action") or "")
        if action not in {"list", "market"}:
            gated = gate_extension_mutation(
                tool_type=self.tool_type,
                action=action,
                display_name="插件管理",
                effects=("plugin_state_mutation",),
                call=call,
                context=context,
                approval_store=self.approval_store,
                config_base_dir=self.config_base_dir,
            )
            if gated is not None:
                return gated
        return _result(
            dict(
                self.service.execute_sync(
                    action=action,
                    plugin_id=str(call.get("plugin_id") or ""),
                    path=str(call.get("path") or ""),
                    stage_id=str(call.get("stage_id") or ""),
                    approved_permissions=tuple(call.get("approved_permissions") or ()),
                    **({"digest": call["digest"]} if action == "stage_market" else {}),
                )
            )
        )


__all__ = ["ManageExtensionToolHandler"]
