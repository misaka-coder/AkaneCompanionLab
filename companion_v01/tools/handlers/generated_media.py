"""Generated media and file handoff tool handlers."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from capcore import CapabilityResult

from ...materials.reading.generated import GeneratedFileReadError
from ...materials.references.targets import normalize_file_targets
from ..protocol.action_arguments import argument_issue

from ..contracts import (
    BaseToolHandler,
    ToolExecutionContext,
    ToolExecutionAdmission,
    ToolExecutionResult,
    ToolFollowupEnvelope,
    operation_tool_result,
)

def _result_token(value: Any, *, fallback: str) -> str:
    """One lowercase snake_case token for CapabilityResult.reason."""

    token = re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(value or "").strip()).strip("_:.").lower()
    return token[:120] or fallback


def _event_failure_reason(result: ToolExecutionResult, *, fallback: str) -> str:
    for event in result.stream_events or ():
        if isinstance(event, dict) and event.get("reason"):
            return _result_token(event.get("reason"), fallback=fallback)
    return fallback


def _sticker_business_record(sticker: dict[str, Any]) -> dict[str, Any]:
    """Public sticker facts; the host absolute path never leaves the process."""

    return {
        "id": str(sticker.get("id") or ""),
        "display_name": str(sticker.get("display_name") or ""),
        "public_path": str(sticker.get("public_path") or ""),
    }

def _file_target(value: dict[str, Any]) -> Any:
    for key in ("target", "generated_id", "file_id"):
        target = value.get(key)
        if target is not None:
            return target
    return None

def _generated_media_capability_status(
    service: Any,
    *,
    getter_name: str,
    missing_reason: str,
) -> dict[str, Any]:
    getter = getattr(service, getter_name, None)
    if not callable(getter):
        return {
            "enabled": False,
            "status": "missing_executor",
            "reason": missing_reason,
        }
    try:
        status = getter()
    except Exception:
        return {
            "enabled": False,
            "status": "unavailable",
            "reason": f"{getter_name}_probe_failed",
        }
    if not isinstance(status, dict):
        return {
            "enabled": False,
            "status": "unavailable",
            "reason": f"{getter_name}_invalid",
        }
    return dict(status)


class InspectMediaInfoToolHandler(BaseToolHandler):
    tool_type = "inspect_media_info"

    def __init__(self, *, generated_file_service) -> None:
        self.generated_file_service = generated_file_service

    def capability_status(self) -> dict[str, Any]:
        return _generated_media_capability_status(
            self.generated_file_service,
            getter_name="media_inspection_status",
            missing_reason="media_inspection_status_missing",
        )

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        source_id = str(
            value.get("source_id") or value.get("source") or value.get("target") or value.get("attachment_id") or ""
        ).strip()
        if not source_id:
            return None
        return {
            "type": self.tool_type,
            "source_id": source_id[:120],
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        result = self.generated_file_service.inspect_media_info(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            source_target=str(call.get("source_id") or ""),
            timestamp=context.now_ts,
        )
        media_info = result.get("media_info") if isinstance(result, dict) else None
        events = []
        if isinstance(media_info, dict):
            events.append(
                {
                    "type": "media_info_inspected",
                    "source_id": str(call.get("source_id") or ""),
                    "media_info": media_info,
                }
            )
        return operation_tool_result(
            tool_type=self.tool_type,
            operation_result=result,
            success_events=events,
        )


class SendFileToolHandler(BaseToolHandler):
    tool_type = "send_file"

    def __init__(self, *, generated_file_service, project_workspace_service=None) -> None:
        self.generated_file_service = generated_file_service
        self.project_workspace_service = project_workspace_service

    def admit_execution(self, *, call, context):
        from .file_registration import admit_file_registration
        return admit_file_registration(service=self.project_workspace_service, call=call,
            context=context, tool_type=self.tool_type)

    def argument_error(self, value):
        if "path" in value:
            targets = [k for k in ("target", "targets", "generated_id", "file_id") if value.get(k) is not None]
            if targets:
                return argument_issue(self.tool_type, "", "path", "conflicting_fields",
                                      f"path 与 {', '.join(targets)} 不能同时提供。按路径发送就删掉句柄字段；按句柄发送就删掉 path 和 cwd。")
            for field in ("path", "cwd"):
                text = value.get(field, "")
                if not isinstance(text, str) or "\x00" in text or (field == "path" and not text.strip()):
                    return argument_issue(self.tool_type, "", field, "invalid_path",
                                          "提供不含 NUL 的路径字符串；path 不能为空。")
        elif value.get("cwd"):
            return argument_issue(self.tool_type, "", "cwd", "requires_path", "cwd 只适用于 path；按句柄发送时删掉 cwd。")
        return ""

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        if self.argument_error(value):
            return None
        if "path" in value:
            path, cwd = value["path"], value.get("cwd", "")
            return {"type": self.tool_type, "path": path.strip(), "cwd": cwd.strip(),
                    "delivery_action": self._normalize_delivery_action(value.get("delivery_action"))}
        targets_value = value.get("targets")
        if targets_value is None:
            targets_value = _file_target(value)
        targets = normalize_file_targets(targets_value, limit=20)
        return {
            "type": self.tool_type,
            "target": targets[0] if targets else "latest",
            "targets": targets,
            "delivery_action": self._normalize_delivery_action(
                value.get("delivery_action")
                or value.get("desktop_action")
                or value.get("handoff_action")
                or value.get("action")
            ),
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        receipt = None
        if "path" in call:
            from .file_registration import register_file, registration_failure
            try:
                if any(call.get(key) is not None for key in ("target", "targets", "generated_id", "file_id")):
                    from ...project_workspaces.contracts import ProjectWorkspaceError
                    raise ProjectWorkspaceError("artifact_target_conflict")
                receipt = register_file(service=self.project_workspace_service,
                    generated_files=self.generated_file_service, path=call["path"], cwd=call.get("cwd", ""),
                    context=context, tool_type=self.tool_type)
                call = {**call, "target": receipt["handle"], "targets": [receipt["handle"]]}
            except Exception as exc:
                return registration_failure(tool_type=self.tool_type, error=exc)
        result = self.generated_file_service.send_file(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            target=str(call.get("target") or "latest"),
            targets=list(call.get("targets") or []),
            timestamp=context.now_ts,
        )
        events = []
        files = result.get("files") if isinstance(result, dict) else None
        delivery_action = self._normalize_delivery_action(call.get("delivery_action"))
        allow_desktop_delivery = str(context.client_mode or "").strip() == "desktop_pet"
        if bool(result.get("ok")) and isinstance(files, list):
            for file_ref in files:
                if not isinstance(file_ref, dict):
                    continue
                event = {
                    "type": "file_ready",
                    "file": file_ref,
                    "send_to_user": True,
                    "client_mode": context.client_mode,
                }
                if delivery_action and allow_desktop_delivery:
                    event["delivery_action"] = delivery_action
                    event["desktop_delivery"] = {
                        "action": delivery_action,
                        # M66-D: path removed; use handle + /content route for byte transfer.
                        "name": str(file_ref.get("name") or file_ref.get("title") or ""),
                        "handle": str(file_ref.get("handle") or ""),
                    }
                events.append(event)
        execution = operation_tool_result(
            tool_type=self.tool_type,
            operation_result=result,
            success_events=events,
        )
        if receipt:
            execution.stream_events.insert(0, {"type": "generated_file_ready", "generated_file": receipt})
            execution.state_updates["generated_file_handles"] = [receipt["handle"]]
        return execution

    def _normalize_delivery_action(self, value: Any) -> str:
        text = str(value or "").strip().lower().replace("-", "_")
        if text in {"", "default", "send", "workspace", "hand_off", "handoff"}:
            return ""
        if text in {"open", "open_file", "打开"}:
            return "open"
        if text in {"reveal", "show", "show_in_folder", "show_folder", "folder", "location", "定位", "位置"}:
            return "reveal"
        if text in {"save_desktop", "export_desktop", "desktop", "save_to_desktop", "存桌面", "放桌面"}:
            return "save_desktop"
        if text in {"copy_path", "path", "clipboard", "复制路径"}:
            return "copy_path"
        return ""


class SendStickerToolHandler(BaseToolHandler):
    tool_type = "send_sticker"

    def __init__(self, *, sticker_service) -> None:
        self.sticker_service = sticker_service

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        sticker = str(value.get("sticker") or "").strip()
        if not sticker:
            return None
        return {
            "type": self.tool_type,
            "sticker": sticker[:80],
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        target = str(call.get("sticker") or "").strip()
        resolution = self.sticker_service.resolve(target)
        if not resolution.ok or not isinstance(resolution.sticker, dict):
            candidates = list(resolution.candidates or [])
            if candidates:
                candidate_text = "、".join(f"{item.get('id')}({item.get('display_name')})" for item in candidates[:8])
                failure_payload = {
                    "ok": False,
                    "status": "ambiguous",
                    "reason": "sticker_ambiguous",
                    "target": target,
                    "candidates": [_sticker_business_record(item) for item in candidates[:8]],
                }
                return ToolExecutionResult(
                    tool_type=self.tool_type,
                    followup_context=(
                        f"你刚刚想发送表情包“{target}”，但匹配到多个候选：{candidate_text}。"
                        "请让用户确认具体要哪一个，或改用准确 sticker id。"
                    ),
                    capability_result=CapabilityResult(
                        is_error=True,
                        status="ambiguous",
                        reason="sticker_ambiguous",
                        content=failure_payload,
                    ),
                )
            failure_payload = {
                "ok": False,
                "status": "not_found",
                "reason": "sticker_not_found",
                "target": target,
            }
            return ToolExecutionResult(
                tool_type=self.tool_type,
                followup_context=(
                    f"你刚刚想发送表情包“{target}”，但没有找到对应资源。"
                    f"当前可用：{self.sticker_service.build_prompt_list() or '无'}。"
                    "请从当前清单选择精确 ID。"
                ),
                capability_result=CapabilityResult(
                    is_error=True,
                    status="not_found",
                    reason="sticker_not_found",
                    content=failure_payload,
                ),
            )

        sticker = dict(resolution.sticker)
        if not bool(sticker.get("exists")):
            failure_payload = {
                "ok": False,
                "status": "asset_missing",
                "reason": "sticker_asset_missing",
                "target": target,
                "sticker": _sticker_business_record(sticker),
            }
            return ToolExecutionResult(
                tool_type=self.tool_type,
                followup_context=(
                    f"你找到了表情包“{sticker.get('display_name') or target}”，"
                    "但本地 PNG 文件缺失，本次未发送。"
                ),
                capability_result=CapabilityResult(
                    is_error=True,
                    status="asset_missing",
                    reason="sticker_asset_missing",
                    content=failure_payload,
                ),
            )

        business = {
            "ok": True,
            "status": "ready",
            "sticker": _sticker_business_record(sticker),
            "send_to_user": True,
        }
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[
                {
                    "type": "sticker_ready",
                    "sticker": {
                        "id": sticker.get("id"),
                        "display_name": sticker.get("display_name"),
                        "absolute_path": sticker.get("absolute_path"),
                        "public_path": sticker.get("public_path"),
                    },
                    "send_to_user": True,
                }
            ],
            followup_context=(
                f"你刚刚已经选择发送表情包“{sticker.get('display_name') or target}”。"
                "请用很短的一句话自然衔接，不要描述文件路径。"
            ),
            capability_result=CapabilityResult(
                is_error=False,
                status="ready",
                content=business,
                value=business,
            ),
        )


class InspectGeneratedFileToolHandler(BaseToolHandler):
    tool_type = "inspect_generated_file"

    def __init__(self, *, generated_file_service) -> None:
        self.generated_file_service = generated_file_service

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        cursor = str(value.get("cursor") or "").strip()
        if cursor:
            return {"type": self.tool_type, "cursor": cursor}
        target = _file_target(value)
        section = str(value.get("section") or value.get("part") or value.get("member") or "content").strip()
        max_chars = self._normalize_max_chars(value.get("max_chars") or value.get("limit"))
        return {
            "type": self.tool_type,
            "target": str(target or "latest").strip()[:120] or "latest",
            "section": section[:260] or "content",
            "max_chars": max_chars,
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        cursor = str(call.get("cursor") or "").strip()
        if cursor:
            return self._execute_continuation(cursor=cursor, context=context)
        result = self.generated_file_service.inspect_generated_file(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            target=str(call.get("target") or "latest"),
            section=str(call.get("section") or "content"),
            max_chars=int(call.get("max_chars") or 12000),
        )
        events = []
        if bool(result.get("ok")):
            events.append(
                {
                    "type": "generated_file_inspected",
                    "generated_file": result.get("generated"),
                    "inspection": result.get("inspection"),
                }
            )
        execution = operation_tool_result(
            tool_type=self.tool_type, operation_result=result, success_events=events,
        )
        if bool(result.get("ok")):
            inspection = result.get("inspection") if isinstance(result.get("inspection"), dict) else {}
            truncated = bool(inspection.get("truncated"))
            generated = result.get("generated") if isinstance(result.get("generated"), dict) else {}
            content = str(inspection.get("content") or "")
            diagnostics = {
                "section": str(inspection.get("section") or ""),
                "source_kind": str(inspection.get("source_kind") or ""),
                "truncated": truncated,
                "shown_chars": len(content),
            }
            continuation = None
            extra_note = ""
            if truncated and str(inspection.get("section") or "") == "content" and generated.get("absolute_path"):
                cursor_value = self._issue_content_cursor(
                    generated=generated,
                    offset=len(content),
                    context=context,
                )
                if cursor_value:
                    continuation = {"type": self.tool_type, "cursor": cursor_value}
                    extra_note = (
                        "\n正文还有未展示部分；"
                        f"按需续读： inspect_generated_file(cursor=\"{cursor_value}\")。"
                    )
                else:
                    extra_note = (
                        "\n正文还有未展示部分，但当前文件不满足连续读取条件；"
                        "可用 section=head/tail/summary 或其它读取路径查看。"
                    )
            envelope = ToolFollowupEnvelope(
                content=str(execution.followup_context or "").strip() + extra_note,
                producer_bounded=True,
                complete=not truncated,
                continuation=continuation,
                diagnostics=diagnostics,
            )
            execution.followup_context = envelope.content
            execution.followup_envelope = envelope
        return execution

    def _execute_continuation(self, *, cursor: str, context: ToolExecutionContext) -> ToolExecutionResult:
        from ...paged_reading import NEXT_PAGE_BUDGET_CHARS, NEXT_PAGE_BUDGET_LINES, page_failure_feedback, parse_json_payload, parse_paged_cursor, slice_page

        owner_binding = self._inspection_owner_binding(context)
        payload = parse_json_payload(parse_paged_cursor(cursor, tool="gf", binding=owner_binding))
        if not isinstance(payload, dict):
            return self._continuation_failure("cursor_invalid", "cursor could not be decoded for this owner/session")
        target = str(payload.get("t") or "").strip()
        section = str(payload.get("s") or "content").strip()
        try:
            offset = max(0, int(payload.get("o") or 0))
        except (TypeError, ValueError):
            return self._continuation_failure("cursor_invalid", "cursor offset is invalid")
        expected_fingerprint = str(payload.get("f") or "")
        if not target:
            return self._continuation_failure("cursor_invalid", "cursor payload has no target")
        result = self.generated_file_service.inspect_generated_file(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            target=target,
            section=section,
            max_chars=40000,
        )
        if not bool(result.get("ok")):
            return self._continuation_failure(
                str((result or {}).get("error") or "generated_file_not_found"),
                "generated file could not be re-read for continuation",
            )
        generated = result.get("generated") if isinstance(result.get("generated"), dict) else {}
        absolute_path = generated.get("absolute_path")
        if not absolute_path:
            return self._continuation_failure("source_missing", "generated file body is missing on disk")
        try:
            resolved_path = Path(str(absolute_path))
            if not resolved_path.exists() or not resolved_path.is_file():
                return self._continuation_failure("source_missing", "generated file body is missing on disk")
            fingerprint = f"{int(resolved_path.stat().st_size)}:{int(resolved_path.stat().st_mtime_ns)}"
        except OSError:
            return self._continuation_failure("source_missing", "generated file body is unreadable")
        if expected_fingerprint and fingerprint != expected_fingerprint:
            return self._continuation_failure("stale_cursor", "generated file changed since the previous page")
        output_format = str(generated.get("output_format") or "").strip()
        service = self.generated_file_service
        # Read past this page's end rather than imposing a fixed extraction
        # window and accidentally reporting its boundary as end-of-file.
        try:
            text = str(
                service._read_generated_text_material(
                    path=resolved_path, output_format=output_format, max_chars=offset + NEXT_PAGE_BUDGET_CHARS,
                )
                or ""
            )
        except GeneratedFileReadError:
            return self._continuation_failure("generated_file_read_failed", "generated file body could not be read")
        if not text:
            return self._continuation_failure("unavailable", "generated file has no paged text material")
        if len(text) <= offset:
            return self._continuation_failure("stale_cursor", "generated file shrank since the previous page")
        page_text, next_offset, total_chars = slice_page(
            text,
            start=offset,
            budget_chars=NEXT_PAGE_BUDGET_CHARS,
            budget_lines=NEXT_PAGE_BUDGET_LINES,
        )
        complete = next_offset >= total_chars
        lines = [
            "【生成文件续读结果】",
            f"目标：{target}（section={section}）",
            page_text,
        ]
        continuation = None
        if not complete:
            next_cursor = self._issue_content_cursor(
                generated=generated,
                offset=next_offset,
                context=context,
            )
            if next_cursor:
                continuation = {"type": self.tool_type, "cursor": next_cursor}
                lines.append(
                    "正文还有未展示部分；"
                    f"按需续读： inspect_generated_file(cursor=\"{next_cursor}\")。"
                )
            else:
                lines.append("正文还有未展示部分，但当前文件不满足连续读取条件。")
        else:
            lines.append(f"已读取该 section 的全部可读取正文（共 {total_chars} 字）。")
        content = "\n".join(lines)
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[
                {
                    "type": "generated_file_inspected",
                    "generated_file": generated,
                    "inspection": {
                        "section": section,
                        "source_kind": output_format,
                        "truncated": not complete,
                        "content": page_text,
                    },
                }
            ],
            followup_context=content,
            followup_envelope=ToolFollowupEnvelope(
                content=content,
                producer_bounded=True,
                complete=complete,
                continuation=continuation,
                diagnostics={
                    "section": section,
                    "shown_chars": len(page_text),
                    ("total_chars" if complete else "readable_chars_at_least"): total_chars,
                    "complete": complete,
                },
            ),
        )

    def _issue_content_cursor(self, *, generated: dict[str, Any], offset: int, context: ToolExecutionContext) -> str:
        from ...paged_reading import cursor_binding, json_payload, make_paged_cursor

        absolute_path = generated.get("absolute_path")
        if not absolute_path:
            return ""
        try:
            resolved_path = Path(str(absolute_path))
            fingerprint = f"{int(resolved_path.stat().st_size)}:{int(resolved_path.stat().st_mtime_ns)}"
        except OSError:
            return ""
        target = str(generated.get("generated_id") or generated.get("generated_handle") or "")
        if not target:
            return ""
        return make_paged_cursor(
            tool="gf",
            binding=self._inspection_owner_binding(context),
            payload=json_payload({"t": target, "s": "content", "o": int(offset), "f": fingerprint}),
        )

    def _inspection_owner_binding(self, context: ToolExecutionContext) -> str:
        from ...paged_reading import cursor_binding

        return cursor_binding("inspect_generated_file", context.profile_user_id, context.session_id)

    def _continuation_failure(self, status: str, reason: str) -> ToolExecutionResult:
        from ...paged_reading import page_failure_feedback

        content = page_failure_feedback(status=status, tool=self.tool_type, detail=reason)
        execution = operation_tool_result(
            tool_type=self.tool_type,
            operation_result={"ok": False, "error": status, "followup_context": content},
        )
        execution.followup_envelope = ToolFollowupEnvelope(
            content=execution.followup_context, producer_bounded=True, complete=True,
            diagnostics={"status": status},
        )
        return execution

    def _normalize_max_chars(self, value: Any) -> int:
        try:
            parsed = int(float(str(value).strip()))
        except Exception:
            parsed = 12000
        return max(500, min(40000, parsed))


class ManageGeneratedFileToolHandler(BaseToolHandler):
    tool_type = "manage_generated_file"

    def __init__(self, *, generated_file_service, project_workspace_service=None) -> None:
        self.generated_file_service = generated_file_service
        self.project_workspace_service = project_workspace_service

    def admit_execution(self, *, call, context):
        from .file_registration import admit_file_registration
        admission = admit_file_registration(service=self.project_workspace_service, call=call,
            context=context, tool_type=self.tool_type)
        stopped = admission.result
        if stopped is not None and stopped.capability_result is None:
            reason = _event_failure_reason(stopped, fallback="artifact_registration_failed")
            return ToolExecutionAdmission.stop(
                replace(
                    stopped,
                    capability_result=CapabilityResult(
                        is_error=True,
                        status="failed",
                        reason=reason,
                        content={"ok": False, "action": "register", "status": "failed", "reason": reason},
                    ),
                )
            )
        return admission

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        action = self._normalize_action(value.get("action") or value.get("operation"))
        if not action:
            return None
        if action == "register":
            path, cwd = value.get("path"), value.get("cwd", "")
            if not isinstance(path, str) or not path.strip() or not isinstance(cwd, str) or "\x00" in path + cwd:
                return None
            return {"type": self.tool_type, "action": action, "path": path.strip(), "cwd": cwd.strip()}
        targets_value = value.get("targets")
        if targets_value is None:
            targets_value = _file_target(value)
        targets = normalize_file_targets(targets_value, limit=20)
        return {
            "type": self.tool_type,
            "action": action,
            "targets": targets or ["latest"],
            "reason": str(value.get("reason") or value.get("why") or "").strip()[:200],
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        if call.get("action") == "register":
            return self._register(call, context)
        result = self.generated_file_service.manage_generated_files(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            action=str(call.get("action") or ""),
            targets=list(call.get("targets") or []),
            reason=str(call.get("reason") or ""),
            timestamp=context.now_ts,
        )
        events = []
        managed = [dict(item) for item in list(result.get("managed") or []) if isinstance(item, dict)]
        failures = [dict(item) for item in list(result.get("failures") or []) if isinstance(item, dict)]
        if managed:
            events.append(
                {
                    "type": "generated_files_managed",
                    "action": str(result.get("action") or ""),
                    "managed": managed,
                    "unresolved": list(result.get("unresolved") or []),
                }
            )
        if failures:
            events.append(
                {
                    "type": "generated_files_manage_failed",
                    "action": str(result.get("action") or ""),
                    "failures": failures,
                }
            )
        followup_context = str(result.get("followup_context") or "") if isinstance(result, dict) else ""
        service_action = str(result.get("action") or "")
        raw_status = str(result.get("status") or "")
        if not service_action and not raw_status:
            status = "invalid_action"
        else:
            status = raw_status or ("completed" if managed else "failed")
        managed_items = [
            {
                "generated_id": str(item.get("generated_id") or ""),
                "generated_handle": str(item.get("generated_handle") or ""),
                "output_title": str(item.get("output_title") or ""),
                "output_format": str(item.get("output_format") or ""),
                "file_size": int(item.get("file_size") or 0),
                "status": str(item.get("status") or ""),
                "delivery_status": str(item.get("delivery_status") or ""),
                "file_deleted": bool(item.get("file_deleted")),
                "file_already_absent": bool(item.get("file_already_absent")),
            }
            for item in managed
        ]
        business = {
            "ok": bool(result.get("ok")),
            "action": service_action or str(call.get("action") or ""),
            "status": status,
            "managed": managed_items,
            "failures": failures,
            "unresolved": [str(item) for item in list(result.get("unresolved") or [])],
        }
        if business["ok"]:
            capability_result = CapabilityResult(
                is_error=False,
                status=status,
                content=business,
                value=business,
            )
        else:
            reason = {
                "empty": "generated_file_not_found",
                "invalid_action": "manage_generated_file_action_invalid",
            }.get(status, "generated_file_manage_failed")
            capability_result = CapabilityResult(
                is_error=True,
                status=status,
                reason=reason,
                content=business,
            )
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=events,
            followup_context=followup_context,
            capability_result=capability_result,
        )

    def _register(self, call, context):
        import json
        from .file_registration import register_file, registration_failure
        try:
            data = register_file(service=self.project_workspace_service, generated_files=self.generated_file_service,
                path=call["path"], cwd=call.get("cwd", ""), context=context, tool_type=self.tool_type)
            business = {
                "ok": True,
                "action": "register",
                "status": str(data.get("status") or "succeeded"),
                "handle": str(data.get("handle") or ""),
                "name": str(data.get("name") or ""),
                "size_bytes": int(data.get("size_bytes") or 0),
                "sha256": str(data.get("sha256") or ""),
            }
            return ToolExecutionResult(tool_type=self.tool_type,
                followup_context=json.dumps(data, ensure_ascii=False),
                stream_events=[{"type": "generated_file_ready", "generated_file": data}],
                state_updates={"generated_file_handles": [data["handle"]]},
                capability_result=CapabilityResult(
                    is_error=False,
                    status=business["status"],
                    content=business,
                    value=business,
                ))
        except Exception as exc:
            result = registration_failure(tool_type=self.tool_type, error=exc)
            reason = _event_failure_reason(result, fallback="artifact_registration_failed")
            return replace(
                result,
                capability_result=CapabilityResult(
                    is_error=True,
                    status="failed",
                    reason=reason,
                    content={"ok": False, "action": "register", "status": "failed", "reason": reason},
                ),
            )

    def _normalize_action(self, value: Any) -> str:
        action = str(value or "").strip().lower()
        aliases = {
            "register": "register",
            "hide": "archive",
            "archive": "archive",
            "remove": "archive",
            "clear": "archive",
            "收起": "archive",
            "归档": "archive",
            "隐藏": "archive",
            "delete": "delete",
            "unlink": "delete",
            "删除": "delete",
            "删掉": "delete",
            "purge": "purge",
            "destroy": "purge",
            "彻底删除": "purge",
            "彻底清理": "purge",
        }
        return aliases.get(action, "")
