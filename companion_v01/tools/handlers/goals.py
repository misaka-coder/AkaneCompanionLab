"""Bind durable goal operations to the actual calling Agent, not model coordinates."""

from __future__ import annotations

import json
from typing import Any, Callable
from capcore import CapabilityResult

from companion_v01.channels.qq.identity import resolve_qq_actor_relation
from ..contracts import BaseToolHandler, ToolExecutionContext, operation_tool_result
from ..definitions.goals import GOAL_TOOL_SPEC, GOAL_ACTION_FIELDS, GOAL_INITIAL_FIELDS
from ..protocol.action_arguments import action_argument_error, argument_issue
from ..protocol.references import object_reference, resolve_object_reference


class ManageGoalToolHandler(BaseToolHandler):
    tool_type = "manage_goal"

    def __init__(self, *, service: Any, owner_qq_provider: Callable[[], str] = lambda: "", continuation=None,
                 reference_store=None):
        self.service = service
        self.owner_qq_provider = owner_qq_provider
        self.continuation = continuation
        self.reference_store = reference_store

    def tool_spec(self):
        return GOAL_TOOL_SPEC

    def normalize_call(self, value):
        if not isinstance(value, dict) or value.get("type") != self.tool_type or self.argument_error(value):
            return None
        return {**value, "action": value.get("action", "get")}

    def argument_error(self, value):
        issue = action_argument_error(value, GOAL_TOOL_SPEC, GOAL_ACTION_FIELDS)
        if issue:
            return issue
        action, changes = value.get("action", "get"), value.get("changes", {})
        if action == "create":
            invalid = sorted(changes.keys() - GOAL_INITIAL_FIELDS)
            if invalid:
                return argument_issue(self.tool_type, action, "changes." + invalid[0], "field_not_applicable",
                    "create 的 changes 仅接受 completion_criteria、progress、next_step、checklist；objective 用顶层参数，初始状态固定 active。")
        states = {"pause": "paused", "resume": "active", "complete": "complete", "cancel": "cancelled"}
        if action in states and "status" in changes and changes["status"] != states[action]:
            return argument_issue(self.tool_type, action, "changes.status", "conflicting_status",
                                  f"{action} 的状态固定为 {states[action]}；省略 changes.status 或提供同一状态。")
        return ""

    def _can_mutate(self, context: ToolExecutionContext) -> bool:
        mode = str(getattr(context.client_mode, "value", context.client_mode) or "")
        request = context.request_context
        # A conflicting QQ marker is never interpreted as a desktop owner grant.
        if mode == "qq_text" or isinstance(request.get("qq_delivery_context"), dict):
            return resolve_qq_actor_relation(client_mode=mode,
                actor_stable_id=request.get("actor_stable_id"), master_qq=self.owner_qq_provider()) == "owner"
        return mode == "desktop_pet"

    def execute(self, *, call, context):
        call = self.normalize_call(call)
        if call is None:
            return self._result({"ok": False, "status": "invalid", "reason": "goal_arguments_invalid"})
        if self.service is None:
            return self._result({"ok": False, "status": "unavailable", "reason": "goal_service_unavailable"})
        coordinates = context.memory_coordinates
        if not coordinates["profile_user_id"] or not coordinates["session_id"]:
            return self._result({"ok": False, "status": "invalid", "reason": "goal_scope_required"})
        action = call["action"]
        if action not in {"get", "list"} and not self._can_mutate(context):
            return self._result({"ok": False, "status": "blocked", "reason": "goal_owner_required"})
        if context.cancel_requested is not None and context.cancel_requested():
            return self._result({"ok": False, "status": "cancelled", "reason": "goal_operation_cancelled"})
        if call.get("goal_id"):
            try:
                call["goal_id"] = resolve_object_reference(self.reference_store, kind="goal",
                    reference=call["goal_id"], coordinates=coordinates)
            except ValueError as exc:
                return self._result({"ok": False, "status": "invalid", "reason": str(exc),
                    "guidance": "使用 manage_goal get（当前目标）或 list 重新取得目标引用。"})
        try:
            if action == "get":
                goal = (self.service.get(call["goal_id"], **coordinates) if call.get("goal_id")
                        else self.service.get_current(**coordinates))
                payload = {"ok": True, "status": "found" if goal else "empty", "goal": goal}
            elif action == "list":
                limit, offset = call.get("limit", 20), call.get("offset", 0)
                goals = self.service.list_goals(limit=limit, offset=offset, **coordinates)
                summaries = [{key: goal[key] for key in ("goal_id", "revision", "status", "updated_at")}
                             | {"objective_preview": goal["objective"][:240]} for goal in goals]
                payload = {"ok": True, "status": "listed", "goals": summaries,
                           "offset": offset, "next_offset": offset + len(goals) if len(goals) == limit else None}
            elif action == "create":
                payload = self.service.create(objective=call["objective"], **call.get("changes", {}),
                    timestamp=context.now_ts, **coordinates)
            else:
                states = {"pause": "paused", "resume": "active", "complete": "complete", "cancel": "cancelled"}
                changes = dict(call.get("changes", {}))
                if action != "update":
                    changes["status"] = states[action]
                payload = self.service.update(call["goal_id"], call["expected_revision"],
                    changes=changes, timestamp=context.now_ts, **coordinates)
        except ValueError:
            # Domain validation errors are safe fixed reasons, not raw exception
            # text; unexpected implementation/storage errors remain visible to
            # the common tool execution error owner instead of fake empty state.
            payload = {"ok": False, "status": "invalid", "reason": "goal_arguments_invalid"}
        if self.continuation is not None:
            goal = payload.get("goal")
            if payload.get("ok") and action not in {"get", "list"} and isinstance(goal, dict):
                if goal["status"] == "active":
                    payload["execution"] = self.continuation.arm(context=context, goal=goal)
                else:
                    self.continuation.disarm(reason="goal_" + goal["status"], **coordinates)
            payload.setdefault("execution", self.continuation.execution_state(**coordinates))
        if context.result_consumer in {"model", "program"}:
            return self._model_result(payload, coordinates=coordinates, action=action,
                program=context.result_consumer == "program")
        return self._result(payload)

    def _model_result(self, payload, *, coordinates, action, program=False):
        payload = dict(payload)
        # Scope is host-only. No paths or inherited parent identities in model
        # receipts; the goal itself never grants execution privileges.
        for key in ("goal", "current_goal"):
            if isinstance(payload.get(key), dict):
                goal = self._model_goal(payload[key], coordinates)
                payload[key] = (goal if action == "get" or program else
                                {field: goal[field] for field in ("goal_id", "revision", "status")})
        if isinstance(payload.get("goals"), list):
            payload["goals"] = [self._model_goal(goal, coordinates) for goal in payload["goals"]]
        if isinstance(payload.get("execution"), dict):
            payload["execution"] = dict(payload["execution"])
            if payload["execution"].get("goal_id"):
                payload["execution"]["goal_id"] = object_reference(self.reference_store, kind="goal",
                    identifier=payload["execution"]["goal_id"], coordinates=coordinates)
        if payload.get("status") == "revision_conflict":
            payload["guidance"] = "先用 manage_goal get 读取该目标，再按最新 revision 判断是否修改。"
        # Keep the legacy availability alias for programmatic consumers only.
        if program:
            payload["auto_continue_available"] = bool((payload.get("execution") or {}).get("available"))
        else:
            payload.pop("auto_continue_available", None)
        payload["followup_context"] = json.dumps(payload, ensure_ascii=False)
        return self._operation_result(payload)

    def _result(self, payload):
        payload = dict(payload)
        for key in ("goal", "current_goal"):
            if isinstance(payload.get(key), dict):
                payload[key] = self._public_goal(payload[key])
        if isinstance(payload.get("goals"), list):
            payload["goals"] = [self._public_goal(goal) for goal in payload["goals"]]
        payload["auto_continue_available"] = bool((payload.get("execution") or {}).get("available"))
        payload["followup_context"] = json.dumps(payload, ensure_ascii=False)
        return self._operation_result(payload)

    def _operation_result(self, payload):
        result = operation_tool_result(tool_type=self.tool_type, operation_result=payload)
        data = {key: value for key, value in payload.items() if key != "followup_context"}
        ok = data.get("ok") is True
        result.capability_result = CapabilityResult(is_error=not ok,
            status="ok" if ok else str(data.get("status") or "failed"),
            reason=str(data.get("reason") or ""), content=data,
            **({"value": data} if ok else {}))
        return result

    def _model_goal(self, goal, coordinates):
        public = self._public_goal(goal)
        public["goal_id"] = object_reference(self.reference_store, kind="goal",
            identifier=public["goal_id"], coordinates=coordinates)
        return public

    @staticmethod
    def _public_goal(goal):
        return {key: value for key, value in goal.items()
                if key not in {"profile_user_id", "session_id", "character_pack_id"}}
