from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping
from capcore import CapabilityResult

from ...project_workspaces.contracts import ProjectWorkspaceError
from ...project_workspaces.service import ProjectWorkspaceService
from ..definitions.project_workspace import MANAGE_PROJECT_WORKSPACE_TOOL_SPEC, PROJECT_INSPECT_TOOL_SPEC, WORKSPACE_EDIT_TOOL_SPEC, WORKSPACE_PATCH_TOOL_SPEC, WORKSPACE_WRITE_TOOL_SPEC
from ..contracts import BaseToolHandler, ToolExecutionAdmission, ToolExecutionContext, ToolExecutionResult, ToolFollowupEnvelope
from .project_location import default_project_location, project_scope

_FILE_REVISION_PATTERN = re.compile(r"^(?:rev[1-9][0-9]*|[a-fA-F0-9]{64})$")


def _has_paired_outer_quotes(path_key: str) -> bool:
    return len(path_key) >= 2 and (
        (path_key[0] == '"' and path_key[-1] == '"')
        or (path_key[0] == "'" and path_key[-1] == "'")
    )


def _unquote_declared_path(path_key: str, patch_text: str) -> str:
    """Accept one redundant pair of literal outer quotes when the patch names that path.

    Models occasionally JSON-quote a path key a second time.  This is only
    normalized when the unquoted path is actually declared by the patch and
    the quoted spelling is not, so an intentionally quoted filename is never
    rewritten by guesswork.
    """
    if not _has_paired_outer_quotes(path_key):
        return path_key
    inner = path_key[1:-1]
    if inner and inner in patch_text and path_key not in patch_text:
        return inner
    return path_key


class _ProjectWorkspaceHandler(BaseToolHandler):
    policy_accepted_native_tool = True

    def __init__(self, *, service: ProjectWorkspaceService, execution_provider: Any | None = None) -> None:
        self.service = service
        self.execution_provider = execution_provider
        self.reference_store = None

    def _revision(self, *, context, cwd, path, sha256):
        if self.reference_store is None or not sha256:
            return sha256
        from ..protocol.references import reference_scope
        target = json.dumps([os.path.normcase(str((Path(cwd) / path).resolve())), sha256], separators=(",", ":"))
        return self.reference_store.tool_reference(scope=reference_scope(context), kind="rev", target=target)

    def _expected_revision(self, value, *, context, cwd, path):
        if not str(value).startswith("rev"):
            return value
        from ..protocol.references import reference_scope
        target = self.reference_store.resolve_tool_reference(scope=reference_scope(context), kind="rev", reference=value) if self.reference_store is not None else None
        if target is None:
            raise ProjectWorkspaceError("file_revision_unknown")
        saved_path, sha256 = json.loads(target)
        if saved_path != os.path.normcase(str((Path(cwd) / path).resolve())):
            raise ProjectWorkspaceError("file_revision_path_mismatch")
        return sha256

    def _scope(self, context: ToolExecutionContext):
        return project_scope(self.service, context)

    def _result(self, payload: Mapping[str, Any], *, context=None) -> ToolExecutionResult:
        data = dict(payload)
        status = str(data.get("status") or "failed")
        reason = str(data.get("reason") or "")
        ok = status in {"ok", "succeeded"}
        model_data = dict(data)
        if ok and context is not None:
            def present_file(item):
                item = dict(item)
                if item.get("sha256"):
                    item["revision"] = self._revision(context=context, cwd=data["effective_cwd"], path=item["path"], sha256=item["sha256"])
                    item.pop("sha256")
                return item
            if data.get("path") and data.get("sha256"):
                model_data = present_file(model_data)
            if isinstance(data.get("files"), list):
                model_data["files"] = [present_file(item) for item in data["files"]]
        content = json.dumps(model_data, ensure_ascii=False, separators=(",", ":"))
        if ok:
            feedback = f"项目工作区操作已完成。实际返回数据：{content}"
        else:
            feedback = (
                f"项目工作区操作没有完成（reason={reason or status}）。实际返回数据：{content}。"
                "请依据 reason 和实际文件状态处理。"
            )
            if reason == "rollback_failed":
                feedback += "部分文件未恢复，请先用 project_inspect 检查 failed_paths，再决定修复；本次没有全部回滚成功。"
            if reason in {"group_actor_required", "group_actor_profile_required"}:
                feedback += (
                    "当前事件没有可用于跨会话项目目录归属的群成员身份。"
                    "这不限制当前任务的源码操作：project_inspect、write_file、apply_patch 和 run_command "
                    "省略 workspace_id/cwd 时会共同使用受信任执行根，无需重复调用本工具或要求用户授权。"
                )
        event = {
            "type": "project_workspace_result",
            "tool_type": self.tool_type,
            "status": "succeeded" if ok else status,
        }
        if reason:
            event["reason"] = reason
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[event],
            followup_context=feedback,
            followup_envelope=ToolFollowupEnvelope(content=feedback, producer_bounded=True, complete=True),
            state_updates={"project_workspace": data},
            capability_result=CapabilityResult(is_error=not ok, status="ok" if ok else status,
                reason=reason, content=model_data, **({"value": model_data} if ok else {})),
        )

    def _execute(self, operation, *, context=None) -> ToolExecutionResult:
        try:
            return self._result(operation(), context=context)
        except ProjectWorkspaceError as exc:
            return self._result({"status": "rejected", "reason": exc.reason, **exc.details})
        except Exception:
            return self._result({"status": "failed", "reason": "project_workspace_internal_error"})

    def _operation_location(
        self,
        *,
        context: ToolExecutionContext,
        workspace_id: str = "",
        cwd: str = "",
        path: str = "",
        directory_path: bool = False,
    ) -> dict[str, Any]:
        """Resolve project identity or the executor's cwd using one path contract."""

        clean_workspace_id = str(workspace_id or "").strip()
        clean_cwd = str(cwd or "").strip()
        clean_path = str(path or "").strip()
        if clean_workspace_id and clean_cwd:
            raise ProjectWorkspaceError("workspace_and_cwd_conflict")

        path_value = Path(clean_path).expanduser() if clean_path else None
        if path_value is not None and path_value.is_absolute():
            if clean_workspace_id:
                raise ProjectWorkspaceError("workspace_and_absolute_path_conflict")
            if clean_cwd:
                raise ProjectWorkspaceError("cwd_and_absolute_path_conflict")
            if directory_path:
                clean_cwd = str(path_value)
                clean_path = "."
            else:
                clean_cwd = str(path_value.parent)
                clean_path = path_value.name

        if clean_workspace_id:
            return {"workspace_id": clean_workspace_id, "operation_root": None, "path": clean_path}

        provider = self.execution_provider
        if not clean_cwd:
            selected = default_project_location(self.service, context)
            if selected["workspace_id"]:
                return {
                    "workspace_id": str(selected["workspace_id"]),
                    "operation_root": None,
                    "path": clean_path,
                }
            clean_cwd = selected["working_directory"]
        resolver = getattr(provider, "resolve_workdir", None)
        if not callable(resolver):
            raise ProjectWorkspaceError("execution_path_authority_unavailable")
        if clean_cwd == "alias:project" or clean_cwd.startswith("alias:project/"):
            scope = self._scope(context)
            clean_cwd = self.service.execution_cwd(
                scope=scope,
                alias_value=clean_cwd,
                execution_provider=provider,
            )
        try:
            root = resolver(clean_cwd)
        except Exception as exc:
            raise ProjectWorkspaceError("invalid_execution_cwd", detail=str(exc)) from exc
        return {"workspace_id": "", "operation_root": root, "path": clean_path}

    def admit_execution(self, *, call, context):
        if self.tool_type == "manage_project_workspace":
            return ToolExecutionAdmission.allow(call)
        try:
            path = str(call.get("path") or "")
            location = self._operation_location(
                context=context, workspace_id=str(call.get("workspace_id") or ""),
                cwd=str(call.get("cwd") or ""), path=path,
                directory_path=call.get("action") == "list" or (
                    call.get("action") == "search" and Path(path).is_absolute() and Path(path).is_dir()),
            )
            bound = {key: value for key, value in call.items() if key not in {"cwd", "workspace_id"}}
            if "path" in call:
                bound["path"] = location["path"]
            if location["workspace_id"]:
                bound["workspace_id"] = location["workspace_id"]
            else:
                bound["cwd"] = str(location["operation_root"])
            return ToolExecutionAdmission.allow(bound)
        except ProjectWorkspaceError as exc:
            return ToolExecutionAdmission.stop(self._result({"status": "rejected", "reason": exc.reason, **exc.details}))

    def _operation_scope(self, *, context: ToolExecutionContext, location: Mapping[str, Any]):
        """Resolve identity only when a registered project is actually used.

        A cwd already authorized by the execution provider is a filesystem
        operation, not project-catalog state.  Requiring a QQ group actor for
        that path made basic inspect/write/patch fail during host-initiated or
        attention continuations even though Shell could use the same cwd.
        """

        if location.get("operation_root") is not None:
            return None
        return self._scope(context)


class ManageProjectWorkspaceToolHandler(_ProjectWorkspaceHandler):
    tool_type = "manage_project_workspace"

    def tool_spec(self):
        return MANAGE_PROJECT_WORKSPACE_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "") != self.tool_type:
            return None
        action = str(value.get("action") or "").strip()
        if action not in {"list", "create", "open", "select", "archive", "current", "close"}:
            return None
        normalized = {"type": self.tool_type, "action": action}
        if action == "create":
            name = str(value.get("display_name") or "").strip()
            if not name:
                return None
            normalized["display_name"] = name
        if action == "open":
            path = str(value.get("path") or "").strip()
            if not path:
                return None
            normalized["path"] = path
            display_name = str(value.get("display_name") or "").strip()
            if display_name:
                normalized["display_name"] = display_name
        if action in {"select", "archive"}:
            workspace_id = str(value.get("workspace_id") or "").strip()
            if not workspace_id:
                return None
            normalized["workspace_id"] = workspace_id
        if action == "list":
            normalized["include_archived"] = bool(value.get("include_archived"))
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        scope = lambda: self._scope(context)
        action = str(call.get("action") or "")
        if action == "create":
            return self._execute(lambda: {"status": "succeeded", **self.service.create(scope=scope(), display_name=call["display_name"])})
        if action == "open":
            return self._execute(
                lambda: {
                    "status": "succeeded",
                    **self.service.bind_existing(
                        scope=scope(),
                        host_directory=call["path"],
                        display_name=str(call.get("display_name") or ""),
                    ),
                }
            )
        if action == "select":
            return self._execute(lambda: {"status": "succeeded", **self.service.select(scope=scope(), workspace_id=call["workspace_id"])})
        if action == "archive":
            return self._execute(lambda: {"status": "succeeded", **self.service.archive(scope=scope(), workspace_id=call["workspace_id"])})
        if action == "current":
            return self._execute(
                lambda: {
                    "status": "succeeded",
                    "workspace": self.service.current(scope=scope()),
                }
            )
        if action == "close":
            return self._execute(
                lambda: {
                    "status": "succeeded",
                    **self.service.close(scope=scope()),
                }
            )
        return self._execute(lambda: self.service.list(scope=scope(), include_archived=bool(call.get("include_archived"))))


class ProjectInspectToolHandler(_ProjectWorkspaceHandler):
    tool_type = "project_inspect"

    def tool_spec(self):
        return PROJECT_INSPECT_TOOL_SPEC

    def argument_error(self, value: Mapping[str, Any]) -> str:
        """Name the violated action contract instead of dumping its schema."""
        action = value.get("action")

        def issue(field: str, reason: str, expected: str) -> str:
            return "project_inspect 本次未执行。参数错误：" + json.dumps(
                {"action": action, "field": field, "reason": reason, "expected": expected},
                ensure_ascii=False, separators=(",", ":"),
            )

        if action not in ("list", "search", "read"):
            return issue("action", "invalid_action", "list | search | read")
        required = {"search": "query", "read": "path"}.get(action)
        if required:
            supplied = value.get(required)
            if not isinstance(supplied, str) or not (supplied.strip() if required == "path" else supplied):
                return issue(required, "required_for_action", f"action={action} requires a non-empty {required}")
        action_fields = {
            "list": {"pattern", "max_depth", "include_hidden"},
            "search": {"query", "file_glob", "match_mode", "result_mode", "context_lines", "case_sensitive", "include_hidden", "include", "regex"},
            "read": {"start_line", "line_count"},
        }
        all_action_fields = set().union(*action_fields.values())
        misplaced = sorted((set(value) & all_action_fields) - action_fields[action])
        if misplaced:
            return issue(misplaced[0], "field_not_used_by_action", f"remove {misplaced[0]} from action={action}")
        for field, choices in (("match_mode", ("literal", "regex")), ("result_mode", ("lines", "files", "count"))):
            if field in value and value[field] not in choices:
                return issue(field, "invalid_choice", " | ".join(choices))
        for field, low, high in (("context_lines", 0, 10), ("start_line", 1, 2_147_483_647), ("line_count", 1, 2000), ("max_depth", 0, 20)):
            if field in value and (type(value[field]) is not int or not low <= value[field] <= high):
                return issue(field, "invalid_range", f"integer {low}..{high}")
        return ""

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "") != self.tool_type:
            return None
        if self.argument_error(value):
            return None
        action = value["action"]
        normalized: dict[str, Any] = {
            "type": self.tool_type,
            "action": action,
            "path": str(value.get("path") or ("" if action == "read" else ".")).strip(),
        }
        if value.get("workspace_id"):
            normalized["workspace_id"] = str(value.get("workspace_id")).strip()
        if value.get("cwd"):
            normalized["cwd"] = str(value.get("cwd")).strip()
        if value.get("cursor"):
            normalized["cursor"] = str(value.get("cursor")).strip()
        if action == "list":
            normalized["pattern"] = str(value.get("pattern") or "*").strip() or "*"
            normalized["max_depth"] = value.get("max_depth", 2)
            normalized["include_hidden"] = bool(value.get("include_hidden", False))
        elif action == "search":
            mode = value.get("match_mode", "regex" if value.get("regex") else "literal")
            result_mode = value.get("result_mode", "lines")
            normalized.update(
                {
                    "query": value["query"],
                    "file_glob": str(value.get("file_glob") or value.get("include") or "*").strip() or "*",
                    "match_mode": mode,
                    "case_sensitive": bool(value.get("case_sensitive", True)),
                    "include_hidden": bool(value.get("include_hidden", False)),
                    "result_mode": result_mode,
                    "context_lines": value.get("context_lines", 0),
                }
            )
        else:
            normalized["start_line"] = value.get("start_line", 1)
            normalized["line_count"] = value.get("line_count", 400)
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        try:
            action = str(call.get("action") or "")
            params_hash = self._params_hash(call)
            cursor_state = self._parse_cursor(call=call, context=context, params_hash=params_hash)
            if action == "list":
                location = self._operation_location(
                    context=context,
                    workspace_id=str(call.get("workspace_id") or ""),
                    cwd=str(call.get("cwd") or ""),
                    path=str(call.get("path") or "."),
                    directory_path=Path(str(call.get("path") or ".")).expanduser().is_absolute(),
                )
                data = self.service.inspect_list(
                    scope=self._operation_scope(context=context, location=location),
                    workspace_id=str(location["workspace_id"]),
                    operation_root=location["operation_root"],
                    path=str(location["path"] or "."),
                    pattern=str(call.get("pattern") or "*"),
                    max_depth=int(call.get("max_depth") or 0),
                    include_hidden=bool(call.get("include_hidden")),
                )
                return self._render_entry_page(
                    action=action,
                    call=call,
                    context=context,
                    data=data,
                    items=list(data["entries"]),
                    start=int(cursor_state.get("i") or 0),
                    row_offset=int(cursor_state.get("o") or 0),
                    expected_fingerprint=str(cursor_state.get("f") or ""),
                    render=self._render_list_entry,
                    heading="项目目录",
                )
            if action == "search":
                search_path = Path(str(call.get("path") or ".")).expanduser()
                location = self._operation_location(
                    context=context,
                    workspace_id=str(call.get("workspace_id") or ""),
                    cwd=str(call.get("cwd") or ""),
                    path=str(call.get("path") or "."),
                    # Only a directory can be the execution cwd.  An absolute
                    # file uses its parent authority and remains the search path.
                    directory_path=search_path.is_absolute() and search_path.is_dir(),
                )
                data = self.service.inspect_search(
                    scope=self._operation_scope(context=context, location=location),
                    workspace_id=str(location["workspace_id"]),
                    operation_root=location["operation_root"],
                    path=str(location["path"] or "."),
                    query=str(call.get("query") or ""),
                    include=str(call.get("file_glob") or call.get("include") or "*"),
                    regex=call.get("match_mode", "regex" if call.get("regex") else "literal") == "regex",
                    case_sensitive=bool(call.get("case_sensitive", True)),
                    include_hidden=bool(call.get("include_hidden")),
                    result_mode=str(call.get("result_mode", "lines")),
                    context_lines=int(call.get("context_lines", 0)),
                    cancel_requested=context.cancel_requested,
                )
                return self._render_entry_page(
                    action=action,
                    call=call,
                    context=context,
                    data=data,
                    items=self._coalesce_search_context(list(data["matches"])),
                    start=int(cursor_state.get("i") or 0),
                    row_offset=int(cursor_state.get("o") or 0),
                    expected_fingerprint=str(cursor_state.get("f") or ""),
                    render=self._render_search_match,
                    heading="项目搜索",
                )
            location = self._operation_location(
                context=context,
                workspace_id=str(call.get("workspace_id") or ""),
                cwd=str(call.get("cwd") or ""),
                path=str(call.get("path") or ""),
            )
            data = self.service.inspect_read(
                scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]),
                operation_root=location["operation_root"],
                path=str(location["path"] or ""),
            )
            return self._render_read_page(
                call=call,
                context=context,
                data=data,
                cursor_state=cursor_state,
            )
        except ProjectWorkspaceError as exc:
            if exc.reason == "search_cancelled":
                from ..scheduling.batch import cancelled_tool_result
                result = cancelled_tool_result(self.tool_type)
                result.stream_events[0]["reason"] = exc.reason
                result.followup_context = "Source search was cancelled; no complete search result is available."
                result.capability_result = CapabilityResult(is_error=True, status="cancelled", reason=exc.reason,
                    content={"status": "cancelled", "reason": exc.reason})
                return result
            return self._failure(exc.reason, **exc.details)
        except ValueError as exc:
            return self._failure(str(exc) or "cursor_invalid")
        except Exception:
            return self._failure("project_inspect_internal_error")

    def _render_entry_page(
        self,
        *,
        action: str,
        call: dict[str, Any],
        context: ToolExecutionContext,
        data: dict[str, Any],
        items: list[dict[str, Any]],
        start: int,
        row_offset: int,
        expected_fingerprint: str,
        render,
        heading: str,
    ) -> ToolExecutionResult:
        fingerprint = str(data["fingerprint"])
        if action == "search" and data.get("context_lines"):
            # Old cursors indexed duplicated windows; never reinterpret their
            # offsets against the coalesced model projection of the same source.
            fingerprint = hashlib.sha256(("search-context-union-v1:" + fingerprint).encode("utf-8")).hexdigest()
        fingerprint = self._location_fingerprint(data, fingerprint)
        if context.result_consumer == "program":
            fingerprint = hashlib.sha256(("structured-entries-v1:" + fingerprint).encode("utf-8")).hexdigest()
        if expected_fingerprint and expected_fingerprint != fingerprint:
            return self._failure("stale_cursor", detail="project inspection result changed since the previous page")
        if start < 0 or start > len(items) or row_offset < 0 or (start == len(items) and row_offset):
            return self._failure("cursor_invalid", detail="cursor position is outside the result")
        workspace_id = str(data.get("workspace_id") or "")
        effective_cwd = str(data.get("effective_cwd") or "")
        location_label = f"workspace_id：{workspace_id or 'none'}  effective_cwd：{effective_cwd}"
        lines = [f"【{heading}】", f"{location_label}  路径：{data['path']}"]
        if action == "list":
            lines.append(
                f"遍历：{data.get('visited_entries', 0)} 个条目，最大深度 {data.get('max_depth', 0)}；"
                f"未递归标准缓存/构建目录 {data.get('pruned_directories', 0)} 个"
            )
        if action == "search":
            lines.append(
                f"查询：{data['query']}  文件过滤：{data['include']}  扫描：{data['scanned_files']} 个 UTF-8 文本文件 / {data['scanned_bytes']} 字节；"
                f"跳过二进制 {data.get('skipped_binary', 0)} 个，超大文件 {data.get('skipped_too_large', 0)} 个"
            )
            lines.append(f"search_backend={data['search_backend']}; result_mode={data['result_mode']}; respects_ignore_files=false; 标准依赖/缓存/构建目录不递归。")
            if data.get("candidate_backend"):
                candidate = f"candidate_backend={data['candidate_backend']}"
                if data.get("candidate_fallback_reason"):
                    candidate += f"; fallback_reason={data['candidate_fallback_reason']}"
                if "candidate_exit_code" in data:
                    candidate += f"; candidate_exit_code={data['candidate_exit_code']}"
                lines.append(candidate)
        if row_offset:
            lines.append(f"当前从条目 {start + 1} 的字符位置 {row_offset + 1} 继续；本页可能是同一条目的后续行。")
        budget = self._page_byte_budget(lines, call, data, body_limit=32_000)
        rows: list[str] = []
        page_entries = []
        program = context.result_consumer == "program"
        end = start
        next_row_offset = row_offset
        used = 0
        from ...paged_reading import slice_page

        for item in items[start:]:
            row = json.dumps(item, ensure_ascii=False, separators=(",", ":")) if program else render(item)
            if next_row_offset > len(row):
                return self._failure("cursor_invalid", detail="cursor position is outside the entry")
            remaining = row[next_row_offset:]
            size = len(remaining.encode("utf-8")) + 1
            if used + size > budget:
                if rows:
                    break
                # An oversized context block gets complete-line pages. A single
                # oversized line retains an explicit offset for lossless readback.
                chunk, position, _ = slice_page(row, start=next_row_offset,
                    budget_chars=budget - 1, budget_lines=2000, budget_bytes=budget - 1)
                rows.append(chunk)
                if program:
                    page_entries.append({"index": end, "json_fragment": chunk,
                        "offset": next_row_offset, "next_offset": position, "complete": position == len(row)})
                next_row_offset = position
                if position == len(row):
                    end += 1
                    next_row_offset = 0
                break
            rows.append(remaining)
            if program:
                page_entries.append({"index": end, **({"json_fragment": remaining,
                    "offset": next_row_offset, "next_offset": len(row), "complete": True}
                    if next_row_offset else {"value": item})})
            used += size
            end += 1
            next_row_offset = 0
        complete = end >= len(items) and next_row_offset == 0
        lines.extend(rows or ["(没有匹配结果)"])
        if not bool(data.get("scan_complete", True)):
            lines.append("扫描未覆盖全部文件；可缩小 path、pattern 或 file_glob 继续定位。")
        continuation = None
        if not complete:
            continuation_call = self._bind_page_location(call, data)
            cursor = self._make_cursor(
                call=continuation_call,
                context=context,
                payload={"i": end, "o": next_row_offset, "f": fingerprint},
            )
            continuation = self._continuation_call(continuation_call, cursor)
            if row_offset or next_row_offset:
                lines.append(f"本页含条目片段；已完成至条目 {end} / {len(items)}，按 next_call 继续剩余内容。")
            else:
                lines.append(f"本页展示完整条目 {start + 1}-{end} / {len(items)}。证据够用即可继续，需要后续结果时按 next_call 调用。")
        else:
            lines.append(f"已展示全部 {len(items)} 个结果。")
        return self._success(
            action=action,
            program=program,
            structured={"path": data["path"], "entries": page_entries},
            content="\n".join(lines),
            complete=complete,
            continuation=continuation,
            diagnostics={
                "workspace_id": data["workspace_id"],
                "effective_cwd": effective_cwd,
                "shown": len(rows),
                "shown_through": end,
                "entry_partial": bool(row_offset or next_row_offset),
                "total": len(items),
                "scan_complete": bool(data.get("scan_complete", True)),
                "skipped_binary": int(data.get("skipped_binary", 0)),
                "skipped_too_large": int(data.get("skipped_too_large", 0)),
                "pruned_directories": int(data.get("pruned_directories", 0)),
            },
        )

    def _render_read_page(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
        data: dict[str, Any],
        cursor_state: dict[str, Any],
    ) -> ToolExecutionResult:
        lines_source = list(data["lines"])
        expected_fingerprint = str(cursor_state.get("f") or "")
        source_sha256 = str(data["sha256"])
        fingerprint = self._location_fingerprint(data, source_sha256)
        if expected_fingerprint and expected_fingerprint != fingerprint:
            return self._failure("stale_cursor", detail="project file changed since the previous page")
        requested_start = int(call.get("start_line") or 1) - 1
        if lines_source and requested_start >= len(lines_source):
            return self._failure(
                "start_line_out_of_range",
                path=data["path"],
                start_line=requested_start + 1,
                total_lines=len(lines_source),
            )
        line_index = int(cursor_state.get("l") if "l" in cursor_state else requested_start)
        column = int(cursor_state.get("c") or 0)
        requested_stop = min(len(lines_source), requested_start + int(call.get("line_count") or 400))
        if line_index < requested_start or line_index > requested_stop or column < 0:
            return self._failure("cursor_invalid", detail="cursor position is outside the requested line range")
        workspace_id = str(data.get("workspace_id") or "")
        effective_cwd = str(data.get("effective_cwd") or "")
        location_label = f"workspace_id：{workspace_id or 'none'}  effective_cwd：{effective_cwd}"
        lines = [
            "【项目源码读取】",
            f"{location_label}  文件：{data['path']}",
            f"revision：{self._revision(context=context, cwd=effective_cwd, path=data['path'], sha256=source_sha256)}  文件大小：{data['bytes']} 字节  总行数：{len(lines_source)}",
        ]
        budget = self._page_byte_budget(lines, call, data, body_limit=50_000)
        rendered: list[str] = []
        page_lines = []
        used = 0
        from ...paged_reading import slice_page
        while line_index < requested_stop and len(rendered) < 2000:
            source_line = lines_source[line_index]
            prefix = f"{line_index + 1:>6} | " if column == 0 else f"{line_index + 1:>6}:{column + 1} | "
            available = budget - used - len(prefix) - 1
            if available < 4:
                break
            if rendered and (len(source_line) - column > available or len(source_line[column:].encode("utf-8")) > available):
                break
            chunk, next_column, _ = slice_page(source_line, start=column,
                budget_chars=available, budget_lines=1, budget_bytes=available)
            rendered.append(prefix + chunk)
            page_lines.append({"line": line_index + 1, "column": column,
                "text": chunk, "complete": next_column >= len(source_line)})
            used += len(prefix) + len(chunk.encode("utf-8")) + 1
            column = next_column
            if column < len(source_line):
                break
            line_index += 1
            column = 0
            if used >= budget:
                break
        complete = line_index >= requested_stop
        lines.extend(rendered)
        if not lines_source:
            lines.append("(文件为空)")
        continuation = None
        next_range_call = None
        if not complete:
            continuation_call = self._bind_page_location(call, data)
            cursor = self._make_cursor(
                call=continuation_call,
                context=context,
                payload={"l": line_index, "c": column, "f": fingerprint},
            )
            continuation = self._continuation_call(continuation_call, cursor)
            lines.append("请求范围仍有内容未展示；当前证据够用即可继续，需要后续源码时按 continuation 调用。")
        else:
            if lines_source:
                lines.append(f"已完整展示请求行范围 {requested_start + 1}-{requested_stop}。")
            else:
                lines.append("该文件没有可读取的文本行。")
            if requested_stop < len(lines_source):
                next_range_call = self._bind_page_location({key: value for key, value in call.items() if key != "cursor"}, data)
                next_range_call = {**next_range_call, "type": self.tool_type, "start_line": requested_stop + 1}
                lines.append(f"文件后面还有 {len(lines_source) - requested_stop} 行；需要下一范围时使用：")
                lines.append("next_range_call: " + self._call_text(next_range_call))
            else:
                lines.append("已到文件末尾。")
        return self._success(
            action="read",
            program=context.result_consumer == "program",
            structured={"path": data["path"], "lines": page_lines,
                "revision": self._revision(context=context, cwd=effective_cwd, path=data["path"], sha256=source_sha256)},
            content="\n".join(lines),
            complete=complete,
            continuation=continuation,
            diagnostics={
                "workspace_id": data["workspace_id"],
                "effective_cwd": effective_cwd,
                "path": data["path"],
                "sha256": source_sha256,
                "start_line": requested_start + 1,
                "end_line": requested_stop,
                "total_lines": len(lines_source),
                "reached_eof": complete and requested_stop >= len(lines_source),
                "remaining_lines": max(0, len(lines_source) - line_index),
                "partial_line": column > 0,
                "next_range_call": next_range_call,
            },
        )

    def _success(
        self,
        *,
        action: str,
        content: str,
        complete: bool,
        continuation: dict[str, Any] | None,
        diagnostics: dict[str, Any],
        structured: dict[str, Any],
        program: bool,
    ) -> ToolExecutionResult:
        if continuation:
            content += "\nnext_call: " + self._call_text(continuation)
        payload = {"status": "ok", "action": action, **structured,
            "complete": complete, "continuation": continuation,
            "diagnostics": {k: v for k, v in diagnostics.items() if k != "sha256"}}
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[{"type": "project_inspected", "status": "succeeded", "action": action}],
            followup_context=content,
            capability_result=CapabilityResult(is_error=False, status="ok", content=payload, value=payload) if program else None,
            followup_envelope=ToolFollowupEnvelope(
                content=content,
                producer_bounded=True,
                complete=complete,
                continuation=continuation,
                diagnostics=diagnostics,
            ),
        )

    def _failure(self, reason: str, **details: Any) -> ToolExecutionResult:
        payload = {"status": "rejected", "reason": str(reason or "project_inspect_failed"), **details}
        content = (
            "项目源码检查没有完成。实际返回数据："
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            + "。不要声称已经读取未返回的文件或结果；请依据 reason 调整。"
        )
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[{"type": "project_inspected", **payload}],
            capability_result=CapabilityResult(is_error=True, status="rejected", reason=payload["reason"], content=payload),
            followup_context=content,
            followup_envelope=ToolFollowupEnvelope(
                content=content,
                producer_bounded=True,
                complete=True,
                continuation=None,
                diagnostics=payload,
            ),
        )

    def _make_cursor(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
        payload: dict[str, Any],
    ) -> str:
        from ...paged_reading import cursor_binding, json_payload, make_paged_cursor

        owner = cursor_binding(self.tool_type, context.profile_user_id, context.session_id)
        cursor = make_paged_cursor(
            tool="pi",
            binding=owner,
            payload=json_payload({"p": self._params_hash(call), **payload}),
        )
        from ..protocol.references import page_reference
        return page_reference(self.reference_store, context, tool=self.tool_type, target=self._params_hash(call), cursor=cursor)

    def _parse_cursor(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
        params_hash: str,
    ) -> dict[str, Any]:
        from ...paged_reading import cursor_binding, parse_json_payload, parse_paged_cursor

        cursor = str(call.get("cursor") or "").strip()
        if not cursor:
            return {}
        from ..protocol.references import resolve_page_reference
        cursor = resolve_page_reference(self.reference_store, context, tool=self.tool_type, target=params_hash, cursor=cursor)
        owner = cursor_binding(self.tool_type, context.profile_user_id, context.session_id)
        payload = parse_json_payload(parse_paged_cursor(cursor, tool="pi", binding=owner))
        if not isinstance(payload, dict) or str(payload.get("p") or "") != params_hash:
            raise ValueError("cursor_invalid")
        return payload

    @staticmethod
    def _params_hash(call: dict[str, Any]) -> str:
        params = {key: value for key, value in call.items() if key not in {"type", "cursor"}}
        encoded = json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _continuation_call(call: dict[str, Any], cursor: str) -> dict[str, Any]:
        return {key: value for key, value in call.items() if key != "cursor"} | {"cursor": cursor}

    @staticmethod
    def _bind_page_location(call: dict[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
        """Pin both continuations and next ranges to the actual inspected file."""
        if not data.get("effective_cwd"):
            return call
        bound = {key: value for key, value in call.items() if key not in {"cwd", "workspace_id", "path"}}
        bound["path"] = data["path"]
        if data.get("workspace_id"):
            return {**bound, "workspace_id": data["workspace_id"]}
        # A relative cwd or alias:project is mutable selection, not identity.
        # Use the authorized, resolved root already used by this operation.
        return {**bound, "cwd": str(data["effective_cwd"])}

    @staticmethod
    def _location_fingerprint(data: Mapping[str, Any], source_fingerprint: str) -> str:
        """Old content-only pages must not migrate to a same-content other root."""
        identity = ["inspection-location-v1", os.path.normcase(str(data["effective_cwd"])),
                    str(data["path"]), source_fingerprint]
        return hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()

    @staticmethod
    def _call_text(call: Mapping[str, Any]) -> str:
        arguments = {key: value for key, value in call.items() if key != "type"}
        return "project_inspect(" + json.dumps(arguments, ensure_ascii=False, separators=(",", ":")) + ")"

    def _page_byte_budget(self, heading: list[str], call: dict[str, Any], data: Mapping[str, Any], *, body_limit: int) -> int:
        # Measure variable paths/selectors; reserve 4 KiB for an opaque cursor,
        # progress/EOF text and line separators. Cursors contain fixed hashes and
        # bounded numeric positions, never source text or the search query.
        selectors = self._bind_page_location({key: value for key, value in call.items() if key != "cursor"}, data)
        frame_bytes = len("\n".join(heading).encode("utf-8")) + len(self._call_text(selectors).encode("utf-8")) + 4096
        budget = min(body_limit, self.tool_spec().max_result_bytes - frame_bytes)
        if budget < 512:
            raise ProjectWorkspaceError("inspection_selectors_too_large", recommended_action="use_a_shorter_path_or_query")
        return budget

    @staticmethod
    def _render_list_entry(item: dict[str, Any]) -> str:
        suffix = "/" if str(item.get("kind") or "") == "directory" and not str(item.get("path") or "").endswith("/") else ""
        return f"- {item.get('path', '')}{suffix}  kind={item.get('kind', '')}  bytes={item.get('bytes', 0)}"

    @staticmethod
    def _coalesce_search_context(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Project overlapping windows once without changing match/cursor indices.

        The service's matches and fingerprint stay authoritative. Each projected
        entry still owns its original hit; only context rows are shared across
        overlapping windows in the same file, before byte pagination runs.
        """
        if not any(item.get("context") for item in items):
            return items
        projected = [{**item, "context": []} for item in items]
        groups: list[list[int]] = []
        right = 0
        for index, item in enumerate(items):
            numbers = [int(item["line"]), *(int(row["line"]) for row in item.get("context", []))]
            left, end = min(numbers), max(numbers)
            if groups and items[groups[-1][-1]]["path"] == item["path"] and left <= right:
                groups[-1].append(index)
                right = max(right, end)
            else:
                groups.append([index])
                right = end
        for group in groups:
            contexts: dict[int, dict[str, Any]] = {}
            hits = {int(items[index]["line"]): items[index] for index in group}
            for index in group:
                for row in items[index].get("context", []):
                    contexts.setdefault(int(row["line"]), row)
            owner = 0
            for number, row in sorted(contexts.items()):
                hit = hits.get(number)
                # A centered long-line hit and a line-prefix context are two
                # different source slices, even when their text happens to match.
                if hit is not None and int(hit.get("preview_start_column", 1)) == 1 and hit["text"] == row["text"]:
                    continue
                while owner + 1 < len(group) and int(items[group[owner + 1]]["line"]) <= number:
                    owner += 1
                projected[group[owner]]["context"].append(dict(row))
        return projected

    @staticmethod
    def _render_search_match(item: dict[str, Any]) -> str:
        if "line" not in item:
            return item["path"] + (f": matching_lines={item['matching_lines']}" if "matching_lines" in item else "")
        suffix = ""
        if item.get("preview_truncated"):
            suffix = (
                f" [preview columns {item.get('preview_start_column', 0)}-{item.get('preview_end_column', 0)}"
                f" of {item.get('line_chars', 0)}; read this line for full text]"
            )
        rows = [(int(item["line"]), f"- {item['path']}:{item['line']}:{item['column']} | {item['text']}{suffix}")]
        for row in item.get("context", []):
            rows.append((row["line"], f"  {item['path']}:{row['line']} | {row['text']}" + (" [preview clipped]" if row["preview_truncated"] else "")))
        return "\n".join(text for _, text in sorted(rows))

    @staticmethod
    def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
        try:
            parsed = int(default if value is None else value)
        except (TypeError, ValueError):
            parsed = default
        return max(minimum, min(maximum, parsed))


class WorkspaceWriteToolHandler(_ProjectWorkspaceHandler):
    tool_type = "write_file"

    def tool_spec(self):
        return WORKSPACE_WRITE_TOOL_SPEC

    def argument_error(self, value: Mapping[str, Any]) -> str:
        """Name the violated write_file field contract without coercing bad types."""
        if not isinstance(value, Mapping):
            return "write_file 本次未执行。参数错误：" + json.dumps(
                {"field": "arguments", "reason": "invalid_type", "expected": "JSON object"},
                ensure_ascii=False, separators=(",", ":"),
            )

        def issue(field: str, reason: str, expected: str) -> str:
            return "write_file 本次未执行。参数错误：" + json.dumps(
                {"field": field, "reason": reason, "expected": expected},
                ensure_ascii=False, separators=(",", ":"),
            )

        if "path" not in value or value.get("path") is None:
            return issue("path", "required_field", "non-empty file path string")
        raw_path = value.get("path")
        if not isinstance(raw_path, str):
            return issue("path", "invalid_type", "non-empty file path string")
        if not raw_path.strip():
            return issue("path", "blank_path", "non-empty file path string")

        if "content" not in value:
            return issue("content", "required_field", 'UTF-8 string (empty string "" is allowed)')
        raw_content = value.get("content")
        if not isinstance(raw_content, str):
            return issue(
                "content",
                "invalid_type",
                'UTF-8 string; null and non-string values are rejected (empty string "" is allowed)',
            )

        if "mode" in value:
            raw_mode = value.get("mode")
            if not isinstance(raw_mode, str):
                return issue("mode", "invalid_type", "create | replace | create_or_replace")
            if raw_mode not in ("create", "replace", "create_or_replace"):
                return issue("mode", "invalid_choice", "create | replace | create_or_replace")

        for key in ("workspace_id", "cwd", "expected_revision", "expected_sha256"):
            if key in value and not isinstance(value.get(key), str):
                return issue(key, "invalid_type", "string")
        if "expected_revision" in value and not _FILE_REVISION_PATTERN.fullmatch(value["expected_revision"]):
            return issue("expected_revision", "invalid_revision", "revN or 64-hex SHA-256")
        return ""

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "") != self.tool_type:
            return None
        if self.argument_error(value):
            return None
        path = value["path"].strip()
        normalized = {
            "type": self.tool_type,
            "path": path,
            "content": value["content"],
            "mode": value["mode"] if "mode" in value else "create_or_replace",
        }
        for key in ("workspace_id", "expected_sha256", "expected_revision", "cwd"):
            if key in value and value[key].strip():
                normalized[key] = value[key].strip()
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        def operation():
            raw_path = call.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ProjectWorkspaceError("invalid_relative_path", field="path")
            raw_content = call.get("content")
            if not isinstance(raw_content, str):
                raise ProjectWorkspaceError("invalid_write_content", field="content")
            raw_mode = call.get("mode", "create_or_replace")
            if not isinstance(raw_mode, str) or raw_mode not in ("create", "replace", "create_or_replace"):
                raise ProjectWorkspaceError("invalid_write_mode", field="mode")
            for key in ("workspace_id", "cwd", "expected_revision", "expected_sha256"):
                if key in call and not isinstance(call.get(key), str):
                    raise ProjectWorkspaceError("invalid_write_argument", field=key)
            location = self._operation_location(
                context=context,
                workspace_id=str(call.get("workspace_id") or ""),
                cwd=str(call.get("cwd") or ""),
                path=raw_path.strip(),
            )
            _, root = self.service._resolve_operation_root(scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]), operation_root=location["operation_root"])
            expected = self._expected_revision(str(call.get("expected_revision") or call.get("expected_sha256") or ""),
                context=context, cwd=root, path=location["path"])
            if call.get("expected_revision") and call.get("expected_sha256") and expected != call["expected_sha256"]:
                raise ProjectWorkspaceError("file_revision_conflict")
            return self.service.write(
                scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]),
                operation_root=location["operation_root"],
                path=str(location["path"] or ""),
                content=raw_content,
                expected_sha256=expected,
                mode=raw_mode,
            )
        return self._execute(operation, context=context)


class WorkspaceEditToolHandler(_ProjectWorkspaceHandler):
    tool_type = "edit"

    def tool_spec(self):
        return WORKSPACE_EDIT_TOOL_SPEC

    def argument_error(self, value: Mapping[str, Any]) -> str:
        """Name the violated edit field contract without coercing bad types."""
        if not isinstance(value, Mapping):
            return "edit 本次未执行。参数错误：" + json.dumps(
                {"field": "arguments", "reason": "invalid_type", "expected": "JSON object"},
                ensure_ascii=False, separators=(",", ":"),
            )

        def issue(field: str, reason: str, expected: str) -> str:
            return "edit 本次未执行。参数错误：" + json.dumps(
                {"field": field, "reason": reason, "expected": expected},
                ensure_ascii=False, separators=(",", ":"),
            )

        if "path" not in value or value.get("path") is None:
            return issue("path", "required_field", "non-empty file path string")
        if not isinstance(value.get("path"), str) or not value["path"].strip():
            return issue("path", "invalid_type", "non-empty file path string")

        for key in ("old_string", "new_string"):
            if key not in value or value.get(key) is None:
                return issue(key, "required_field", 'string; new_string may be "" to delete text')
            if not isinstance(value.get(key), str):
                return issue(key, "invalid_type", 'string; new_string may be "" to delete text')
        if not value["old_string"]:
            return issue("old_string", "blank_old_string", "non-empty exact current text")

        if "replace_all" in value and not isinstance(value.get("replace_all"), bool):
            return issue("replace_all", "invalid_type", "boolean")

        for key in ("workspace_id", "cwd", "expected_revision"):
            if key in value and not isinstance(value.get(key), str):
                return issue(key, "invalid_type", "string")
        if "expected_revision" in value and not _FILE_REVISION_PATTERN.fullmatch(value["expected_revision"]):
            return issue("expected_revision", "invalid_revision", "revN or 64-hex SHA-256")
        return ""

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "") != self.tool_type:
            return None
        if self.argument_error(value):
            return None
        normalized = {
            "type": self.tool_type,
            "path": value["path"].strip(),
            "old_string": value["old_string"],
            "new_string": value["new_string"],
            "replace_all": value.get("replace_all", False),
        }
        for key in ("workspace_id", "cwd", "expected_revision"):
            if key in value and value[key].strip():
                normalized[key] = value[key].strip()
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        def operation():
            raw_path = call.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                raise ProjectWorkspaceError("invalid_edit_arguments", field="path")
            raw_old = call.get("old_string")
            raw_new = call.get("new_string")
            if not isinstance(raw_old, str) or not raw_old:
                raise ProjectWorkspaceError("invalid_edit_arguments", field="old_string")
            if not isinstance(raw_new, str):
                raise ProjectWorkspaceError("invalid_edit_arguments", field="new_string")
            raw_replace_all = call.get("replace_all", False)
            if not isinstance(raw_replace_all, bool):
                raise ProjectWorkspaceError("invalid_edit_arguments", field="replace_all")
            for key in ("workspace_id", "cwd", "expected_revision"):
                if key in call and not isinstance(call.get(key), str):
                    raise ProjectWorkspaceError("invalid_edit_arguments", field=key)
            location = self._operation_location(
                context=context,
                workspace_id=str(call.get("workspace_id") or ""),
                cwd=str(call.get("cwd") or ""),
                path=raw_path.strip(),
            )
            _, root = self.service._resolve_operation_root(
                scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]),
                operation_root=location["operation_root"],
            )
            expected = self._expected_revision(
                str(call.get("expected_revision") or ""),
                context=context,
                cwd=root,
                path=location["path"],
            )
            return self.service.edit_text(
                scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]),
                operation_root=location["operation_root"],
                path=str(location["path"] or ""),
                old_string=raw_old,
                new_string=raw_new,
                replace_all=raw_replace_all,
                expected_sha256=expected,
            )
        return self._execute(operation, context=context)


class WorkspacePatchToolHandler(_ProjectWorkspaceHandler):
    tool_type = "apply_patch"

    def tool_spec(self):
        return WORKSPACE_PATCH_TOOL_SPEC

    def argument_error(self, value: Mapping[str, Any]) -> str:
        """Name the violated apply_patch contract without coercing bad types."""
        if not isinstance(value, Mapping):
            return "apply_patch 本次未执行。参数错误：" + json.dumps(
                {"field": "arguments", "reason": "invalid_type", "expected": "JSON object"},
                ensure_ascii=False, separators=(",", ":"),
            )

        def issue(field: str, reason: str, expected: str) -> str:
            return "apply_patch 本次未执行。参数错误：" + json.dumps(
                {"field": field, "reason": reason, "expected": expected},
                ensure_ascii=False, separators=(",", ":"),
            )

        if "patch" not in value or value.get("patch") is None:
            return issue(
                "patch",
                "required_field",
                "non-empty count-free patch bounded by *** Begin Patch and *** End Patch",
            )
        raw_patch = value.get("patch")
        if not isinstance(raw_patch, str):
            return issue(
                "patch",
                "invalid_type",
                "non-empty count-free patch string bounded by *** Begin Patch and *** End Patch",
            )
        if not raw_patch.strip():
            return issue(
                "patch",
                "blank_patch",
                "non-empty count-free patch bounded by *** Begin Patch and *** End Patch",
            )

        if "expected_files" in value:
            expected = value.get("expected_files")
            if not isinstance(expected, dict):
                return issue(
                    "expected_files",
                    "invalid_type",
                    "object mapping non-empty file paths to revision strings (revN or 64-hex SHA-256)",
                )
            for key, item in expected.items():
                if not isinstance(key, str) or not key.strip():
                    return issue("expected_files", "invalid_path_key", "non-empty relative file path keys")
                normalized_key = _unquote_declared_path(key, raw_patch)
                if _has_paired_outer_quotes(normalized_key):
                    return issue(
                        f"expected_files.{key}",
                        "quoted_path",
                        "unquoted file path key (remove the surrounding literal quotes)",
                    )
                if not isinstance(item, str):
                    return issue(f"expected_files.{key}", "invalid_type", "revision string (revN or 64-hex SHA-256)")
                if not _FILE_REVISION_PATTERN.fullmatch(item):
                    return issue(f"expected_files.{key}", "invalid_revision", "revN or 64-hex SHA-256")

        for key in ("workspace_id", "cwd"):
            if key in value and not isinstance(value.get(key), str):
                return issue(key, "invalid_type", "string")
        return ""

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "") != self.tool_type:
            return None
        if self.argument_error(value):
            return None
        expected = value.get("expected_files")
        normalized = {
            "type": self.tool_type,
            "patch": value["patch"],
            "expected_files": (
                {
                    _unquote_declared_path(key, value["patch"]): item
                    for key, item in expected.items()
                }
                if isinstance(expected, dict)
                else {}
            ),
        }
        for key in ("workspace_id", "cwd"):
            if key in value and value[key].strip():
                normalized[key] = value[key].strip()
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        def operation():
            raw_patch = call.get("patch")
            if not isinstance(raw_patch, str) or not raw_patch.strip():
                raise ProjectWorkspaceError("invalid_patch_arguments", field="patch")
            raw_expected = call.get("expected_files") if "expected_files" in call else {}
            if not isinstance(raw_expected, dict):
                raise ProjectWorkspaceError("invalid_expected_files", field="expected_files")
            validated_expected: dict[str, str] = {}
            for path_key, rev_value in raw_expected.items():
                if not isinstance(path_key, str) or not path_key.strip():
                    raise ProjectWorkspaceError("invalid_expected_files", field="expected_files")
                path_key = _unquote_declared_path(path_key, raw_patch)
                if _has_paired_outer_quotes(path_key):
                    raise ProjectWorkspaceError(
                        "quoted_path",
                        field=f"expected_files.{path_key}",
                        recommended_action="remove_surrounding_literal_quotes",
                    )
                if not isinstance(rev_value, str) or not _FILE_REVISION_PATTERN.fullmatch(rev_value):
                    raise ProjectWorkspaceError("invalid_expected_files", field=f"expected_files.{path_key}")
                validated_expected[path_key] = rev_value
            for key in ("workspace_id", "cwd"):
                if key in call and not isinstance(call.get(key), str):
                    raise ProjectWorkspaceError("invalid_patch_arguments", field=key)
            location = self._operation_location(
                context=context,
                workspace_id=str(call.get("workspace_id") or ""),
                cwd=str(call.get("cwd") or ""),
            )
            _, root = self.service._resolve_operation_root(scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]), operation_root=location["operation_root"])
            expected = {path: self._expected_revision(value, context=context, cwd=root, path=path)
                        for path, value in validated_expected.items()}
            return self.service.patch(
                scope=self._operation_scope(context=context, location=location),
                workspace_id=str(location["workspace_id"]),
                operation_root=location["operation_root"],
                patch_text=raw_patch,
                expected_files=expected,
            )
        return self._execute(operation, context=context)


__all__ = [
    "ManageProjectWorkspaceToolHandler",
    "ProjectInspectToolHandler",
    "WorkspacePatchToolHandler",
    "WorkspaceWriteToolHandler",
]
