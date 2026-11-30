"""Bind question operations to host identity and an actually available receiver."""
from __future__ import annotations

import json
from typing import Any, Callable

from companion_v01.channels.qq.identity import resolve_qq_actor_relation
from ..contracts import BaseToolHandler, operation_tool_result
from ..definitions.questions import QUESTION_TOOL_SPEC, QUESTION_ACTION_FIELDS
from ..protocol.action_arguments import action_argument_error
from ..protocol.references import object_reference, resolve_object_reference


class ManageQuestionToolHandler(BaseToolHandler):
    tool_type = "manage_question"

    def __init__(self, *, service: Any, owner_qq_provider: Callable[[], str] = lambda: "",
                 question_receiver_available: Callable[[Any], bool] = lambda context: False,
                 agent_delegation_active: Callable[[Any], bool] | None = None, reference_store=None):
        self.service = service
        self.owner_qq_provider = owner_qq_provider
        self.question_receiver_available = question_receiver_available
        self.agent_delegation_active = agent_delegation_active
        self.reference_store = reference_store

    def tool_spec(self):
        return QUESTION_TOOL_SPEC

    def normalize_call(self, value):
        if not isinstance(value, dict) or value.get("type") != self.tool_type or self.argument_error(value):
            return None
        return dict(value)

    def argument_error(self, value):
        return action_argument_error(value, QUESTION_TOOL_SPEC, QUESTION_ACTION_FIELDS)

    def _can_mutate(self, context):
        mode = str(getattr(context.client_mode, "value", context.client_mode) or "")
        request = context.request_context
        if mode == "qq_text" or isinstance(request.get("qq_delivery_context"), dict):
            return resolve_qq_actor_relation(client_mode=mode,
                actor_stable_id=request.get("actor_stable_id"), master_qq=self.owner_qq_provider()) == "owner"
        return mode == "desktop_pet"

    def execute(self, *, call, context):
        call = self.normalize_call(call)
        if call is None:
            return self._result({"ok": False, "status": "invalid", "reason": "question_arguments_invalid"})
        if self.service is None:
            return self._result({"ok": False, "status": "unavailable", "reason": "question_service_unavailable"})
        coords = context.memory_coordinates
        action = call["action"]
        if action not in {"get", "list"} and not self._can_mutate(context):
            return self._result({"ok": False, "status": "blocked", "reason": "question_owner_required"})
        if context.cancel_requested is not None and context.cancel_requested():
            return self._result({"ok": False, "status": "cancelled", "reason": "question_operation_cancelled"})
        if action == "publish":
            delegated = (self.agent_delegation_active(context) if self.agent_delegation_active is not None else
                         bool(context.agent_session is not None and context.agent_session.run_id))
            if delegated:
                return self._result({"ok": False, "status": "blocked", "reason": "question_coordinator_required",
                    "guidance": "通过 agent_message 将问题与候选选项交给协调 Agent 汇总，勿直接多头向人提问。"})
            if not self.question_receiver_available(context):
                return self._result({"ok": False, "status": "unavailable", "reason": "question_receiver_unavailable"})
        try:
            if call.get("question_id"):
                call["question_id"] = resolve_object_reference(self.reference_store, kind="question",
                    reference=call["question_id"], coordinates=coords)
            # Only these declared fields contain goal references; option IDs and
            # the user's question text remain untouched.
            fields = call if action == "publish" else dict(call.get("changes") or {})
            if isinstance(fields.get("goal_id"), str) and fields["goal_id"]:
                fields["goal_id"] = resolve_object_reference(self.reference_store, kind="goal",
                    reference=fields["goal_id"], coordinates=coords)
            if action == "update":
                call["changes"] = fields
        except ValueError as exc:
            return self._result({"ok": False, "status": "invalid", "reason": str(exc),
                "guidance": "使用 manage_question list 或 manage_goal get/list 重新取得对应引用。"})
        try:
            if action == "get":
                question = self.service.get(call["question_id"], **coords)
                payload = {"ok": True, "status": "found" if question else "empty", "question": question}
            elif action == "list":
                questions = self.service.list_questions(limit=call.get("limit", 20), offset=call.get("offset", 0),
                    include_terminal=call.get("include_terminal", True), **coords)
                summaries = [{key: question[key] for key in ("question_id", "revision", "status", "kind", "goal_id")}
                             | {"prompt_preview": question["prompt"][:240]} for question in questions]
                payload = {"ok": True, "status": "listed", "questions": summaries,
                    "next_offset": call.get("offset", 0) + len(questions) if len(questions) == call.get("limit", 20) else None}
            elif action == "publish":
                payload = self.service.publish(**{key: value for key, value in call.items() if key not in {"type", "action"}},
                                               timestamp=context.now_ts, **coords)
                if payload.get("ok"):
                    payload.update(receiver_available=True, displayed=False)
            elif action == "update":
                payload = self.service.update(call["question_id"], call["expected_revision"], call["changes"],
                                              timestamp=context.now_ts, **coords)
            else:
                payload = getattr(self.service, action)(call["question_id"], call["expected_revision"],
                                                       timestamp=context.now_ts, **coords)
        except ValueError:
            payload = {"ok": False, "status": "invalid", "reason": "question_arguments_invalid"}
        return self._result(payload, coordinates=coords, action=action, detail=call.get("detail", "standard"))

    def _result(self, payload, *, coordinates=None, action="", detail="standard"):
        payload = dict(payload)
        for key in ("question",):
            if isinstance(payload.get(key), dict):
                question = self._model_question(payload[key], coordinates, detail=detail)
                payload[key] = (question if action == "get" else
                    {field: question[field] for field in ("question_id", "revision", "status")})
        if isinstance(payload.get("questions"), list):
            payload["questions"] = [self._model_question(question, coordinates) for question in payload["questions"]]
        if payload.get("status") == "revision_conflict":
            payload["guidance"] = "先用 manage_question get 读取该问题，再按最新 revision 判断是否修改。"
        payload["followup_context"] = json.dumps(payload, ensure_ascii=False)
        return operation_tool_result(tool_type=self.tool_type, operation_result=payload)

    def _model_question(self, question, coordinates, *, detail="standard"):
        public = self._public_question(question)
        public["question_id"] = object_reference(self.reference_store, kind="question",
            identifier=public["question_id"], coordinates=coordinates)
        if public.get("goal_id"):
            public["goal_id"] = object_reference(self.reference_store, kind="goal",
                identifier=public["goal_id"], coordinates=coordinates)
        if isinstance(public.get("answer"), dict):
            public["answer"] = {**public["answer"], "question_id": public["question_id"]}
            public["answer"].pop("answer_id", None)
        if detail != "full":
            # Project only this known DTO, never arbitrary user text or the
            # shared HTTP/UI _public_question contract. Full diagnostics remain
            # available through get(detail='full') against the same ledger.
            public.pop("created_at", None)
            public.pop("updated_at", None)
            if isinstance(public.get("answer"), dict):
                answer = public["answer"]
                receipt = answer.pop("delivery_receipt", None)
                for key in ("question_id", "accepted_at", "delivery_updated_at"):
                    answer.pop(key, None)
                if isinstance(receipt, dict) and receipt.get("reason"):
                    answer["delivery_reason"] = receipt["reason"]
        return public

    @staticmethod
    def _public_question(question):
        return {key: value for key, value in question.items()
                if key not in {"profile_user_id", "session_id", "character_pack_id"}}
