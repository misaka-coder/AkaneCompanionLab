"""Model admission for one independent coding task; execution stays host-owned."""

from __future__ import annotations

from typing import Any
import json
from pathlib import Path

from capcore import CapabilityResult, CapabilityToolSpec
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from ...agent.subagents.model_route import resolve_subagent_route
from ...agent.subagents.policy import is_subagent_operator
from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult, ToolMetadata
from ..protocol.action_arguments import action_usage, action_argument_error, argument_issue
from .project_location import default_project_location


SPAWN_SUBAGENT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "Session created/resolved and any initial task accepted (not task completion)."},
        "agent_id": {"type": "string", "description": "Stable working-session ID."},
        "status": {
            "type": "string",
            "description": "registered (created idle), resolved (located existing without task), accepted (initial task queued), or steered (queued into active run).",
        },
        "message_id": {"type": "string", "description": "Present when an initial task was dispatched via agent_message."},
        "job_id": {"type": "string", "description": "Run job ID when an initial task was queued or steered."},
        "job_status": {"type": "string", "description": "Observed run status at admission (e.g. queued, running, paused)."},
        "control_state": {"type": "string", "description": "Observed run control state at admission."},
        "child_session_id": {"type": "string", "description": "Same working-session ID when a run was admitted."},
        "duplicate": {"type": "boolean", "description": "True when idempotent registration or admission matched an existing record."},
        "reason": {"type": "string", "description": "Optional admission or failure reason token."},
    },
    "required": ["ok", "agent_id", "status"],
    "additionalProperties": True,
}

MANAGE_SUBAGENTS_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "True when the query or all batch operations succeeded."},
        "agents": {
            "type": "array",
            "description": "list only: working sessions in the current conversation scope.",
            "items": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "job_id": {"type": "string"},
                    "label": {"type": "string"},
                    "status": {"type": "string"},
                    "control_state": {"type": "string"},
                    "model": {"type": "string"},
                    "archived": {"type": "boolean"},
                    "summary": {"type": "string"},
                },
                "required": ["agent_id", "job_id", "label", "status", "archived"],
                "additionalProperties": True,
            },
        },
        "next_cursor": {"type": ["integer", "null"], "description": "list/history: integer offset for the next page, or null when complete."},
        "total": {"type": "integer", "description": "history only: total run count in this session."},
        "agent_id": {"type": "string", "description": "view/history: resolved stable working-session ID."},
        "job_id": {"type": "string", "description": "view only: active or latest run head job ID."},
        "latest_job_id": {"type": "string", "description": "view only: latest recorded job ID."},
        "label": {"type": "string", "description": "view only: session name."},
        "archived": {"type": "boolean", "description": "view only: whether hidden in default lists."},
        "status": {"type": "string", "description": "view only: idle, queued, running, paused, succeeded, failed, or cancelled."},
        "control_state": {"type": "string", "description": "view only: run control state."},
        "project": {"type": "object", "description": "view only: bound working_directory and project_id.", "additionalProperties": True},
        "pending_inputs": {"type": "array", "description": "view only: unconsumed queued inputs.", "items": {"type": "object", "additionalProperties": True}},
        "reply": {"type": "object", "description": "view only: latest run reply summary (truncated).", "additionalProperties": True},
        "completion": {"type": "object", "description": "view only: completion status, model_consumed, and delivery receipt.", "additionalProperties": True},
        "progress": {"type": "array", "description": "view only: bounded recent public progress events.", "items": {"type": "object", "additionalProperties": True}},
        "artifacts": {"type": "array", "description": "view only: artifacts recorded on the current head run.", "items": {"type": "object", "additionalProperties": True}},
        "origin": {"type": "string", "description": "view only: registration, delegation, or dialogue."},
        "execution_epoch": {"type": "integer", "description": "view only: attempt counter."},
        "state_revision": {"type": "integer", "description": "view only: recovery state revision."},
        "recovery": {"type": "object", "description": "view only: recovery snapshot (empty object when normal).", "additionalProperties": True},
        "entries": {
            "type": "array",
            "description": "history only: paginated public run summaries (bounded task/answer/progress/inputs/artifacts, not full tool logs or MemCore memory).",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "sequence": {"type": "integer"},
                    "job_id": {"type": "string"},
                    "status": {"type": "string"},
                    "origin": {"type": "string"},
                    "message_id": {"type": "string"},
                    "reply_to": {"type": "string"},
                    "task": {"type": "string"},
                    "answer": {"type": "string"},
                    "reason": {"type": "string"},
                    "progress": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
                    "inputs": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
                    "artifacts": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
                },
                "required": ["kind", "sequence", "job_id", "status"],
                "additionalProperties": True,
            },
        },
        "results": {
            "type": "array",
            "description": "archive/restore/delete only: per-agent outcome rows.",
            "items": {
                "type": "object",
                "properties": {
                    "agent_id": {"type": "string"},
                    "ok": {"type": "boolean"},
                    "status": {"type": "string"},
                    "archived": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["agent_id", "ok"],
                "additionalProperties": True,
            },
        },
        "reason": {"type": "string", "description": "Failure reason token when ok is false."},
        "candidates": {"type": "array", "description": "Matching sessions returned on subagent_target_ambiguous.", "items": {"type": "object", "additionalProperties": True}},
    },
    "required": ["ok"],
    "additionalProperties": True,
}

SPAWN_SUBAGENT_SPEC = CapabilityToolSpec(
    capability_id="spawn_subagent", display_name="Create or continue a persistent working agent for independent work",
    description=(
        "Create a new persistent named working Agent (or resolve/continue an existing one via agent_id) "
        "with an optional initial task. Use agent_message for ongoing dialogue, replies, memory_only notes, "
        "or passing artifacts; use manage_subagents to list, inspect, or archive/delete sessions. "
        "Any initial task is sent asynchronously through agent_message with the same permissions and receipts—"
        "sending does not wait for a final or auto-forward it here, so request explicit reports through agent_message. "
        "A selected project is optional."
    ),
    input_schema={"type": "object", "additionalProperties": False,
        "properties": {"task": {"type": "string", "maxLength": 24000,
                                "description": "可选：创建或续接后立即异步派发的初始任务内容（不阻塞等待完成）。"},
                       "label": {"type": "string", "maxLength": 80,
                                 "description": "可选，仅新建会话（省略 agent_id）时生效：新工作会话名称，省略默认为「工作助手」；传入 agent_id 时忽略。"},
                       "inherit_context": {"type": "boolean", "default": False, "description": "仅新建：复制本次原生工具批次前的会话记忆，不复制权限或后续消息。默认空上下文；不能确认独立桌面会话或准确切点时拒绝创建。不能与 agent_id 同用为 true。"},
                       "agent_id": {"type": "string", "maxLength": 200, "description": "已有工作会话的稳定 ID 或唯一名称。只有省略才创建新会话；传入的名称查不到时直接失败（subagent_not_found），不会顺手新建。多个会话同名时只返回候选，此时改用稳定 ID。"}}},
    risk="medium", confirm="never", effects=("background_task",), visible_in=("desktop", "qq"),
    output_schema=SPAWN_SUBAGENT_OUTPUT_SCHEMA,
    spec_version="1.3.0", schema_version=4, execution_class="sync", idempotency="effectful", max_result_bytes=4096,
)

class SpawnSubagentToolHandler(BaseToolHandler):
    tool_type = "spawn_subagent"
    policy_accepted_native_tool = True

    def __init__(self, *, engine: Any, runtime: Any, conversation_ref_issuer: Any) -> None:
        self.engine = engine
        self.runtime = runtime
        self.conversation_ref_issuer = conversation_ref_issuer

    def tool_spec(self):
        return SPAWN_SUBAGENT_SPEC

    def tool_metadata(self):
        return ToolMetadata(family="execution", operation="write", risk="medium")

    def capability_status(self, **_kwargs):
        try:
            route = resolve_subagent_route(self.engine)
            native_ready = self.engine.llm.chat_supports_native_tools(execution_target=route.target)
        except Exception:
            native_ready = False
        ready = (getattr(getattr(self.engine, "memcore_manager", None), "enabled", False)
                 and self.runtime.providers.available(self.runtime.provider_name)
                 and callable(self.conversation_ref_issuer)
                 and native_ready)
        return {"offered": bool(ready)}

    def normalize_call(self, value):
        if not isinstance(value, dict) or value.get("type") != self.tool_type:
            return None
        task, label = value.get("task", ""), value.get("label", "")
        if not isinstance(task, str) or len(task) > 24000 or "\x00" in task:
            return None
        if not isinstance(label, str) or len(label) > 80 or "\x00" in label:
            return None
        agent_id = value.get("agent_id", "")
        if not isinstance(agent_id, str) or (len(agent_id) > 200 or "\x00" in agent_id):
            return None
        inherit = value.get("inherit_context", False)
        if not isinstance(inherit, bool):
            return None
        return {"type": self.tool_type, "task": task.strip(), "label": label.strip(), "agent_id": agent_id,
                **({"inherit_context": True} if inherit else {})}

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        from companion_v01.conversation.agent_messages import AgentMessageRequest, message_id_for
        normalized = self.normalize_call(call)
        if normalized is None:
            return self._failed("subagent_task_invalid")
        if not context.invocation_id:
            return self._failed("subagent_admission_context_required")
        snapshot_options = {}
        if normalized.get("inherit_context"):
            if "agent_id" in call and normalized["agent_id"]:
                return self._failed("subagent_snapshot_requires_new_agent")
            from ...memcore_integration.dispatch_snapshot import DispatchSnapshot, UnavailableSnapshot, publish_dispatch_snapshot
            snapshot = context.request_context.get("_host_dispatch_snapshot")
            if not isinstance(snapshot, DispatchSnapshot):
                return self._failed(snapshot.reason if isinstance(snapshot, UnavailableSnapshot) else "subagent_snapshot_boundary_unavailable")
            snapshot_options = {"snapshot_id": snapshot.identity,
                "initialize_snapshot": lambda agent_id, existing: publish_dispatch_snapshot(
                    self.engine.memcore_manager, agent_id=agent_id, snapshot=snapshot, existing=existing)}
        service = self.engine.agent_messages
        scope = service.context_scope(context)
        owner = HostJobOwner(context.profile_user_id, context.session_id)
        agent_id = normalized["agent_id"]
        if agent_id:
            registered = self.runtime.resolve_target(agent_id, owner=owner,
                character_pack_id=context.character_pack_id, channel=context.client_mode)
        else:
            handler = self.engine.tool_handlers.get("manage_project_workspace")
            project_service = handler.service if handler is not None else (
                self.engine._get_project_workspace_service()
                if hasattr(self.engine, "_get_project_workspace_service") else None
            )
            location = default_project_location(project_service, context)
            inherited_workspace_id = str(location.get("workspace_id") or "").strip()
            directory = str(location.get("working_directory") or "").strip()
            register_directory = directory if (inherited_workspace_id or project_service is None) else ""
            from companion_v01.jobs.agent_sessions import invocation_key
            registration_key = invocation_key(context.agent_session.agent_id if context.agent_session else "",
                "agent-register:" + context.current_user_source_id + ":" + context.invocation_id)
            registered = self.runtime.register(owner=owner, label=normalized["label"] or "工作助手",
                character_pack_id=context.character_pack_id, channel=context.client_mode,
                actor_id=scope.actor_stable_id, idempotency_key=registration_key,
                conversation_ref=scope.conversation_ref,
                working_directory=register_directory, **snapshot_options)
            if registered.get("ok") and not registered.get("duplicate") and project_service is not None:
                self._inherit_child_project_selection(
                    project_service,
                    context,
                    owner=owner,
                    agent_id=str(registered["agent_id"]),
                    actor_stable_id=scope.actor_stable_id,
                    workspace_id=inherited_workspace_id,
                    working_directory=directory,
                )
        if not registered.get("ok"):
            return self._failed(str(registered.get("reason") or "subagent_not_created"), payload=registered)
        agent_id = registered["agent_id"]
        result = registered
        if normalized["task"]:
            result = service.send(AgentMessageRequest(
                message_id=message_id_for(context.agent_session.agent_id if context.agent_session else "parent_model",
                    context.current_user_source_id + ":" + context.invocation_id, ""),
                sender="subagent" if context.agent_session else "parent_model",
                sender_id=context.agent_session.agent_id if context.agent_session else "parent_model",
                recipient="subagent", recipient_agent_id=agent_id, body=normalized["task"], scope=scope,
                turn_id=str(context.request_context.get("_host_origin_turn_id") or context.current_user_source_id)))
            payload = {**result, "agent_id": agent_id}
            if payload.get("ok") and not str(payload.get("status") or "").strip():
                payload["status"] = "accepted"
        else:
            payload = {**result, "agent_id": agent_id, "status": str(result.get("status") or "resolved")}
        ok = bool(payload.get("ok"))
        reason = str(payload.get("reason") or "").strip()
        return ToolExecutionResult(tool_type=self.tool_type,
            stream_events=[{"type": "background_job_accepted" if ok else "background_job_rejected",
                            "tool_type": self.tool_type, **result}],
            followup_context=json.dumps(payload, ensure_ascii=False),
            capability_result=CapabilityResult(
                is_error=not ok,
                status="ok" if ok else "failed",
                reason=reason if ok else (reason or "subagent_not_created"),
                content=payload,
                **({"value": payload} if ok else {}),
            ))

    def _failed(self, reason: str, hint: str = "", *, payload: dict[str, Any] | None = None) -> ToolExecutionResult:
        token = str(reason or "subagent_not_created").strip() or "subagent_not_created"
        data = dict(payload) if isinstance(payload, dict) else {"ok": False, "reason": token}
        data.setdefault("ok", False)
        data.setdefault("reason", token)
        return ToolExecutionResult(tool_type=self.tool_type,
            stream_events=[{"type": "background_job_rejected", "tool_type": self.tool_type, "status": "failed", "reason": reason}],
            followup_context=f"<tool_use_error>子任务未启动：{reason}。{hint}</tool_use_error>",
            capability_result=CapabilityResult(
                is_error=True,
                status="failed",
                reason=token,
                content=data,
            ))

    def _inherit_child_project_selection(
        self,
        project_service: Any,
        context: ToolExecutionContext,
        *,
        owner: HostJobOwner,
        agent_id: str,
        actor_stable_id: str,
        workspace_id: str,
        working_directory: str,
    ) -> None:
        """Persist the newly spawned subagent's inherited project selection.

        Mirrors workbench session creation so spawned subagents land directly in
        their inherited project group (or explicit unbound) rather than
        ``project_selection_unknown``.
        """
        request = context.request_context if isinstance(context.request_context, dict) else {}
        actor_id = str(request.get("actor_stable_id") or actor_stable_id or "").strip()
        actor_profile = str(request.get("actor_profile_user_id") or context.profile_user_id or "").strip()
        try:
            child_scope = project_service.scope_for(
                profile_user_id=context.profile_user_id,
                session_id=context.session_id,
                client_mode=context.client_mode,
                actor_stable_id=actor_id,
                actor_profile_user_id=actor_profile,
                working_agent=True,
            ).for_agent(agent_id)
        except ProjectWorkspaceError:
            return

        bound_workspace_id = ""
        bound_directory = working_directory
        if workspace_id:
            try:
                selected = project_service.select(scope=child_scope, workspace_id=workspace_id)
                bound_workspace_id = str(selected.get("workspace_id") or workspace_id).strip()
                resolved = project_service.resolve(scope=child_scope, workspace_id=bound_workspace_id)
                bound_directory = str(resolved.get("working_directory") or working_directory).strip()
            except ProjectWorkspaceError:
                # Parent character session may live in an aliased private catalog
                # while working agents use the physical catalog. Match by root if present.
                if working_directory:
                    try:
                        target = Path(working_directory).resolve()
                        listing = project_service.list(scope=child_scope)
                        for entry in listing.get("workspaces") or []:
                            entry_id = str(entry.get("workspace_id") or "").strip()
                            if not entry_id:
                                continue
                            try:
                                resolved = project_service.resolve(scope=child_scope, workspace_id=entry_id)
                            except ProjectWorkspaceError:
                                continue
                            entry_dir = str(resolved.get("working_directory") or "").strip()
                            if entry_dir and Path(entry_dir).resolve() == target:
                                project_service.select(scope=child_scope, workspace_id=entry_id)
                                bound_workspace_id = entry_id
                                bound_directory = entry_dir
                                break
                    except (OSError, ProjectWorkspaceError):
                        pass
        if bound_workspace_id:
            self.runtime.bind_project(
                agent_id,
                owner=owner,
                working_directory=bound_directory,
                project_id=bound_workspace_id,
                defer_if_busy=True,
            )
            return
        try:
            project_service.close(scope=child_scope)
        except ProjectWorkspaceError:
            return


SUBAGENT_ACTION_FIELDS = {
    "list": ((), ("cursor", "limit", "include_archived")),
    "view": (("agent_id",), ()),
    "history": (("agent_id",), ("cursor", "limit")),
    "archive": (("agent_ids",), ()),
    "restore": (("agent_ids",), ()),
    "delete": (("agent_ids",), ()),
}

MANAGE_SUBAGENTS_SPEC = CapabilityToolSpec(
    capability_id="manage_subagents", display_name="Manage working sessions",
    description=(
        "List persistent working sessions in the current conversation scope (archived hidden by default), "
        "view status/latest reply/artifacts, read paginated run history (run summaries and recent progress, "
        "not full internal tool logs), or batch archive/restore/delete. Does not read MemCore chat memory. "
        "Archive only hides sessions in the tool and Workbench; it preserves history/files and does not stop jobs "
        "or require reports to be consumed (use include_archived=true to list; IDs and unique names still resolve). "
        "Delete is separate: it removes child history only after jobs stop and reports settle, retaining project files "
        "and independently shared conclusions. In QQ, archive/restore/delete require the task initiator or verified owner."
    ),
    input_schema={"type": "object", "additionalProperties": False, "properties": {
        "action": {"type": "string", "enum": list(SUBAGENT_ACTION_FIELDS), "description": action_usage(SUBAGENT_ACTION_FIELDS)},
        "agent_id": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": 200, "description": "仅 view/history：工作会话的稳定 ID 或唯一名称。"},
        "agent_ids": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": 200}, "maxItems": 50, "description": "仅 archive/restore/delete：一批工作会话 ID 或唯一名称，最多50个。归档/恢复不删除历史或项目文件。"},
        "include_archived": {"type": "boolean", "description": "仅 list：默认 false 隐藏已归档会话，true 包含已归档。"},
        "cursor": {"type": "integer", "minimum": 0, "default": 0, "description": "仅 list/history：分页偏移量，默认 0。"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20, "description": "仅 list/history：每页返回条数（1–50），默认 20。"}},
        "required": ["action"]},
    risk="medium", confirm="never", effects=("memory_management",), visible_in=("desktop", "qq"),
    output_schema=MANAGE_SUBAGENTS_OUTPUT_SCHEMA,
    spec_version="1.3.0", schema_version=4, execution_class="sync", idempotency="effectful", max_result_bytes=65536)


class ManageSubagentsToolHandler(BaseToolHandler):
    tool_type = "manage_subagents"
    policy_accepted_native_tool = True

    def __init__(self, *, runtime, engine):
        self.runtime = runtime
        self.engine = engine

    def tool_spec(self):
        return MANAGE_SUBAGENTS_SPEC

    def tool_metadata(self):
        return ToolMetadata(family="agent_management", operation="write", risk="medium")

    def normalize_call(self, value):
        if not isinstance(value, dict) or value.get("type") != self.tool_type or self.argument_error(value):
            return None
        ids = value.get("agent_ids", [])
        if not isinstance(ids, list) or len(ids) > 50 or any(not isinstance(item, str) or not item.strip() or len(item) > 200 or "\x00" in item for item in ids):
            return None
        if value["action"] in {"archive", "restore", "delete"} and not ids:
            return None
        agent_id = str(value.get("agent_id") or "").strip()
        if len(agent_id) > 200 or "\x00" in agent_id:
            return None
        if value["action"] in {"view", "history"} and not agent_id:
            return None
        cursor, limit = value.get("cursor", 0), value.get("limit", 20)
        if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0 or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            return None
        result = {"type": self.tool_type, "action": value["action"]}
        if value["action"] in {"view", "history"}:
            result["agent_id"] = agent_id
        if value["action"] in {"archive", "restore", "delete"}:
            result["agent_ids"] = list(dict.fromkeys(ids))
        if value["action"] == "list":
            result["include_archived"] = value.get("include_archived", False)
        if value["action"] in {"list", "history"}:
            result.update(cursor=cursor, limit=limit)
        return result

    def argument_error(self, value):
        issue = action_argument_error(value, MANAGE_SUBAGENTS_SPEC, SUBAGENT_ACTION_FIELDS)
        if issue:
            return issue
        for field, targets in (("agent_id", [value.get("agent_id", "")]), ("agent_ids", value.get("agent_ids", []))):
            if any("\x00" in target for target in targets):
                return argument_issue(self.tool_type, value["action"], field, "invalid_character", "会话引用不能包含 NUL 字符。")
        return ""

    def execute(self, *, call, context):
        value = self.normalize_call(call)
        if value is None:
            result = {"ok": False, "reason": "subagent_management_request_invalid"}
        else:
            scope = dict(owner=HostJobOwner(context.profile_user_id, context.session_id),
                         character_pack_id=context.character_pack_id, channel=context.client_mode)
            targets = value.get("agent_ids", []) or ([value["agent_id"]] if value.get("agent_id") else [])
            resolved = [self.runtime.resolve_target(target, **scope) for target in targets]
            failure = next((item for item in resolved if not item.get("ok")), None)
            if failure:
                return self._result(failure)
            if value.get("agent_id"):
                value["agent_id"] = resolved[0]["agent_id"]
            if "agent_ids" in value:
                value["agent_ids"] = list(dict.fromkeys(item["agent_id"] for item in resolved))
            if value["action"] == "list":
                result = self.runtime.store.list_subagents(cursor=value["cursor"], limit=value["limit"],
                    include_archived=value["include_archived"], **scope)
            elif value["action"] == "view":
                result = self.runtime.session(value["agent_id"], **scope)
            elif value["action"] == "history":
                result = self.runtime.history(value["agent_id"], cursor=value["cursor"],
                                              limit=value["limit"], **scope)
            else:
                operation = self.runtime.delete if value["action"] == "delete" else self.runtime.set_archived
                options = {} if value["action"] == "delete" else {"archived": value["action"] == "archive"}
                rows = [{"agent_id": agent, **operation(agent, **scope, **options,
                    actor_id=str(context.request_context.get("actor_stable_id") or ""),
                    operator=is_subagent_operator(self.engine, channel=context.client_mode,
                        actor_id=str(context.request_context.get("actor_stable_id") or "")))}
                    for agent in value["agent_ids"]]
                result = {"ok": all(row.get("ok") for row in rows), "results": rows}
        return self._result(result)

    def _result(self, payload: dict[str, Any]) -> ToolExecutionResult:
        ok = bool(payload.get("ok"))
        reason = str(payload.get("reason") or "").strip()
        if not ok and not reason and isinstance(payload.get("results"), list):
            for row in payload["results"]:
                if isinstance(row, dict) and not row.get("ok") and row.get("reason"):
                    reason = str(row.get("reason") or "").strip()
                    break
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=json.dumps(payload, ensure_ascii=False),
            capability_result=CapabilityResult(
                is_error=not ok,
                status="ok" if ok else "failed",
                reason="" if ok else (reason or "subagent_management_failed"),
                content=payload,
                **({"value": payload} if ok else {}),
            ),
        )
