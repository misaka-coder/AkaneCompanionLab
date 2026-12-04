"""Built-in tool handler for desktop multi-Agent collaboration rooms (tool:agent_room)."""
from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from capcore import CapabilityResult

from companion_v01.channels.protocol import ClientMode
from companion_v01.collaboration.models import CollaborationError, MAX_JS_INT
from companion_v01.collaboration.presentation import model_room_event
from companion_v01.collaboration.routing import RoomWakeRoute, ToolPostOrigin

from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult, ToolMetadata
from ..definitions.rooms import AGENT_ROOM_ACTION_FIELDS, AGENT_ROOM_TOOL_SPEC
from ..protocol.action_arguments import action_argument_error, argument_issue
from ..results.continuation import bind_result_followup


def _clean_str(value: Any, *, max_len: int) -> str | None:
    if not isinstance(value, str):
        return None
    if "\x00" in value or len(value) > max_len:
        return None
    return value


def _clean_str_list(value: Any, *, max_items: int, max_len: int, required: bool = False) -> list[str] | None:
    if value is None:
        return None if required else []
    if not isinstance(value, list) or len(value) > max_items:
        return None
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or "\x00" in item:
            return None
        trimmed = item.strip()
        if not trimmed or len(trimmed) > max_len:
            return None
        if trimmed not in seen:
            seen.add(trimmed)
            out.append(trimmed)
    if required and not out:
        return None
    return out


def _clean_int(value: Any, *, minimum: int = 0, maximum: int = MAX_JS_INT) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < minimum or value > maximum:
        return None
    return value


class AgentRoomToolHandler(BaseToolHandler):
    tool_type = "agent_room"
    policy_accepted_native_tool = True

    def __init__(self, *, engine: Any) -> None:
        self.engine = engine

    def tool_spec(self):
        return AGENT_ROOM_TOOL_SPEC

    def tool_metadata(self):
        return ToolMetadata(family="agents", operation="write", risk="medium")

    def capability_status(self, **kwargs: Any) -> dict[str, Any]:
        service = getattr(self.engine, "collaboration", None)
        if service is None:
            return {"offered": False, "reason": "collaboration_unavailable"}
        client_mode = str(kwargs.get("client_mode") or "").strip()
        if client_mode and client_mode != ClientMode.DESKTOP_PET.value:
            return {"offered": False, "reason": "collaboration_desktop_only"}
        return {"offered": True}

    def argument_error(self, value: Any) -> str:
        issue = action_argument_error(value, AGENT_ROOM_TOOL_SPEC, AGENT_ROOM_ACTION_FIELDS)
        if issue:
            return issue
        action = str(value.get("action") or "")
        for field in ("room_id", "title", "announcement", "membership_id", "body", "request_id", "cursor"):
            raw = value.get(field)
            if isinstance(raw, str) and "\x00" in raw:
                return argument_issue(self.tool_type, action, field, "invalid_character", "字段不能包含 NUL 字符。")
        if action == "read" and value.get("cursor") is not None and value.get("after_seq") is not None:
            return argument_issue(
                self.tool_type,
                "read",
                "cursor",
                "conflicting_fields",
                "cursor 与 after_seq 不能同时传入。",
            )
        if action == "post":
            body = value.get("body")
            if not isinstance(body, str) or not body.strip():
                return argument_issue(self.tool_type, "post", "body", "required_field", "post 必须提供非空 body。")
        return ""

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or value.get("type") != self.tool_type or self.argument_error(value):
            return None
        action = str(value.get("action") or "")
        if action not in AGENT_ROOM_ACTION_FIELDS:
            return None

        result: dict[str, Any] = {"type": self.tool_type, "action": action}

        if "request_id" in value and value["request_id"] is not None:
            req_id = _clean_str(value["request_id"], max_len=192)
            if req_id is None or not req_id.strip():
                return None
            result["request_id"] = req_id.strip()

        if action == "list":
            if value.get("cursor") is not None:
                cursor = _clean_str(value["cursor"], max_len=2048)
                if not cursor or not cursor.strip():
                    return None
                result["cursor"] = cursor.strip()
            include_archived = value.get("include_archived", False)
            if not isinstance(include_archived, bool):
                return None
            result["include_archived"] = include_archived
            limit = value.get("limit", 50)
            clean_limit = _clean_int(limit, minimum=1, maximum=100)
            if clean_limit is None:
                return None
            result["limit"] = clean_limit
            return result

        if action == "create":
            title = _clean_str(value.get("title"), max_len=512)
            if not title or not title.strip():
                return None
            announcement = value.get("announcement", "")
            clean_ann = _clean_str(announcement, max_len=4096)
            if clean_ann is None:
                return None
            participants = _clean_str_list(value.get("participants"), max_items=32, max_len=96)
            if participants is None:
                return None
            result.update(title=title.strip(), announcement=clean_ann, participants=participants)
            return result

        if "room_id" in value or action != "post":
            room_id = _clean_str(value.get("room_id"), max_len=96)
            if not room_id or not room_id.strip():
                return None
            result["room_id"] = room_id.strip()

        if action == "info":
            return result

        if action == "read":
            if value.get("cursor") is not None:
                cursor = _clean_str(value["cursor"], max_len=2048)
                if not cursor or not cursor.strip():
                    return None
                result["cursor"] = cursor.strip()
            if value.get("after_seq") is not None:
                after_seq = _clean_int(value["after_seq"], minimum=0)
                if after_seq is None:
                    return None
                result["after_seq"] = after_seq
            limit = value.get("limit", 50)
            clean_limit = _clean_int(limit, minimum=1, maximum=100)
            if clean_limit is None:
                return None
            result["limit"] = clean_limit
            return result

        if action in {"set_announcement", "invite", "remove", "archive", "dissolve"}:
            expected_revision = _clean_int(value.get("expected_revision"), minimum=1)
            if expected_revision is None:
                return None
            result["expected_revision"] = expected_revision
            if action == "set_announcement":
                clean_ann = _clean_str(value.get("announcement"), max_len=4096)
                if clean_ann is None:
                    return None
                result["announcement"] = clean_ann
            elif action == "invite":
                participants = _clean_str_list(value.get("participants"), max_items=32, max_len=96, required=True)
                if participants is None:
                    return None
                result["participants"] = participants
            elif action == "remove":
                membership_id = _clean_str(value.get("membership_id"), max_len=96)
                if not membership_id or not membership_id.strip():
                    return None
                result["membership_id"] = membership_id.strip()
            return result

        if action == "post":
            body = _clean_str(value.get("body"), max_len=12000)
            if not body or not body.strip():
                return None
            mentions = _clean_str_list(value.get("mentions"), max_items=32, max_len=96)
            if mentions is None:
                return None
            if "wake_policy" in value:
                if value["wake_policy"] not in ("all", "sync"):
                    return None
                result["wake_policy"] = value["wake_policy"]
            artifact_handles = _clean_str_list(value.get("artifact_handles"), max_items=16, max_len=120)
            if artifact_handles is None:
                return None
            reply_to_seq = value.get("reply_to_seq")
            if reply_to_seq is not None:
                reply_to_seq = _clean_int(reply_to_seq, minimum=1)
                if reply_to_seq is None:
                    return None
            finish_turn = value.get("finish_turn", False)
            if not isinstance(finish_turn, bool):
                return None
            result.update(
                body=body,
                mentions=mentions,
                artifact_handles=artifact_handles,
                finish_turn=finish_turn,
            )
            if reply_to_seq is not None:
                result["reply_to_seq"] = reply_to_seq
            return result

        if action == "wake":
            membership_ids = _clean_str_list(value.get("membership_ids"), max_items=32, max_len=96, required=True)
            if membership_ids is None:
                return None
            order = str(value.get("order") or "parallel").strip().lower()
            if order not in {"parallel", "serial"}:
                return None
            body = value.get("body", "")
            clean_body = _clean_str(body, max_len=12000)
            if clean_body is None:
                return None
            result.update(membership_ids=membership_ids, order=order, body=clean_body)
            return result

        return None

    def _request_id(self, normalized: dict[str, Any], context: ToolExecutionContext) -> str:
        explicit = str(normalized.get("request_id") or "").strip()
        if explicit:
            return explicit
        inv = str(getattr(context, "invocation_id", "") or "").strip()
        src = str(getattr(context, "current_user_source_id", "") or "").strip()
        if inv:
            base = f"tool:{src}:{inv}:{normalized['action']}"
            return base[:192]
        return f"tool:{uuid4().hex}"

    def _conversation_ref(self, context: ToolExecutionContext) -> str:
        if context.agent_session is not None:
            return str(context.agent_session.conversation_ref or "")
        return str((context.request_context or {}).get("_memory_desktop_ref") or "")

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        normalized = self.normalize_call(call)
        if normalized is None:
            return self._failed("agent_room_request_invalid")
        service = getattr(self.engine, "collaboration", None)
        if service is None:
            return self._failed("collaboration_unavailable")
        principal = service.principal_for_tool_context(context)
        if principal is None:
            return self._failed("collaboration_desktop_only")

        action = normalized["action"]
        try:
            request_id = self._request_id(normalized, context) if action not in {"list", "read", "info"} else ""
            origin = None
            if action == "post":
                request_context = context.request_context or {}
                candidate = request_context.get("_room_wake_route")
                execution_id = (context.agent_session.run_id if context.agent_session is not None
                                else request_context.get("_turn_control_id"))
                route = (candidate if isinstance(candidate, RoomWakeRoute) and execution_id
                         and candidate.execution_id == execution_id else None)
                origin = ToolPostOrigin(wake=route, implicit="room_id" not in normalized)
            if "room_id" in normalized:
                normalized["room_id"] = service.resolve_tool_room(principal, normalized["room_id"], request_id=request_id)
            elif action == "post":
                if origin.wake is None:
                    raise CollaborationError(422, "room_target_required")
                normalized["room_id"] = origin.wake.room_id
            if action == "list":
                payload = service.list_rooms(
                    principal,
                    cursor=normalized.get("cursor"),
                    limit=normalized["limit"],
                    include_archived=normalized["include_archived"],
                )
            elif action == "info":
                payload = service.get_room(principal, normalized["room_id"])
            elif action == "read":
                payload = service.read_messages(
                    principal,
                    normalized["room_id"],
                    cursor=normalized.get("cursor"),
                    after_seq=normalized.get("after_seq"),
                    limit=normalized["limit"],
                )
                payload["events"] = [model_room_event(event) for event in payload["events"]]
            elif action == "create":
                payload = service.create_room(
                    principal,
                    request_id=request_id,
                    title=normalized["title"],
                    announcement=normalized["announcement"],
                    participants=normalized["participants"],
                )
            elif action == "set_announcement":
                payload = service.set_announcement(
                    principal,
                    normalized["room_id"],
                    request_id=request_id,
                    expected_revision=normalized["expected_revision"],
                    announcement=normalized["announcement"],
                )
            elif action == "invite":
                payload = service.invite_members(
                    principal,
                    normalized["room_id"],
                    request_id=request_id,
                    expected_revision=normalized["expected_revision"],
                    participants=normalized["participants"],
                )
            elif action == "remove":
                payload = service.remove_member(
                    principal,
                    normalized["room_id"],
                    normalized["membership_id"],
                    request_id=request_id,
                    expected_revision=normalized["expected_revision"],
                )
            elif action == "archive":
                payload = service.archive_room(
                    principal,
                    normalized["room_id"],
                    request_id=request_id,
                    expected_revision=normalized["expected_revision"],
                )
            elif action == "dissolve":
                payload = service.dissolve_room(
                    principal,
                    normalized["room_id"],
                    request_id=request_id,
                    expected_revision=normalized["expected_revision"],
                )
            elif action == "post":
                payload = service.post_message(
                    principal,
                    normalized["room_id"],
                    request_id=request_id,
                    body=normalized["body"],
                    mentions=normalized["mentions"],
                    wake_policy=normalized.get("wake_policy"),
                    reply_to_seq=normalized.get("reply_to_seq"),
                    artifact_handles=normalized["artifact_handles"],
                    conversation_ref=self._conversation_ref(context),
                    tool_origin=origin,
                )
                # A database commit is proof of the post, not proof of wake delivery.
                payload = {k: v for k, v in payload.items() if k in {"ok", "room_id", "status", "seq"}
                           or (k in {"duplicate", "wakes", "artifacts"} and v)}
                return bind_result_followup(
                    self._result(self._model_room_ids(service, principal, payload)),
                    context=context,
                    default="auto",
                    allow_end=normalized["finish_turn"],
                    delivery_managed=payload.get("ok") is True,
                )
            elif action == "wake":
                payload = service.wake_members(
                    principal,
                    normalized["room_id"],
                    request_id=request_id,
                    membership_ids=normalized["membership_ids"],
                    order=normalized["order"],
                    body=normalized["body"],
                )
            else:
                return self._failed("agent_room_action_unsupported")
        except CollaborationError as exc:
            failed = self._failed(exc.reason, http_status=exc.status_code)
            if action == "post":
                return bind_result_followup(
                    failed,
                    context=context,
                    default="auto",
                    allow_end=normalized["finish_turn"],
                    delivery_managed=False,
                )
            return failed
        return self._result(self._model_room_ids(service, principal, payload))

    @staticmethod
    def _model_room_ids(service, principal, payload):
        # Only rewrite known DTO fields, never user-provided message/announcement text.
        containers = [row for row in (payload, payload.get("room"), *payload.get("rooms", []))
                      if isinstance(row, dict) and "room_id" in row]
        aliases = service.short_refs_for_receipt(principal, [row["room_id"] for row in containers])
        for row in containers:
            row["room_id"] = aliases[row["room_id"]]
        return payload

    def _result(self, payload: dict[str, Any]) -> ToolExecutionResult:
        model_payload = dict(payload)
        ok = bool(model_payload.get("ok"))
        if ok and "status" not in model_payload:
            model_payload["status"] = "ok"
        reason = str(model_payload.get("reason") or "").strip()
        text = json.dumps(model_payload, ensure_ascii=False)
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=text,
            capability_result=CapabilityResult(
                is_error=not ok,
                status="ok" if ok else "failed",
                reason=reason if ok else (reason or "agent_room_failed"),
                content=model_payload,
                **({"value": model_payload} if ok else {}),
            ),
        )

    def _failed(self, reason: str, *, http_status: int | None = None) -> ToolExecutionResult:
        payload: dict[str, Any] = {"ok": False, "status": "rejected", "reason": reason}
        if http_status is not None:
            payload["http_status"] = http_status
        if reason in {"room_target_required", "room_wake_binding_expired", "room_wake_binding_ambiguous", "room_not_found"}:
            payload["hint"] = "用 agent_room(action='list') 查找有权访问的房间，再用 room_id='roomN' 指定目标。"
        return self._result(payload)
