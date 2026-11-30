"""Tool environment, capability catalog and per-round prompt sections."""
from __future__ import annotations

import json
import logging
from typing import Any

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext

from ..execution.local.paths import ExecutionPathError
from ..project_workspaces.contracts import ProjectWorkspaceError
from ..tools.exposure.discovery import PromptSkillSample
from ..tools.exposure.models import CapabilitySelection, resolve_capability_disclosures
from ..tools.results import feedback as tool_feedback

logger = logging.getLogger("akane.engine")

MEDIA_PRESET_ROUTING = [
    "[MEDIA TASK ROUTING]",
    "- Raw file delivery without processing -> call `send_file` directly (do not transcribe, transcode, or sanitize).",
    "",
    "Distinguish registration from delivery: rely on the tool's returned delivery status—do not resend already-delivered items; registered-only outputs (`gen_*`) can be delivered on request via `send_file` (batching multiple handles when needed).",
    "When size, bitrate, resolution, duration, or format constraints apply, inspect the media specs first and choose among currently available tools.",
]


class ToolPromptContextMixin:
    def _build_tool_round_extra_context(
        self,
        *,
        turn_extra_user_context: str,
        tool_followups: list[str],
        allow_more: bool,
        stop_reason: str = "",
        round_control_feedback: str = "",
    ) -> str:
        context = str(turn_extra_user_context or "").strip()
        if any(str(item or "").strip() for item in tool_followups) or stop_reason:
            context = self._merge_extra_user_context(
                context,
                self._build_multi_tool_followup_context(
                    tool_followups,
                    allow_more=allow_more,
                    stop_reason=stop_reason,
                ),
            )
        return self._merge_extra_user_context(
            context,
            str(round_control_feedback or "").strip(),
        )

    def _build_multi_tool_followup_context(
        self,
        tool_followups: list[str],
        *,
        allow_more: bool,
        stop_reason: str = "",
    ) -> str:
        return tool_feedback.build_multi_tool_followup_context(
            tool_followups,
            allow_more=allow_more,
            stop_reason=stop_reason,
        )

    @staticmethod
    def _build_execution_host_context_sections(
        handler: Any,
        *,
        profile_user_id: str = "",
        session_id: str = "",
        client_mode: str = "",
        actor_stable_id: str = "",
        actor_profile_user_id: str = "",
        execution_scope: Any = None,
        agent_session: Any = None,
        execution_coordinates: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Separate low-frequency host facts from current execution coordinates."""

        empty = {"execution_stable_context": "", "execution_context": "", "working_directory_prefix": ""}

        if handler is None or handler.execution_provider is None:
            return empty
        environment = handler.execution_provider.prompt_environment()
        platform = environment["platform"]
        command_shell = environment["command_shell"]
        script_shell = environment["preferred_script_shell"]
        host_access = environment["host_access"]
        filesystem = host_access["filesystem"]
        absolute_cwd = host_access["absolute_cwd"]
        runtime = environment["dependency_storage"]["runtime"]
        raw_credential_refs = host_access.get("credential_env_refs", {})
        credential_refs = ", ".join(
            f"{name}={state}" for name, state in sorted(raw_credential_refs.items())
        )
        cwd_state = None
        current_context = ""
        working_directory_prefix = ""
        if execution_coordinates is not None:
            cwd_state = execution_coordinates
        elif execution_scope is not None:
            cwd_state = {"working_directory": execution_scope.working_directory, "project": "task"}
        elif profile_user_id and session_id:
            try:
                cwd_state = handler.working_directory_context(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    client_mode=client_mode,
                    actor_stable_id=actor_stable_id,
                    actor_profile_user_id=actor_profile_user_id,
                    **({"agent_session": agent_session} if agent_session else {}),
                )
            except (ProjectWorkspaceError, ExecutionPathError, OSError) as exc:
                reason = exc.reason if isinstance(exc, ProjectWorkspaceError) else type(exc).__name__
                logger.warning("execution coordinates unavailable reason=%s", reason)
                current_context = "execution_coordinates: unavailable"
        stable_context = (
            "Execution environment:\n"
            f"platform: {platform}\n"
            f"shell: {command_shell}\n"
            f"access: filesystem={filesystem}; absolute_cwd={absolute_cwd}; runtime={runtime}; script_shell={script_shell}\n"
            "Shell commands run on the execution host. Desktop tools operate on the bound device.\n"
            "Use configured credentials without exposing their values."
        )
        if cwd_state is not None:
            directory = json.dumps(cwd_state["working_directory"], ensure_ascii=False)
            working_directory_prefix = f"默认工作目录（未指定 cwd 时使用）：{directory}"
        if credential_refs:
            current_context = "\n".join(part for part in (
                current_context, f"credential_env_refs: {credential_refs}",
            ) if part)
        return {"execution_stable_context": stable_context, "execution_context": current_context,
                "working_directory_prefix": working_directory_prefix, "execution_coordinates": cwd_state}

    @staticmethod
    def _build_execution_host_context(handler: Any, **kwargs: Any) -> str:
        """Composed host context for diagnostics; production uses both sections."""

        sections = ToolPromptContextMixin._build_execution_host_context_sections(handler, **kwargs)
        return "\n\n".join(sections[key] for key in (
            "execution_stable_context", "working_directory_prefix", "execution_context",
        ) if sections[key])

    def _build_tool_prompt_context_sections(
        self,
        *,
        allow_tool_call: bool,
        client_context: ClientProtocolContext | None = None,
        profile_user_id: str = "",
        session_id: str = "",
        domain_profile_id: str = "",
        capability_selection: CapabilitySelection | None = None,
        include_capability_status: bool = True,
        actor_stable_id: str = "",
        actor_profile_user_id: str = "",
        agent_session: Any = None,
        execution_coordinates: dict[str, str] | None = None,
        prompt_skill_sample: PromptSkillSample | None = None,
    ) -> dict[str, Any]:
        if not allow_tool_call:
            return {
                "execution_stable_context": "",
                "execution_context": "",
                "catalog_context": "",
                "catalog_status": "skipped",
                "round_context": "本轮不要调用任何工具；按当前模式的最终回复协议作答。",
            }

        selection = capability_selection or self._resolve_capability_selection(
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
            domain_profile_id=domain_profile_id,
        )
        handlers = self._resolve_tool_handlers(
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
            domain_profile_id=domain_profile_id,
            capability_selection=selection,
        )
        ready_tool_names = tuple(handlers)
        execution_handler = handlers.get("run_command")
        disclosures = (
            resolve_capability_disclosures(selection, available_tool_names=ready_tool_names)
            if include_capability_status and selection.disclosures
            else ()
        )
        capability_hints = tuple(selection.light_hints) if include_capability_status else ()
        execution_host_sections = ToolPromptContextMixin._build_execution_host_context_sections(
            execution_handler,
            profile_user_id=profile_user_id,
            session_id=session_id,
            client_mode=(client_context.effective_mode.value if client_context else ""),
            actor_stable_id=actor_stable_id,
            actor_profile_user_id=actor_profile_user_id,
            agent_session=agent_session,
            execution_coordinates=execution_coordinates,
        )
        skill_modes = dict(getattr(selection, "skill_exposure_modes", None) or {})
        if not skill_modes:
            skill_modes = {
                str(key): str(mode)
                for key, mode in (getattr(selection, "exposure_modes", None) or {}).items()
                if str(key).startswith("skill:")
            }
        catalog_warnings: list[str] = []
        catalog_kwargs: dict[str, Any] = {}
        if skill_modes:
            catalog_kwargs = {
                "skill_exposure_modes": skill_modes,
                "capability_catalog": getattr(selection, "capability_catalog", None),
                "execution_allowlist": getattr(selection, "execution_allowlist", None),
                "warnings_out": catalog_warnings,
            }
        catalog_context, catalog_errors, skill_catalog_entries = self._build_loadable_capability_catalog_projection(
            ready_tool_names=ready_tool_names,
            profile_user_id=profile_user_id,
            prompt_skill_sample=prompt_skill_sample,
            **catalog_kwargs,
        )
        if selection.capability_catalog is not None:
            from ..tools.exposure.projection import directory_text
            catalog_context = "\n\n".join(part for part in (directory_text(selection), catalog_context) if part)
        catalog_status = "failed" if catalog_errors else "ready"
        media_routing: list[str] = []
        if "media_workbench" in selection.module_names:
            media_routing = [*MEDIA_PRESET_ROUTING, ""]

        def append_capability_context(parts: list[str]) -> None:
            ready = [item for item in disclosures if item.state == "ready"]
            latent = [item for item in disclosures if item.state == "latent"]
            unavailable = [item for item in disclosures if item.state == "unavailable"]
            disclosed_summaries = {item.summary for item in disclosures}
            extra_ready_hints = [hint for hint in capability_hints if hint and hint not in disclosed_summaries]
            if ready or extra_ready_hints:
                parts.append("【当前可用能力概览】")
                parts.extend(f"- {item.summary}" for item in ready)
                parts.extend(f"- {hint}" for hint in extra_ready_hints)
                parts.append("")
            elif not disclosures and capability_hints:
                parts.append("【能力概览】")
                parts.extend(f"- {hint}" for hint in capability_hints if hint)
                parts.append("")
            if latent:
                parts.append("【可按需激活的能力】")
                for item in latent:
                    detail = item.summary
                    if item.reason:
                        detail += f" 当前没有展开具体工具，因为：{item.reason}"
                    if item.activation:
                        detail += f" 激活方式：{item.activation}"
                    parts.append(f"- {detail}")
                parts.append("")
            if unavailable:
                parts.append("【暂不可用的能力】")
                for item in unavailable:
                    detail = item.summary
                    if item.reason:
                        detail += f" 当前没有暴露具体工具，因为：{item.reason}"
                    if item.activation:
                        detail += f" 恢复条件：{item.activation}"
                    parts.append(f"- {detail}")
                parts.append("")

        lines: list[str] = []
        append_capability_context(lines)
        status_notices = [*catalog_errors, *catalog_warnings]
        if status_notices:
            lines.extend(["【能力目录状态】", *(f"- {item}" for item in status_notices), ""])
        if (
            client_context
            and client_context.effective_mode == ClientMode.DESKTOP_PET
            and "send_file" in selection.tool_names
        ):
            lines.extend(
                [
                    "【桌宠文件交付】",
                    "- send_file 在桌宠里表示把已有文件交给手边工作台；如果用户明确说“打开”“显示位置”“放桌面”“复制路径”，"
                    "先完成必要的生成/转换，再对目标 handle 调用 send_file，并加 delivery_action："
                    "open、reveal、save_desktop 或 copy_path。只是让用户拿到文件时，可以不填 delivery_action。",
                    "",
                ]
            )
        lines.extend(media_routing)
        if not ready_tool_names and not disclosures and not capability_hints:
            lines.append("当前没有可用工具；按当前模式的最终回复协议作答。")
        return {
            **execution_host_sections,
            "catalog_context": catalog_context,
            "catalog_status": catalog_status,
            "skill_catalog_entries": skill_catalog_entries,
            "round_context": "\n".join(lines),
        }

    def _build_tool_prompt_context(
        self,
        **kwargs: Any,
    ) -> str:
        """Composed view of the tool context for diagnostics.

        Production prompt assembly consumes the structured sections so runtime
        coordinates, the durable capability catalog and per-round guidance do
        not accidentally acquire one shared lifecycle again.
        """

        sections = self._build_tool_prompt_context_sections(**kwargs)
        return "\n\n".join(
            part
            for part in (
                str(sections.get("execution_stable_context") or "").strip(),
                str(sections.get("working_directory_prefix") or "").strip(),
                str(sections.get("execution_context") or "").strip(),
                str(sections.get("catalog_context") or "").strip(),
                str(sections.get("round_context") or "").strip(),
            )
            if part
        )

    def _build_native_tool_round_instruction(self, native_tools: list[dict[str, Any]] | None) -> str:
        from ..tools.exposure.prompt import build_native_tool_round_instruction as _fn

        return _fn(native_tools)
