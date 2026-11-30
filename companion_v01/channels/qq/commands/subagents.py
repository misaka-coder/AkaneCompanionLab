"""QQ commands for direct conversation with one persistent child agent.

These entries are channel adapters only: they resolve a real QQ target, admit
the message through the shared child input mailbox, and return a local receipt.
They never pretend a child is a service persona and never re-run the main model
to relay an answer.
"""

from __future__ import annotations

import re
from typing import Any

from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
from companion_v01.jobs.contracts import HostJobOwner

SUBAGENT_COMMAND = "子代理"
SUBAGENT_USAGE = "/子代理 [列表|新建 <名称> [正文]|<名称或ID> <正文>|切换 <名称或ID>|当前|退出|状态|查看|项目|停止|删除]"

_ACTIONS = ("列表", "新建", "切换", "当前", "退出", "状态", "查看", "项目", "停止", "删除")
_PAGE = re.compile(r"[1-9]\d*")


def parse_subagent_command_args(args: str) -> dict[str, Any] | None:
    """Deterministic local grammar: an invalid command never reaches a model."""

    words = str(args or "").strip().split(None, 1)
    if not words:
        return {"action": "list", "cursor": 0}
    head, rest = words[0], (words[1].strip() if len(words) > 1 else "")
    if head in {"当前", "退出"}:
        return {"action": "current" if head == "当前" else "exit"} if not rest else None
    if head == "切换":
        return {"action": "switch", "target": rest} if rest else None
    if head == "列表":
        if rest and not _PAGE.fullmatch(rest):
            return None
        return {"action": "list", "cursor": int(rest) if rest else 0}
    if head == "新建":
        parts = rest.split(None, 1)
        if not parts:
            return None
        return {"action": "create", "label": parts[0][:80], "text": parts[1].strip() if len(parts) == 2 else ""}
    if head in {"状态", "停止", "删除"}:
        if not rest:
            return None
        return {"action": {"状态": "status", "停止": "stop", "删除": "delete"}[head], "target": rest}
    if head == "查看":
        parts = rest.split()
        if not parts or len(parts) > 2:
            return None
        if len(parts) == 2 and not _PAGE.fullmatch(parts[1]):
            return None
        cursor = int(parts[1]) if len(parts) == 2 else 0
        return {"action": "history", "target": parts[0], "cursor": cursor}
    if head == "项目":
        parts = rest.split()
        if not parts or len(parts) > 2:
            return None
        return {"action": "project", "target": parts[0], "project_id": parts[1] if len(parts) == 2 else ""}
    target, body = head, rest
    if not body.strip():
        return None
    return {"action": "talk", "target": target, "text": body.strip()}


def describe_subagent_for_qq(item: dict[str, Any], *, project: str = "") -> str:
    label = str(item.get("label") or "").strip() or "(未命名)"
    status = str(item.get("status") or "")
    control = str(item.get("control_state") or "")
    agent_id = str(item.get("agent_id") or "")
    project_suffix = f" · 项目 {project}" if project else ""
    state = {"idle": "空闲", "queued": "排队中", "running": "处理中", "paused": "已暂停",
             "succeeded": "已完成", "failed": "未完成", "cancelled": "已停止", "deleting": "删除中"}.get(status, status)
    if control == "paused":
        state = "已暂停"
    return f"{label if label != '(未命名)' else agent_id} · {state}{project_suffix}"


def subagent_usage_reply() -> str:
    return (
        "用法：\n"
        "/子代理 列表 — 当前可访问的子代理\n"
        "/子代理 新建 <名称> [正文] — 先建好，或同时发送第一条消息\n"
        "/子代理 <名称或ID> <正文> — 直接与子代理对话\n"
        "/子代理 切换 <名称或ID> — 后续普通消息持续发给它\n"
        "/子代理 当前 / 退出 — 查看当前对象，或恢复主角色对话\n"
        "/子代理 状态 <名称或ID> — 当前任务与最近过程\n"
        "/子代理 查看 <名称或ID> [游标] — 公开对话与交付记录\n"
        "/子代理 项目 <名称或ID> [项目ID] — 查看或重新绑定项目\n"
        "/子代理 停止 <名称或ID> — 停止当前运行\n"
        "/子代理 删除 <名称或ID> — 删除子会话（保留工程文件）"
    )


class QQSubagentCommands:
    """One Bot's QQ view over the shared child runtime."""

    def __init__(self, *, engine: Any, preferences, master_qq: str = "", log_event=None) -> None:
        self.engine = engine
        self.preferences = preferences
        self.master_qq = str(master_qq or "")
        self.log_event = log_event or (lambda *_args, **_kwargs: None)

    # -- entry -------------------------------------------------------------
    def handle(self, *, context: Any, payload: dict[str, Any],
               conversation_ref_issuer: Any = None) -> dict[str, Any]:
        action = str(payload.get("action") or "list")
        if context.is_group and action in {"switch", "exit"} and not self._operator(context):
            return self._result(False, "forbidden", "只有主人可以切换或退出本群的子代理对话对象；查看仍对所有人开放。")
        scope = self._scope(context)
        if action == "exit":
            return self._selection(None, scope, payload, context)
        runtime = getattr(self.engine, "host_subagent_jobs", None)
        if runtime is None or getattr(runtime, "providers", None) is None:
            return self._result(False, "unavailable", "子代理功能当前不可用。")
        try:
            match action:
                case "switch" | "current" | "exit":
                    return self._selection(runtime, scope, payload, context)
                case "list":
                    return self._list(runtime, scope, payload, context)
                case "create":
                    return self._create(runtime, scope, payload, context, conversation_ref_issuer)
                case "talk":
                    return self._talk(runtime, scope, payload, context, conversation_ref_issuer)
                case "status":
                    return self._status(runtime, scope, payload, context)
                case "history":
                    return self._history(runtime, scope, payload, context)
                case "project":
                    return self._project(runtime, scope, payload, context)
                case "stop":
                    return self._stop(runtime, scope, payload, context)
                case "delete":
                    return self._delete(runtime, scope, payload, context)
        except Exception as exc:
            self.log_event("qq_subagent_command_failed", session_id=context.session_id,
                           profile_user_id=context.profile_user_id, action=action,
                           reason=type(exc).__name__)
            return self._result(False, "failed", f"子代理指令没有完成（{type(exc).__name__}）。")
        return self._result(False, "invalid", subagent_usage_reply())

    # -- actions -----------------------------------------------------------
    def _list(self, runtime, scope, payload, context) -> dict[str, Any]:
        listed = runtime.store.list_subagents(cursor=int(payload.get("cursor") or 0), limit=10, **scope)
        agents = list(listed.get("agents") or [])
        if not agents:
            return self._result(True, "empty", "当前还没有可访问的子代理。发送 /子代理 新建 <名称> 即可先建好。")
        lines = ["子代理："]
        for item in agents:
            lines.append(describe_subagent_for_qq(item))
        lines.append("持续对话：/子代理 切换 <名称>")
        if listed.get("next_cursor"):
            lines.append(f"下一页：/子代理 列表 {listed['next_cursor']}")
        return self._result(True, "listed", "\n".join(lines))

    def _create(self, runtime, scope, payload, context, issuer) -> dict[str, Any]:
        project = self._selected_project(context)
        registered = runtime.register(**scope, label=payload["label"], actor_id=self._actor(context),
            idempotency_key=f"qq-subagent-register:{self._source_id(context)}",
            conversation_ref=self._reference(context, issuer),
            working_directory=str(project["working_directory"]) if project else "")
        if not registered.get("ok"):
            return self._result(False, registered.get("reason", "subagent_not_created"), "子代理没有创建成功，请稍后再试。")
        if not payload["text"]:
            return self._result(True, "registered", f"已创建 {payload['label']}，尚未开始任务。\n"
                f"/子代理 切换 {payload['label']} 可开始持续对话。项目可按需绑定。", agent_id=registered["agent_id"])
        admitted = self._send(registered["agent_id"], payload, context, issuer,
            message_id=f"qq-create:{self._source_id(context)}")
        if not admitted.get("ok"):
            return self._result(False, str(admitted.get("reason") or "subagent_not_started"),
                                f"会话已创建，但第一条消息未受理：{admitted.get('reason') or '未知原因'}。",
                                agent_id=registered["agent_id"])
        agent_id = str(admitted.get("agent_id") or "")
        return self._result(True, str(admitted.get("status") or "accepted"),
                            f"已创建 {payload['label']}，第一条消息已受理。\n"
                            f"/子代理 切换 {payload['label']} 可继续对话。",
                            agent_id=agent_id, job_id=str(admitted.get("job_id") or ""))

    def _talk(self, runtime, scope, payload, context, issuer) -> dict[str, Any]:
        resolved = self._resolve_target(runtime, scope, payload["target"])
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"])
        agent_id = resolved["agent_id"]
        stored = runtime.store.subagent_record(agent_id, **scope)
        admitted = self._send(agent_id, payload, context, issuer,
            message_id=f"qq-talk:{self._source_id(context)}")
        if not admitted.get("ok"):
            return self._result(False, str(admitted.get("reason") or "subagent_message_not_admitted"),
                                f"消息没有送达子代理：{admitted.get('reason') or '未知原因'}。")
        status = str(admitted.get("status") or "accepted")
        note = "已追加到当前运行，下一次请求前会读入。" if status == "steered" else "已受理，答复会在完成后单独发送。"
        return self._result(True, status, f"发给 {self._name(stored, agent_id)}：{note}",
                            agent_id=agent_id, job_id=str(admitted.get("job_id") or ""))

    def _status(self, runtime, scope, payload, context) -> dict[str, Any]:
        resolved = self._resolve_target(runtime, scope, payload["target"])
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"])
        view = runtime.session(resolved["agent_id"], **scope)
        if not view.get("ok"):
            return self._result(False, str(view.get("reason") or "subagent_not_found"), "找不到这个子代理。")
        lines = [
            "状态：" + describe_subagent_for_qq(view),
            f"项目：{view['project'].get('working_directory') or '未绑定'}",
        ]
        if view.get("pending_inputs"):
            lines.append("未读输入：")
            lines.extend(f"- {item.get('message_id') or '(无 ID)'}: {item.get('task')}" for item in view["pending_inputs"])
        progress = list(view.get("progress") or [])[-6:]
        if progress:
            lines.append("最近过程：")
            for event in progress:
                lines.append("- " + _describe_progress(event))
        reply = view.get("reply") or {}
        if reply.get("text"):
            lines.append("最近答复：" + str(reply["text"])[:800])
        delivery = (view.get("completion") or {}).get("delivery") or {}
        if delivery:
            lines.append(f"交付回执：{delivery.get('status') or '-'} / {delivery.get('delivery_status') or '-'}")
        return self._result(True, "shown", "\n".join(lines))

    def _history(self, runtime, scope, payload, context) -> dict[str, Any]:
        resolved = self._resolve_target(runtime, scope, payload["target"])
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"])
        history = runtime.history(resolved["agent_id"], cursor=int(payload.get("cursor") or 0),
                                  limit=5, **scope)
        if not history.get("ok"):
            return self._result(False, str(history.get("reason") or "subagent_not_found"), "找不到这个子代理。")
        entries = list(history.get("entries") or [])
        if not entries:
            return self._result(True, "empty", "这个子代理还没有公开记录。")
        lines = [f"公开记录（共 {history.get('total')} 条）："]
        for entry in entries:
            lines.append(f"— 运行 {entry.get('status')} · {entry.get('origin')}")
            task = str(entry.get("task") or "").strip()
            if task:
                lines.append("指令：" + task[:300])
            for item in entry.get("inputs", []):
                message = item.get("message") or {}
                lines.append(f"补充输入（{message.get('sender_kind') or 'host'}）：" + str(item["task"])[:300])
            answer = str(entry.get("answer") or "").strip()
            if answer:
                lines.append("答复：" + answer[:1200])
            if entry.get("reason"):
                lines.append("结束原因：" + str(entry["reason"])[:200])
            for event in list(entry.get("progress") or [])[-3:]:
                lines.append("过程：" + _describe_progress(event))
            if entry.get("artifacts"):
                lines.append("材料：" + ", ".join(str(item.get("handle") or "") for item in entry["artifacts"])[:300])
        if history.get("next_cursor") is not None:
            lines.append(f"下一页：/子代理 查看 {payload['target']} {history['next_cursor']}")
        return self._result(True, "shown", "\n".join(lines))

    def _project(self, runtime, scope, payload, context) -> dict[str, Any]:
        resolved = self._resolve_target(runtime, scope, payload["target"])
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"])
        agent_id = resolved["agent_id"]
        binding = runtime.store.rebind_subagent_project_state(agent_id, owner=scope["owner"])
        project_id = str(payload.get("project_id") or "").strip()
        if not project_id:
            current = binding.get("working_directory") or "未绑定"
            project_line = f"项目：{current}"
            if binding.get("project_id"):
                project_line += f"（ID：{binding['project_id']}）"
            return self._result(True, "shown", project_line + "\n重新绑定：/子代理 项目 <名称或ID> <项目ID>")
        access = runtime.management_access(agent_id, **scope, actor_id=self._actor(context), operator=self._operator(context))
        if not access.get("ok"):
            return self._result(False, access["reason"], "只有主人或当前任务发起者可以更换项目。")
        service = self._project_service()
        if service is None:
            return self._result(False, "project_service_unavailable", "项目服务当前不可用。")
        try:
            record = service.resolve(scope=self._project_scope(context), workspace_id=project_id)
        except Exception as exc:
            return self._result(False, "workspace_not_found", f"没有这个已登记项目（{getattr(exc, 'reason', '') or type(exc).__name__}）。")
        working_directory = str(record.get("working_directory") or "")
        if not working_directory:
            return self._result(False, "workspace_unavailable", "这个项目当前不可用。")
        rebound = runtime.bind_project(agent_id, owner=scope["owner"],
                                                        working_directory=working_directory,
                                                        project_id=str(record.get("workspace_id") or project_id))
        if not rebound.get("ok"):
            return self._result(False, str(rebound.get("reason") or "subagent_project_not_bound"),
                                "子代理正在运行，结束后才能更换项目。")
        service.select(scope=self._project_scope(context).for_agent(agent_id), workspace_id=record["workspace_id"])
        return self._result(True, "bound", f"已绑定项目：{record.get('display_name') or project_id}")

    def _stop(self, runtime, scope, payload, context) -> dict[str, Any]:
        resolved = self._resolve_target(runtime, scope, payload["target"])
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"])
        record = runtime.store.subagent_record(resolved["agent_id"], **scope)
        if not record:
            return self._result(False, "subagent_not_found", "找不到这个子代理。")
        job = record["job"]
        head = runtime.store.subagent_run_head(job.job_id)
        if head is not None:
            job = head
        from companion_v01.agent.controls.coordinator import may_control_actor_task
        if not may_control_actor_task(str(job.payload.get("execution_context", {}).get("actor_stable_id") or ""),
                self._actor(context), operator=self._operator(context)):
            return self._result(False, "subagent_control_not_authorized", "只有主人或任务发起者可以停止这轮任务。")
        if job.status not in {"queued", "running", "paused"}:
            return self._result(True, "not_running", f"{self._name(record, resolved['agent_id'])} 当前没有在运行。")
        stopped = runtime.control(job.job_id, owner=scope["owner"], action="stop")
        if not stopped.get("ok"):
            return self._result(False, str(stopped.get("reason") or "subagent_stop_failed"),
                                f"停止没有生效：{stopped.get('reason') or '未知原因'}。")
        status = str(stopped.get("status") or "stopping")
        note = "已取消尚未开始的运行；历史和文件会保留。" if status == "cancelled" else (
            "已请求停止该子代理；历史和文件会保留。")
        return self._result(True, status, note)

    def _delete(self, runtime, scope, payload, context) -> dict[str, Any]:
        resolved = self._resolve_target(runtime, scope, payload["target"])
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"])
        deleted = runtime.delete(resolved["agent_id"], **scope, actor_id=self._actor(context), operator=self._operator(context))
        if not deleted.get("ok"):
            reason = str(deleted.get("reason") or "subagent_delete_failed")
            hints = {
                "subagent_stop_before_delete": "先停止这个子代理，再删除。",
                "subagent_report_not_consumed": "这次答复还没有交到接收方，暂停删除。",
                "subagent_memory_work_stopping": "后台记忆还在收尾，请稍后再试。",
                "subagent_memory_delete_failed": "记忆删除没有完成，记录仍然保留，可以重试。",
            }
            return self._result(False, reason, hints.get(reason, f"删除没有完成：{reason}。"))
        return self._result(True, "deleted", "已删除这个子会话；工程文件、已发报告和独立分享的记忆保留。")

    # -- helpers -----------------------------------------------------------
    def _scope(self, context) -> dict[str, Any]:
        return {
            "owner": HostJobOwner(context.profile_user_id, context.session_id),
            "character_pack_id": str(getattr(context, "character_pack_id", "") or ""),
            "channel": "qq_text",
        }

    def _operator(self, context):
        return bool(self.master_qq) and self.master_qq == str(context.user_id)

    def _selection_scope(self, context):
        return dict(profile_user_id=context.profile_user_id, session_id=context.session_id,
                    character_pack_id=context.character_pack_id)

    def selected_agent(self, context):
        return self.preferences.selected_subagent(**self._selection_scope(context))

    def _selection(self, runtime, scope, payload, context):
        action = payload["action"]
        if action == "exit":
            if not self.preferences.select_subagent("", **self._selection_scope(context)):
                return self._result(False, "subagent_selection_save_failed", "退出没有保存成功，请重试。")
            prefix = "本群" if context.is_group else "本会话"
            return self._result(True, "exited", f"{prefix}已恢复与当前主角色对话；子代理任务和历史保留。")
        target = payload.get("target") if action == "switch" else self.selected_agent(context)
        if not target:
            return self._result(True, "main", "当前与主角色对话。")
        resolved = self._resolve_target(runtime, scope, target)
        if resolved.get("error"):
            return self._result(False, resolved["error"], resolved["message"] + " 可用 /子代理 退出 恢复主角色对话。")
        agent_id = resolved["agent_id"]
        if action == "switch" and not self.preferences.select_subagent(agent_id, **self._selection_scope(context)):
            return self._result(False, "subagent_selection_save_failed", "切换没有保存成功，请重试。")
        record = runtime.store.subagent_record(agent_id, **scope)
        audience = "本群所有人的普通 @ 消息发给它；主角色群主动观察暂停。" if context.is_group else "后续普通消息发给它。"
        return self._result(True, "selected", f"当前对象：{self._name(record, agent_id)}。\n"
            f"{audience}/子代理 退出 可恢复主角色对话。", agent_id=agent_id)

    @staticmethod
    def _actor(context) -> str:
        user_id = int(getattr(context, "user_id", 0) or 0)
        return f"qq:{user_id}" if user_id else ""

    @staticmethod
    def _source_id(context) -> str:
        return str(getattr(context, "source_message_id", "") or "") or (
            f"qq-command:{context.session_id}:{context.user_id}")

    def _reply_delivery(self, context) -> dict[str, Any]:
        return {"channel": "qq", "context": context.to_delivery_context()}

    def _reference(self, context, issuer) -> str:
        if not callable(issuer):
            return ""
        try:
            return str(issuer(
                profile_user_id=context.profile_user_id,
                session_id=context.session_id,
                character_pack_id=context.character_pack_id,
                user_id=int(getattr(context, "user_id", 0) or 0),
                group_id=int(getattr(context, "group_id", 0) or 0),
                actor_stable_id=self._actor(context) if getattr(context, "is_group", False) else "",
                actor_profile_user_id=str(getattr(context, "actor_profile_user_id", "") or ""),
            ) or "")
        except Exception:
            return ""

    def _resolve_target(self, runtime, scope, target: str) -> dict[str, Any]:
        resolved = runtime.resolve_target(target, **scope)
        if resolved.get("ok"):
            return {"agent_id": resolved["agent_id"]}
        candidates = resolved.get("candidates") or []
        message = "找不到这个子代理；发送 /子代理 列表 查看。"
        if candidates:
            message = "有多个同名会话，请使用 ID：\n" + "\n".join(
                f"- {item['label']} · {item['agent_id']}" for item in candidates)
        return {"error": resolved["reason"], "message": message}

    def _selected_project(self, context) -> dict[str, Any] | None:
        service = self._project_service()
        if service is None:
            return None
        try:
            return service.current(scope=self._project_scope(context))
        except Exception:
            return None

    def _project_service(self):
        handler = getattr(self.engine, "tool_handlers", {}).get("manage_project_workspace")
        return getattr(handler, "service", None) if handler is not None else None

    def _project_scope(self, context):
        service = self._project_service()
        if service is None:
            return None
        return service.scope_for(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            client_mode="qq_text",
            actor_stable_id=self._actor(context),
            actor_profile_user_id=str(getattr(context, "actor_profile_user_id", "") or ""),
        )

    def _send(self, agent_id, payload, context, issuer, *, message_id):
        """Human input uses the same admission authority as explicit Agent mail."""
        try:
            parent_target = self.engine.llm.resolve_turn_execution_target(
                has_real_images=False, chat_model_override=str(context.chat_model_override or ""))
        except Exception:
            return {"ok": False, "reason": "subagent_model_route_unavailable"}
        actor_profile = str(getattr(context, "actor_profile_user_id", "") or "")
        scope = AgentMessageScope(profile_user_id=context.profile_user_id, session_id=context.session_id,
            character_pack_id=context.character_pack_id, channel="qq_text", actor_stable_id=self._actor(context),
            actor_profile_user_id=actor_profile, authorization_profile_user_id=actor_profile,
            parent_target=parent_target, conversation_ref=self._reference(context, issuer))
        return self.engine.agent_messages.send(AgentMessageRequest(message_id=message_id,
            sender="human", sender_id=self._actor(context), recipient="subagent", recipient_agent_id=agent_id,
            body=payload["text"], scope=scope, reply_delivery=self._reply_delivery(context),
            artifacts=tuple(payload.get("artifacts") or ()), input_record=dict(payload.get("input_record") or {})))

    @staticmethod
    def _name(record: dict[str, Any] | None, agent_id: str) -> str:
        label = str(((record or {}).get("job").payload or {}).get("label") or "").strip() if record else ""
        return label or agent_id

    @staticmethod
    def _result(ok: bool, status: str, reply: str, **details: Any) -> dict[str, Any]:
        return {"ok": bool(ok), "status": str(status), "reply": str(reply), **details}


def _describe_progress(event: dict[str, Any]) -> str:
    kind = str(event.get("type") or "")
    if kind == "progress":
        return "文字：" + str(event.get("text") or "")[:200]
    if kind == "tool_started":
        return "工具开始：" + str(event.get("tool") or "")
    if kind == "tool_finished":
        return f"工具返回：{event.get('tool') or ''}（{event.get('status') or ''}）"
    if kind == "background_completed":
        return "后台任务完成：" + str(event.get("task_id") or "")
    if kind == "input":
        return f"收到消息：{event.get('source') or ''}"
    if kind == "reply":
        return "最终答复：" + str(event.get("text") or "")[:200]
    return kind or "事件"


__all__ = ["QQSubagentCommands", "parse_subagent_command_args", "subagent_usage_reply", "SUBAGENT_USAGE"]
