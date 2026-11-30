"""The shared communication tool for the main model and its child agents."""

from __future__ import annotations

import json
from typing import Any

from capcore import CapabilityResult, CapabilityToolSpec
from ..protocol.action_arguments import action_usage, action_argument_error, argument_issue

from companion_v01.conversation.agent_messages import (
    AgentMessageRequest,
    AgentMessageService,
    message_id_for,
)
from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult, ToolMetadata
from ..results.continuation import FINISH_TURN_PARAMETER, bind_result_followup


AGENT_MESSAGE_ACTION_FIELDS = {
    "send": (("body",), ("recipient", "agent_id", "reply_to", "disposition", "artifact_handles", "finish_turn")),
    "read": (("message_id",), ()),
}

AGENT_MESSAGE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "True when send was accepted/recorded or read found the receipt (not recipient completion or file delivery)."},
        "status": {
            "type": "string",
            "description": "send: accepted, steered, or recorded (memory_only). read: observed run status (queued, running, paused, succeeded, failed, cancelled).",
        },
        "message_id": {"type": "string", "description": "Message ID for the sent or inspected receipt."},
        "agent_id": {"type": "string", "description": "Associated working-session ID when applicable."},
        "child_session_id": {"type": "string", "description": "Working-session ID when dispatched to a subagent run."},
        "job_id": {"type": "string", "description": "Subagent run job ID for subagent sends and read receipts."},
        "job_status": {"type": "string", "description": "Observed run status at subagent send admission."},
        "control_state": {"type": "string", "description": "Observed run control state at subagent send admission."},
        "duplicate": {"type": "boolean", "description": "True when an idempotent send matched an existing admission."},
        "item_id": {"type": "string", "description": "Host turn-queue item ID when sent to parent_model."},
        "queue_status": {"type": "string", "description": "Host turn-queue admission status when sent to parent_model."},
        "read": {"type": "boolean", "description": "memory_only send: false (recorded without waking or marking read)."},
        "accepted": {"type": "boolean", "description": "read only: whether the message was accepted."},
        "direction": {"type": "string", "enum": ["to_parent", "to_subagent"], "description": "read only: message direction."},
        "in_history": {"type": "boolean", "description": "Whether the message has been recorded in recipient history."},
        "reply": {
            "type": "object",
            "description": "read only: explicit Agent replies linked via reply_to.",
            "properties": {
                "status": {"type": "string", "enum": ["not_received", "received"]},
                "text": {"type": "string"},
                "messages": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            },
            "required": ["status"],
            "additionalProperties": True,
        },
        "reason": {"type": "string", "description": "Optional status or failure reason token."},
    },
    "required": ["ok"],
    "additionalProperties": True,
}

AGENT_MESSAGE_SPEC = CapabilityToolSpec(
    capability_id="agent_message",
    display_name="Message a working Agent or the character",
    description=(
        "Send an explicit input to the character (parent_model) or a named working session (subagent), "
        "or read a receipt. Sending accepts the input without waiting for an answer. To reply to a received "
        "Agent dialogue message, send body and reply_to; the host addresses its original sender, so recipient and "
        "agent_id can be omitted. Any supplied recipient must match that sender. For a new message, use "
        "the recipient's stable ID when known, otherwise a unique session name. Your normal final stays in your own human conversation; "
        "it is never forwarded to another Agent automatically. memory_only records information without "
        "waking the recipient or marking it read, in either direction. artifact_handles hand resources "
        "to the recipient; send_file instead sends to the bound human channel. For send only, set "
        "finish_turn=true when successful handoff is your last step and no human-facing final is needed. "
        "Success means the input was accepted, not that the recipient has finished. Errors require follow-up."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": ["send", "read"], "description": action_usage(AGENT_MESSAGE_ACTION_FIELDS)},
            "recipient": {"type": "string", "enum": ["parent_model", "subagent"],
                          "description": "New message target; omit when replying with reply_to."},
            "agent_id": {"type": "string", "maxLength": 200, "description": "Stable ID or unique session name; required for a new message to subagent. Omit for a reply."},
            "body": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": 24000},
            "disposition": {"type": "string", "enum": ["dialogue", "memory_only"], "default": "dialogue"},
            "reply_to": {"type": "string", "maxLength": 200, "description": "ID of an Agent dialogue message received by this session. Resolves the original sender and links the reply."},
            "message_id": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": 200, "description": "仅 read：要读取回执的消息 ID。"},
            "artifact_handles": {"type": "array", "items": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": 500}, "maxItems": 16},
            "finish_turn": dict(FINISH_TURN_PARAMETER),
        },
        "required": ["action"],
    },
    risk="medium",
    confirm="never",
    effects=("background_task",),
    visible_in=("desktop", "qq"),
    output_schema=AGENT_MESSAGE_OUTPUT_SCHEMA,
    spec_version="1.3.0",
    schema_version=2,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)


class AgentMessageToolHandler(BaseToolHandler):
    tool_type = "agent_message"
    policy_accepted_native_tool = True

    def __init__(self, *, service: AgentMessageService) -> None:
        self.service = service

    def tool_spec(self):
        return AGENT_MESSAGE_SPEC

    def tool_metadata(self):
        return ToolMetadata(family="execution", operation="write", risk="medium")

    def capability_status(self, **_kwargs):
        return {"offered": bool(getattr(self.service.subagent_jobs, "providers", None) is not None)}

    def normalize_call(self, value):
        if not isinstance(value, dict) or value.get("type") != self.tool_type or self.argument_error(value):
            return None
        action, recipient = value.get("action"), str(value.get("recipient") or "")
        if action not in {"send", "read"}:
            return None
        finish_turn = value.get("finish_turn", False)
        if not isinstance(finish_turn, bool) or (action == "read" and finish_turn):
            return None
        if action == "read":
            message_id = str(value.get("message_id") or "").strip()
            if not message_id or len(message_id) > 200 or "\x00" in message_id:
                return None
            return {"type": self.tool_type, "action": "read", "message_id": message_id}
        body = value.get("body")
        reply_to = str(value.get("reply_to") or "").strip()
        if len(reply_to) > 200 or "\x00" in reply_to:
            return None
        if recipient not in {"parent_model", "subagent"} and not (recipient == "" and reply_to):
            return None
        if not isinstance(body, str) or not body.strip() or len(body) > 24000 or "\x00" in body:
            return None
        disposition = str(value.get("disposition") or "dialogue")
        if disposition not in {"dialogue", "memory_only"}:
            return None
        agent_id = str(value.get("agent_id") or "").strip()
        if len(agent_id) > 200 or "\x00" in agent_id:
            return None
        handles = value.get("artifact_handles") or []
        if not isinstance(handles, list) or len(handles) > 16 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 500 for item in handles
        ):
            return None
        return {"type": self.tool_type, "action": "send", **({"recipient": recipient} if recipient else {}), "agent_id": agent_id,
                "body": body.strip(), "disposition": disposition, "reply_to": reply_to,
                "artifact_handles": list(dict.fromkeys(item.strip() for item in handles)),
                "finish_turn": finish_turn}

    def argument_error(self, value):
        issue = action_argument_error(value, AGENT_MESSAGE_SPEC, AGENT_MESSAGE_ACTION_FIELDS)
        if issue:
            return issue
        for field in ("message_id", "agent_id", "reply_to", "body"):
            if "\x00" in value.get(field, ""):
                return argument_issue(self.tool_type, value["action"], field, "invalid_character", "字段不能包含 NUL 字符。")
        if value["action"] == "send" and not str(value.get("reply_to") or "").strip():
            if not value.get("recipient"):
                return argument_issue(self.tool_type, "send", "recipient", "required_field", "新消息提供 recipient；回复来信可改用 reply_to。")
            if value.get("recipient") == "subagent" and not str(value.get("agent_id") or "").strip():
                return argument_issue(self.tool_type, "send", "agent_id", "required_field", "发给工作会话的新消息需要稳定 ID 或唯一名称。")
        return ""

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        normalized = self.normalize_call(call)
        if normalized is None:
            return self._failed("agent_message_request_invalid")
        scope, sender, sender_id, error = self._identity(context)
        if scope is None:
            return self._failed(error)
        if normalized["action"] == "read":
            receipt = self.service.read(message_id=normalized["message_id"], scope=scope,
                                        agent_id=sender_id if sender == "subagent" else "")
            return self._result(receipt)
        recipient = normalized.get("recipient", "")
        agent_id = normalized["agent_id"]
        if recipient == "subagent" and not agent_id and not normalized["reply_to"]:
            return self._failed("agent_message_recipient_required")
        artifacts = tuple({"handle": handle, "source": "subagent"} for handle in normalized["artifact_handles"])
        if not context.invocation_id:
            return self._failed("agent_message_invocation_required")
        message_id = message_id_for(sender_id, context.current_user_source_id + ":" + context.invocation_id, "")
        request = AgentMessageRequest(
            message_id=message_id,
            sender=sender,
            sender_id=sender_id,
            recipient=recipient,
            recipient_agent_id=agent_id,
            body=normalized["body"],
            scope=scope,
            disposition=normalized["disposition"],
            reply_to=normalized["reply_to"],
            artifacts=artifacts,
            turn_id=str(context.request_context.get("_host_origin_turn_id") or context.current_user_source_id),
        )
        receipt = self.service.send(request)
        return bind_result_followup(self._result(receipt), context=context, default="auto",
            allow_end=normalized["finish_turn"], delivery_managed=receipt.get("ok") is True)

    def _identity(self, context: ToolExecutionContext):
        scope = self.service.context_scope(context)
        if not scope.profile_user_id or not scope.session_id:
            return None, "", "", "agent_message_scope_unavailable"
        child = context.agent_session.agent_id if context.agent_session is not None else ""
        if child:
            return scope, "subagent", str(child), ""
        return scope, "parent_model", "parent_model", ""

    def _result(self, payload: dict[str, Any]) -> ToolExecutionResult:
        model_payload = dict(payload)
        reply = payload.get("reply")
        if isinstance(reply, dict) and reply.get("messages"):
            # The service keeps a latest-text convenience field for its callers.
            # Complete replies are already in messages; show their bodies once
            # without mutating the durable receipt or shortening any answer.
            model_payload["reply"] = {key: value for key, value in reply.items() if key != "text"}
        text = json.dumps(model_payload, ensure_ascii=False)
        ok = bool(model_payload.get("ok"))
        reason = str(model_payload.get("reason") or "").strip()
        return ToolExecutionResult(tool_type=self.tool_type, followup_context=text,
            capability_result=CapabilityResult(
                is_error=not ok,
                status="ok" if ok else "failed",
                reason=reason if ok else (reason or "agent_message_failed"),
                content=model_payload,
                **({"value": model_payload} if ok else {}),
            ),
            stream_events=([{"type": "agent_message_accepted", "tool_type": self.tool_type,
                             "status": str(payload.get("status") or ""),
                             "message_id": str(payload.get("message_id") or "")}]
                           if payload.get("ok") else
                           [{"type": "tool_execution_failed", "tool_type": self.tool_type, "status": "failed",
                             "reason": str(payload.get("reason") or "agent_message_failed")}]))

    def _failed(self, reason: str) -> ToolExecutionResult:
        token = str(reason or "agent_message_failed").strip() or "agent_message_failed"
        data = {"ok": False, "reason": token}
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[{"type": "tool_execution_failed", "tool_type": self.tool_type,
                            "status": "failed", "reason": reason}],
            followup_context=json.dumps(data, ensure_ascii=False),
            capability_result=CapabilityResult(
                is_error=True,
                status="failed",
                reason=token,
                content=data,
            ),
        )


__all__ = ["AGENT_MESSAGE_SPEC", "AgentMessageToolHandler"]
