"""Progressive skill loading and owner-controlled hot publication tools."""

from __future__ import annotations

from typing import Any, Mapping

from capcore import CapabilityResult

from companion_v01.skills.contracts import SkillPublishResult, SkillReadResult
from companion_v01.skills.registry import SkillRegistry
from ..definitions.skills import LOAD_SKILL_TOOL_SPEC, MANAGE_SKILL_TOOL_SPEC
from ..contracts import (
    BaseToolHandler,
    ToolExecutionContext,
    ToolExecutionResult,
    ToolFollowupEnvelope,
    tool_reason_token,
)
from .management_permissions import can_manage_extensions, gate_extension_mutation


_SKILL_SUCCESS_STATUSES = frozenset({"loaded", "valid", "published"})


def _skill_event(tool_type: str, *, status: str, name: str = "", reason: str = "") -> dict[str, Any]:
    event: dict[str, Any] = {"type": "skill_operation", "tool_type": tool_type, "status": status}
    if name:
        event["skill_name"] = name
    if reason:
        event["reason"] = reason
    return event


def _result(
    tool_type: str,
    *,
    content: str,
    status: str,
    name: str = "",
    reason: str = "",
    payload: Mapping[str, Any] | None = None,
) -> ToolExecutionResult:
    """Keep the model-facing text and publish the same facts as a program value."""

    program_value = dict(payload) if isinstance(payload, Mapping) else {}
    program_value.setdefault("status", status)
    if name:
        program_value.setdefault("name", name)
    is_error = status not in _SKILL_SUCCESS_STATUSES
    capability_kwargs: dict[str, Any] = {
        "is_error": is_error,
        "status": str(program_value.get("status") or status),
        "content": program_value,
    }
    if is_error:
        capability_kwargs["reason"] = tool_reason_token(
            reason or program_value.get("reason") or status,
            default="skill_operation_failed",
        )
    else:
        capability_kwargs["value"] = program_value
    return ToolExecutionResult(
        tool_type=tool_type,
        stream_events=[_skill_event(tool_type, status=status, name=name, reason=reason)],
        followup_context=content,
        followup_envelope=ToolFollowupEnvelope(content=content, producer_bounded=True, complete=True),
        capability_result=CapabilityResult(**capability_kwargs),
    )


def _format_loaded(result: SkillReadResult) -> str:
    file_lines = "\n".join(f"- {item}" for item in result.files) or "- （没有额外文件）"
    resource_label = result.resource or "SKILL.md"
    return (
        f"<skill_content name=\"{result.name}\" revision=\"{result.revision}\" resource=\"{resource_label}\">\n"
        f"# Skill: {result.name}\n\n"
        f"{result.content.strip()}\n\n"
        "【资源定位】\n"
        f"- execution_cwd: {result.execution_cwd}\n"
        f"- execution_path: {result.execution_path}\n"
        f"- 来源：{result.source or 'unknown'}。alias:skills 表示可由主人管理的 managed Skill；alias:bundled_skills 表示随 release 提供的内置 Skill；plugin:* 来源由已启用插件只读提供。\n"
        "- execution_cwd 用作 run_command 的 cwd；execution_path 是当前文件相对该 cwd 的路径，不一定是脚本。运行脚本前用 load_skill(resource=...) 读取相应脚本并使用该次返回的 execution_path。\n"
        "- SKILL.md 中的相对路径以该 Skill 目录为基准；按任务需要，从说明或文件列表选取相关资源读取，脚本通过当前可用执行工具运行。\n"
        "- Skill 只是操作手册，不会绕过现有工具权限、审批或客户端边界。\n\n"
        "【Skill 文件（有界列表）】\n"
        f"{file_lines}\n"
        "</skill_content>"
    )


class LoadSkillToolHandler(BaseToolHandler):
    tool_type = "load_skill"

    def __init__(self, *, registry: SkillRegistry) -> None:
        self.registry = registry

    def tool_spec(self):
        return LOAD_SKILL_TOOL_SPEC

    def capability_status(self, **_kwargs: Any) -> dict[str, Any]:
        return {"enabled": True, "status": "ready"}

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        name = str(value.get("name") or "").strip()
        if not name:
            return None
        normalized = {"type": self.tool_type, "name": name}
        resource = str(value.get("resource") or "").strip()
        if resource:
            normalized["resource"] = resource
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        from pathlib import PurePosixPath

        resource = str(call.get("resource") or "")
        normalized_resource = PurePosixPath(resource.strip().replace("\\", "/")).as_posix()
        if not resource.strip() or normalized_resource.casefold() == "skill.md":
            return self._load_complete_skill(call=call, context=context)
        loaded = self.registry.load(str(call.get("name") or ""), resource=resource)
        if loaded.status == "loaded":
            return _result(
                self.tool_type,
                content=_format_loaded(loaded),
                status="loaded",
                name=loaded.name,
                payload={
                    "status": "loaded",
                    "name": loaded.name,
                    "revision": loaded.revision,
                    "resource": loaded.resource or "SKILL.md",
                    "source": loaded.source,
                    "execution_cwd": loaded.execution_cwd,
                    "execution_path": loaded.execution_path,
                    "files": list(loaded.files),
                    "content": loaded.content,
                },
            )
        if loaded.status == "not_found":
            available = "、".join(loaded.available) or "（无）"
            feedback = f"没有找到 Skill「{loaded.name}」。当前可用名称：{available}。"
        else:
            feedback = (
                f"Skill「{loaded.name}」读取失败（{loaded.reason or 'skill_read_failed'}）。"
                "本次没有加载任何说明；请改用目录中有效的 Skill 或修复文件后重试。"
            )
        return _result(
            self.tool_type,
            content=feedback,
            status="error",
            name=loaded.name,
            reason=loaded.reason,
            payload={
                "status": loaded.status,
                "name": loaded.name,
                "reason": loaded.reason or loaded.status,
                "available": list(loaded.available),
            },
        )


    def _load_complete_skill(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        import json
        from ..exposure.planner import plan_capability_load

        name = str(call.get("name") or "")
        selection = context.capability_selection
        catalog = selection.capability_catalog if selection is not None else None
        payload = plan_capability_load(
            [f"skill:{name}"], catalog=catalog, skill_registry=self.registry,
            execution_allowlist=selection.execution_allowlist if selection is not None else None,
        )
        documents = payload.pop("documents", [])
        ok = payload.get("status") == "ok"
        program_payload = dict(payload)
        program_payload["name"] = name
        program_payload["documents"] = list(documents) if ok else []
        result = _result(self.tool_type,
            content=json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            status="loaded" if ok else "error", name=name,
            reason="" if ok else str(payload.get("reason") or "skill_load_rejected"),
            payload=program_payload)
        result.tool_instruction_documents = documents if ok else []
        result.tool_instruction_client_mode = context.client_mode
        return result


def _format_publish(result: SkillPublishResult, *, action: str) -> str:
    if result.status == "valid":
        return (
            f"Skill 草稿校验通过：name={result.name}，revision={result.revision}。"
            "这只是校验，尚未安装；需要生效时再调用 manage_skill(action=publish)。"
        )
    if result.status == "published":
        change = "更新" if result.replaced else "安装"
        return (
            f"Skill 已原子{change}并进入热重载目录：name={result.name}，revision={result.revision}，"
            f"catalog_revision={result.catalog_revision}。下一次模型请求会看到新目录；无需重启 Akane。"
        )
    return (
        f"Skill {action} 没有完成：status={result.status}，reason={result.reason or 'skill_operation_failed'}。"
        "原有效 Skill 保持不变；请修复草稿后重试。"
    )


class ManageSkillToolHandler(BaseToolHandler):
    tool_type = "manage_skill"

    def __init__(self, *, registry: SkillRegistry, approval_store: Any = None, config_base_dir: Any = None) -> None:
        self.registry = registry
        self.approval_store = approval_store
        self.config_base_dir = config_base_dir

    def tool_spec(self):
        return MANAGE_SKILL_TOOL_SPEC

    def capability_status(self, **_kwargs: Any) -> dict[str, Any]:
        return {"enabled": True, "status": "ready"}

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        action = str(value.get("action") or "").strip().lower()
        draft_path = str(value.get("draft_path") or "").strip()
        if action not in {"validate", "publish"} or not draft_path:
            return None
        return {
            "type": self.tool_type,
            "action": action,
            "draft_path": draft_path,
            "replace": bool(value.get("replace", False)),
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        if not can_manage_extensions(context):
            reason = "skill_management_requires_owner"
            feedback = (
                "当前请求没有修改全局 Skill 的主人权限，本次未校验、安装或覆盖任何 Skill。"
                "普通成员仍可使用已经启用的 Skill。"
            )
            return _result(
                self.tool_type,
                content=feedback,
                status="permission_denied",
                reason=reason,
                payload={"status": "permission_denied", "reason": reason, "action": str(call.get("action") or "")},
            )
        action = str(call.get("action") or "")
        draft_path = str(call.get("draft_path") or "")
        if action == "validate":
            operation = self.registry.validate_draft(draft_path)
        else:
            gated = gate_extension_mutation(
                tool_type=self.tool_type,
                action=action,
                display_name="Skill 发布",
                effects=("skill_install",),
                call=call,
                context=context,
                approval_store=self.approval_store,
                config_base_dir=self.config_base_dir,
            )
            if gated is not None:
                return gated
            operation = self.registry.publish(draft_path, replace=bool(call.get("replace", False)))
        ok = operation.status in {"valid", "published"}
        return _result(
            self.tool_type,
            content=_format_publish(operation, action=action),
            status=operation.status if ok else "error",
            name=operation.name,
            reason="" if ok else operation.reason,
            payload={
                "status": operation.status,
                "name": operation.name,
                "revision": operation.revision,
                "replaced": bool(operation.replaced),
                "catalog_revision": operation.catalog_revision,
                "reason": operation.reason,
                "action": action,
                "draft_path": draft_path,
            },
        )
