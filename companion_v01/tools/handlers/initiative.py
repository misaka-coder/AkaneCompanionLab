"""Tool handler for reading and writing my own initiative rules."""

from __future__ import annotations

import json
import re
from typing import Any

from ..contracts import (
    BaseToolHandler,
    ToolExecutionContext,
    ToolExecutionResult,
    ToolFollowupEnvelope,
    operation_tool_result,
)
from companion_v01.initiative.rules import InitiativeRuleError, channel_for_client
from ..protocol.references import object_reference, resolve_object_reference


class InitiativeRuleToolHandler(BaseToolHandler):
    tool_type = "initiative_rule"

    def __init__(self, *, service: Any, reference_store=None) -> None:
        self.service = service
        self.reference_store = reference_store
        self.engine = None
        self.activities = None

    def bind_activities(self, *, engine, activities):
        self.engine, self.activities = engine, activities
        self.service.targets = activities.targets

    def tool_spec(self):
        from ..definitions.initiative import build_initiative_rule_spec
        return build_initiative_rule_spec(self.service.targets)

    def _activity_owner(self, context):
        from ...agent.subagents.policy import is_subagent_operator
        return (self.engine is not None and context.profile_user_id == context.session_id == "master"
            and is_subagent_operator(self.engine, channel=context.client_mode,
                                     actor_id=context.request_context.get("actor_stable_id", "")))

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or value.get("type") != self.tool_type:
            return None
        return {
            "type": self.tool_type,
            **{
                key: value[key]
                for key in (
                    "action",
                    "trigger",
                    "reason",
                    "intent",
                    "persistence",
                    "rule_id",
                    "note",
                    "expires_in_minutes",
                    "offset",
                    "target",
                    "execution",
                    "goal_id",
                )
                if key in value
            },
        }

    @staticmethod
    def _wake_context(context: ToolExecutionContext) -> dict[str, Any]:
        request = context.request_context
        result = {key: str(request.get(key) or "") for key in (
            "actor_stable_id", "actor_profile_user_id", "authorization_profile_user_id")}
        result["conversation_ref"] = str(request.get("_memory_desktop_ref") or request.get("_memory_qq_ref") or "")
        if context.agent_session is not None:
            result.update(agent_id=context.agent_session.agent_id,
                parent_coordinates=context.agent_session.parent_coordinates,
                conversation_ref=context.agent_session.conversation_ref)
        return result

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        try:
            if not context.profile_user_id or not context.session_id:
                raise InitiativeRuleError("initiative_scope_required")
            channel = channel_for_client(context.client_mode, session_id=context.session_id)
            if not channel:
                raise InitiativeRuleError("initiative_private_only")
            action = str(call.get("action") or "").strip().lower()
            if action in {"update", "remove", "decide"} and call.get("rule_id"):
                try:
                    rule_id = self._resolve_rule_reference(str(call["rule_id"]).strip(), context)
                except ValueError as exc:
                    return self._error(str(exc), detail="使用 initiative_rule list 或 status 重新取得规则引用。")
                call = {**call, "rule_id": rule_id}
            if action in {"add", "update"} and call.get("goal_id"):
                try:
                    goal_id = resolve_object_reference(self.reference_store, kind="goal",
                        reference=call["goal_id"], coordinates=context.memory_coordinates)
                except ValueError as exc:
                    return self._error(str(exc), detail="使用 manage_goal get 或 list 重新取得目标引用。")
                call = {**call, "goal_id": goal_id}
            scope = {
                **context.memory_coordinates,
                "channel": channel,
            }
            moment = int(context.now_ts or 0) or None
            selected_target = call.get("target", "chat")
            old = None
            if action in {"update", "remove"} and call.get("rule_id"):
                old = self.service.store.get_initiative_rule(**scope, rule_id=call["rule_id"])
                if "target" not in call and old:
                    selected_target = old["target"]
            activity_action = selected_target != "chat" or bool(old and old["target"] != "chat")
            if activity_action or action == "run":
                if self.activities is None:
                    raise InitiativeRuleError("initiative_activity_unavailable")
                if channel != "qq_private" or not self._activity_owner(context):
                    raise InitiativeRuleError("activity_owner_required")
            if action == "run":
                target, options = self.service.targets.normalize_execution(selected_target, call.get("execution"))
                if target == "chat":
                    raise InitiativeRuleError("initiative_activity_target_required")
                if not context.invocation_id:
                    raise InitiativeRuleError("activity_invocation_required")
                result = self.activities.execution.start(context=context, target=target, options=options,
                    request_id=context.current_user_source_id + ":" + context.invocation_id,
                    task=call.get("intent", ""))
                if not result.get("ok"):
                    return self._error(result["reason"])
                return self._ok(context, {"action": action, "activity": result},
                    "提醒已进入原会话队列；醒来后自行决定浏览、聊天或沉默。")
            if action == "add":
                rule = self.service.add_rule(
                    **scope,
                    trigger=call.get("trigger"),
                    reason=call.get("reason"),
                    intent=call.get("intent") or "",
                    target=selected_target,
                    execution=call.get("execution"),
                    goal_id=call.get("goal_id", ""),
                    wake_context=self._wake_context(context),
                    persistence=call.get("persistence") or "once",
                    expires_in_minutes=call.get("expires_in_minutes"),
                    now_ts=moment,
                )
                return self._ok(context, {"action": "add", "rule": rule}, "规则已写好，到条件满足时再叫你。")
            if action == "list":
                offset = max(0, int(call.get("offset") or 0))
                rules = self.service.list_rules(**scope, states=None, limit=20, offset=offset)
                more = len(rules) == 20
                return self._ok(
                    context,
                    {
                        "action": "list",
                        "rules": rules,
                        "count": len(rules),
                        "offset": offset,
                        "has_more": more,
                    },
                    self._list_hint(rules),
                )
            if action == "status":
                enabled = self.service.is_enabled(**scope)
                rules = self.service.list_rules(**scope, states=None, limit=20)
                history = self.service.history(**scope, limit=3)
                hint = (
                    "这个会话的主动搭话是开着的。"
                    if enabled
                    else "这个会话的主动搭话是关着的：规则还在，但不会被叫醒。"
                )
                return self._ok(
                    context,
                    {
                        "action": "status",
                        "enabled": enabled,
                        "channel": channel,
                        "rules": rules,
                        "count": len(rules),
                        "recent_decisions": history,
                        **({"activity": self.activities.status(context.character_pack_id)}
                           if self.activities is not None and self._activity_owner(context) else {}),
                    },
                    hint,
                )
            if action in ("enable", "disable"):
                enabled = self.service.set_enabled(
                    **scope,
                    enabled=action == "enable",
                    now_ts=moment,
                )
                if not enabled and self.activities is not None:
                    self.activities.rule_adapter.withdraw(scope=scope)
                hint = (
                    "主动搭话已经打开，条件满足时我会自己醒来。"
                    if enabled
                    else "主动搭话关闭了，规则都保留着，不会再叫醒我。"
                )
                return self._ok(context, {"action": action, "enabled": enabled}, hint)
            if action == "history":
                decisions = self.service.history(**scope, limit=10)
                return self._ok(
                    context,
                    {"action": "history", "decisions": decisions, "count": len(decisions)},
                    f"最近 {len(decisions)} 次主动决定。" if decisions else "这个会话还没有主动记录。",
                )
            if action == "decide":
                current_rule_id = str(context.request_context.get("initiative_rule_id") or "")
                rule_id = str(call.get("rule_id") or "").strip() or current_rule_id
                fire = context.request_context.get("initiative_fire") or {}
                decision = self.service.decide(
                    **scope,
                    rule_id=rule_id,
                    decision_id=str(fire.get("decision_id") or "") if rule_id == current_rule_id else "",
                    note=call.get("note") or "",
                    now_ts=moment,
                )
                return self._ok(
                    context,
                    {"action": "decide", "decision": decision},
                    "这次唤醒的理由已经记下了。",
                )
            if action == "update":
                rule_id = str(call.get("rule_id") or "").strip()
                if not rule_id:
                    raise InitiativeRuleError("initiative_rule_id_required")
                rule = self.service.update_rule(
                    **scope,
                    rule_id=rule_id,
                    trigger=call.get("trigger"),
                    reason=call.get("reason"),
                    intent=call.get("intent"),
                    target=call.get("target"),
                    execution=call.get("execution"),
                    goal_id=call.get("goal_id"),
                    persistence=call.get("persistence"),
                    expires_in_minutes=call.get("expires_in_minutes"),
                    now_ts=moment,
                )
                if rule is None:
                    raise InitiativeRuleError("initiative_rule_not_found")
                if self.activities is not None:
                    self.activities.rule_adapter.withdraw(scope=scope, rule_id=rule_id)
                return self._ok(context, {"action": "update", "rule": rule}, "这条规则改好了。")
            if action == "remove":
                rule_id = str(call.get("rule_id") or "").strip()
                if not rule_id:
                    raise InitiativeRuleError("initiative_rule_id_required")
                removed = self.service.remove_rule(**scope, rule_id=rule_id)
                if not removed:
                    raise InitiativeRuleError("initiative_rule_not_found")
                if self.activities is not None:
                    self.activities.rule_adapter.withdraw(scope=scope, rule_id=rule_id)
                return self._ok(context, {"action": "remove", "rule_id": rule_id}, "这条规则已经删掉了，不会再叫你。")
            raise InitiativeRuleError("initiative_action_invalid")
        except InitiativeRuleError as exc:
            return self._error(str(exc))
        except (ValueError, RuntimeError, TypeError) as exc:
            return self._error("initiative_rule_failed", detail=str(exc)[:160])

    def _ok(self, context: ToolExecutionContext, payload: dict[str, Any], hint: str) -> ToolExecutionResult:
        public = dict(payload)
        if public.get("rule_id"):
            public["rule_id"] = self._rule_reference(public["rule_id"], context)
        if isinstance(public.get("rule"), dict):
            public["rule"] = self._public_rule(public["rule"], context)
        if isinstance(public.get("rules"), list):
            public["rules"] = [self._public_rule(rule, context) for rule in public["rules"]]
        if isinstance(public.get("decision"), dict):
            public["decision"] = self._public_rule(public["decision"], context)
        for key in ("decisions", "recent_decisions"):
            if isinstance(public.get(key), list):
                public[key] = [self._public_rule(decision, context) for decision in public[key]]
        body = json.dumps({"ok": True, **public}, ensure_ascii=False, default=str)
        content = body + "\n" + hint
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=content,
            followup_envelope=ToolFollowupEnvelope(content, producer_bounded=True),
            state_updates={"initiative_rule": payload.get("rule") or payload.get("rules") or {}},
        )

    def _public_rule(self, rule: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        public = dict(rule)
        if public.get("rule_id"):
            public["rule_id"] = self._rule_reference(public["rule_id"], context)
        if public.get("goal_id"):
            public["goal_id"] = object_reference(self.reference_store, kind="goal",
                identifier=public["goal_id"], coordinates=context.memory_coordinates)
        return public

    @staticmethod
    def _rule_reference_scope(context: ToolExecutionContext) -> str:
        # Rules, unlike goals, are additionally isolated by their real channel.
        coordinates = context.memory_coordinates
        return json.dumps([1, "initiative_rules", coordinates["profile_user_id"],
            coordinates["session_id"], coordinates["character_pack_id"],
            channel_for_client(context.client_mode, session_id=context.session_id)],
            ensure_ascii=False, separators=(",", ":"))

    def _rule_reference(self, identifier: str, context: ToolExecutionContext) -> str:
        if self.reference_store is None:
            return identifier
        return self.reference_store.tool_reference(scope=self._rule_reference_scope(context),
            kind="rule", target=identifier)

    def _resolve_rule_reference(self, reference: str, context: ToolExecutionContext) -> str:
        if not re.fullmatch(r"rule[1-9][0-9]*", reference):
            return reference  # Original IDs in existing histories remain valid.
        target = self.reference_store.resolve_tool_reference(scope=self._rule_reference_scope(context),
            reference=reference, kind="rule") if self.reference_store is not None else None
        if target is None:
            raise ValueError("initiative_rule_reference_unknown")
        return target

    def _error(self, reason: str, *, detail: str = "") -> ToolExecutionResult:
        message = f"主动规则操作未完成（{reason}），请依据具体原因和实际任务状态处理。"
        if detail:
            message += f" 原因摘要：{detail}"
        return operation_tool_result(
            tool_type=self.tool_type,
            operation_result={"ok": False, "reason": reason, "followup_context": message},
        )

    @staticmethod
    def _list_hint(rules: list[dict[str, Any]]) -> str:
        if not rules:
            return "这个会话现在还没有任何主动规则。"
        armed = [rule for rule in rules if rule.get("state") == "armed"]
        return f"当前会话有 {len(rules)} 条规则，其中 {len(armed)} 条在等待触发。"
