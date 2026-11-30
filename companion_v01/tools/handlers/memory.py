"""Memory-domain tool handlers: retrieve / timeline / browse / open."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from capcore import CapabilityResult

import config

from ..definitions.memory import BROWSE_MEMORY_TOOL_SPEC, LIST_MEMORY_CONVERSATIONS_TOOL_SPEC, OPEN_MEMORY_TOOL_SPEC, READ_MEMORY_TIMELINE_TOOL_SPEC, RETRIEVE_MEMORY_TOOL_SPEC
from ..protocol.memory_references import MemoryModelReferences


def _is_program_consumer(context: Any) -> bool:
    return getattr(context, "result_consumer", "model") == "program"


def _memory_capability_result(payload: Mapping[str, Any]) -> CapabilityResult:
    data = dict(payload)
    status = str(data.get("status") or "").strip()
    reason = str(data.get("reason") or "").strip()
    ok_value = data.get("ok")
    is_error = (
        ok_value is False
        or status in {"forbidden", "unavailable", "unknown", "invalid_arguments", "failed", "error", "rejected"}
    )
    if not status:
        status = "error" if is_error else "ok"
    if is_error:
        return CapabilityResult(
            is_error=True,
            status=status,
            reason=reason or status,
            content=data,
        )
    return CapabilityResult(
        is_error=False,
        status="ok",
        reason=reason,
        content=data,
        value=data,
    )


def _memory_rejection(
    tool: str,
    status: str,
    reason: str = "",
    suggested_next_actions: list | None = None,
    *,
    context: Any = None,
) -> ToolExecutionResult:
    detail = reason or status
    feedback = f"记忆读取失败：status={status}；reason={detail}。"
    if suggested_next_actions:
        feedback += "\n" + json.dumps({"suggested_next_actions": suggested_next_actions}, ensure_ascii=False)
    capability_result = None
    if _is_program_consumer(context):
        payload: dict[str, Any] = {"ok": False, "status": status, "reason": detail}
        if suggested_next_actions:
            payload["suggested_next_actions"] = list(suggested_next_actions)
        capability_result = _memory_capability_result(payload)
    return ToolExecutionResult(
        tool_type=tool,
        followup_context=feedback,
        followup_envelope=ToolFollowupEnvelope(
            content=feedback, producer_bounded=True, complete=True,
            diagnostics={"status": status, "reason": detail},
        ),
        capability_result=capability_result,
    )


def _prepare_read(policy_provider: Callable[[], Any] | None, *, call: dict[str, Any],
                  context: ToolExecutionContext, tool: str, reference_store: Any = None):
    # Presentation never enters signed native selectors or changes evidence admission.
    call = dict(call)
    if type(call.pop("include_diagnostics", False)) is not bool:
        return None, None, {}, _memory_rejection(tool, "invalid_arguments", "include_diagnostics_must_be_boolean", context=context)
    policy = policy_provider() if policy_provider is not None else None
    try:
        call = MemoryModelReferences(reference_store, context, read_policy=policy).resolve_call(call, tool=tool)
    except ValueError as error:
        return None, None, {}, _memory_rejection(tool, "unknown", str(error),
            [{"tool": "browse_memory", "reason": "重新读取目录并使用返回的引用。"}], context=context)
    if policy is None:
        if "cross_conversation" in call or call.get("conversation", "current") != "current":
            return None, None, {}, _memory_rejection(tool, "forbidden", context=context)
        return None, None, {key: value for key, value in call.items() if key not in {"type", "conversation"}}, None
    target, arguments, error = policy.prepare(context=context, call=call, tool=tool)
    if error is not None:
        model_error = MemoryModelReferences(reference_store, context, read_policy=policy).present(error, tool=tool)
        return policy, None, {}, _memory_rejection(tool, str(error.get("status") or "forbidden"),
                                                    str(error.get("reason") or ""), model_error.get("suggested_next_actions"),
                                                    context=context)
    return policy, target, arguments, None
from ...text_utils import normalize_text
from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult, ToolFollowupEnvelope

class RetrieveMemoryToolHandler(BaseToolHandler):
    tool_type = "retrieve_memory"

    def __init__(
        self,
        *,
        retrieve_fn: Callable[..., ToolExecutionResult],
    ) -> None:
        self.retrieve_fn = retrieve_fn

    def tool_spec(self):  # M66-B: canonical ToolSpec authority
        return RETRIEVE_MEMORY_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None

        call_type = str(value.get("type") or "").strip()
        if call_type != self.tool_type:
            return None

        query = str(value.get("query") or "").strip()
        query = normalize_text(query)
        if not query:
            return None

        time_hint: dict[str, Any] = {}
        raw_time_hint = value.get("time_hint")
        if isinstance(raw_time_hint, dict):
            time_hint_schema = (
                RETRIEVE_MEMORY_TOOL_SPEC.input_schema.get("properties", {}).get("time_hint", {}).get("properties", {})
            )
            allowed_time_keys = set(time_hint_schema)
            time_hint = {
                str(key): item
                for key, item in raw_time_hint.items()
                if str(key) in allowed_time_keys and item is not None
            }

        entity_anchors = self._normalize_string_list(value.get("entity_anchors"))
        topic_terms = self._normalize_string_list(value.get("topic_terms"))
        source_layers = self._normalize_string_list(value.get("source_layers"), lowercase=True)
        memory_facets = self._normalize_string_list(value.get("memory_facets"), lowercase=True)
        about_roles = self._normalize_string_list(value.get("about_roles"), lowercase=True)
        raw_within_memory_id = value.get("within_memory_id")
        if raw_within_memory_id is not None and not isinstance(raw_within_memory_id, str):
            return None
        within_memory_id = normalize_text(raw_within_memory_id or "").strip()
        include_explicit = value.get("include_explicit") is True
        kind_patterns = self._normalize_string_list(value.get("kind_patterns"), lowercase=True)

        normalized = {
            "type": self.tool_type,
            "query": query,
            "entity_anchors": entity_anchors,
            "topic_terms": topic_terms,
            "time_hint": time_hint,
            "source_layers": source_layers,
            "memory_facets": memory_facets,
            "about_roles": about_roles,
            "within_memory_id": within_memory_id,
            "include_explicit": include_explicit,
            "kind_patterns": kind_patterns,
        }
        for name in ("conversation", "cross_conversation"):
            if name in value:
                normalized[name] = value[name]
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        return self.retrieve_fn(call=call, context=context)

    def _normalize_string_list(self, value: Any, *, lowercase: bool = False) -> list[str]:
        if isinstance(value, str):
            raw_items = [part for part in re.split(r"[,，;；|、\s]+", value) if part]
        elif isinstance(value, (list, tuple, set)):
            raw_items = [str(item or "") for item in value]
        else:
            raw_items = []
        normalized: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            text = normalize_text(item).strip("[](){}\"' ")
            if lowercase:
                text = text.lower()
            key = text.casefold()
            if not text or key in seen:
                continue
            seen.add(key)
            normalized.append(text)
        return normalized


class ReadMemoryTimelineToolHandler(BaseToolHandler):
    tool_type = "read_memory_timeline"

    def __init__(self, *, timeline_service: Any, read_policy_provider: Callable[[], Any] | None = None) -> None:
        self.timeline_service = timeline_service
        self.read_policy_provider = read_policy_provider
        self.reference_store = None

    def tool_spec(self):  # M66-B: canonical ToolSpec authority
        return READ_MEMORY_TIMELINE_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        return {
            "type": self.tool_type,
            **{
                str(key): item
                for key, item in value.items()
                if key != "type" and not str(key).startswith("_tool_")
            },
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        policy, target, arguments, rejection = _prepare_read(
            self.read_policy_provider, call=call, context=context, tool=self.tool_type,
            reference_store=self.reference_store,
        )
        if rejection is not None:
            return rejection
        if policy is not None and str(getattr(config, "MEMORY_BACKEND", "memcore")).lower() != "memcore":
            return _memory_rejection(self.tool_type, "unavailable", "precise_conversation_read_requires_memcore", context=context)
        if target is not None and target.external and not bool(getattr(self.timeline_service, "package_native_dispatch", False)):
            return _memory_rejection(self.tool_type, "unavailable", "precise_conversation_read_requires_memcore", context=context)
        profile = target.profile_user_id if target is not None else context.memory_coordinates["profile_user_id"]
        session = target.session_id if target is not None else context.memory_coordinates["session_id"]
        if bool(getattr(self.timeline_service, "package_native_dispatch", False)):
            result = self.timeline_service.read(
                profile_user_id=profile,
                session_id=session,
                character_pack_id=target.character_pack_id if target is not None else context.memory_coordinates["character_pack_id"],
                arguments=arguments,
            )
        else:
            raw_periods = call.get("time_periods")
            period_values = list(raw_periods) if isinstance(raw_periods, list) else []
            result = self.timeline_service.read(
                profile_user_id=profile,
                session_id=session,
                character_pack_id=target.character_pack_id if target is not None else context.memory_coordinates["character_pack_id"],
                time_range=dict(arguments.get("time_range") or {}) or None,
                date_from=str(arguments.get("date_from") or ""),
                date_to=str(arguments.get("date_to") or ""),
                time_periods=self.timeline_service.normalize_time_periods(period_values),
                anchor_source_id=str(arguments.get("anchor_source_id") or ""),
                before_turns=int(arguments.get("before_turns") or 0),
                after_turns=int(arguments.get("after_turns") or 0),
                projection=str(arguments.get("projection") or "conversation"),
                page_token_budget=int(arguments.get("page_token_budget") or 0),
                cursor=str(arguments.get("cursor") or ""),
                exclude_source_ids=[context.current_user_source_id] if context.current_user_source_id else [],
            )
        if policy is not None and target is not None:
            result = policy.project(context=context, target=target, tool=self.tool_type, result=result)
        coverage = dict(result.get("coverage") or {})
        complete = bool(
            result.get(
                "coverage_complete",
                coverage.get("complete", str(result.get("status") or "") != "partial"),
            )
        )
        model_result = MemoryModelReferences(self.reference_store, context, read_policy=policy).present(
            result, tool=self.tool_type)
        model_coverage = model_result.get("coverage") or {}
        next_cursor = str(model_result.get("next_cursor") or model_coverage.get("next_cursor") or "").strip()
        continuation = {"cursor": next_cursor} if next_cursor else None
        followup_context = self.timeline_service.render_tool_context(
            model_result, include_diagnostics=call.get("include_diagnostics", False))
        program_result = None
        if _is_program_consumer(context):
            refs = MemoryModelReferences(self.reference_store, context, read_policy=policy)
            program_payload = dict(model_result)
            if next_cursor and not program_payload.get("next_cursor"):
                program_payload["next_cursor"] = next_cursor
            if not program_payload.get("sources"):
                structured_sources = refs.structured_sources(result)
                if structured_sources:
                    program_payload["sources"] = structured_sources
            program_result = _memory_capability_result(program_payload)
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=followup_context,
            capability_result=program_result,
            followup_envelope=ToolFollowupEnvelope(
                content=followup_context,
                producer_bounded=bool(result.get("ok")) and (complete or continuation is not None),
                complete=complete,
                continuation=continuation,
                diagnostics={
                    "projection": str(result.get("projection") or "conversation"),
                    "coverage": coverage,
                },
            ),
            state_updates={
                "memory_timeline": {
                    "backend": str(result.get("backend") or ""),
                    "status": str(result.get("status") or ""),
                    "reason": str(result.get("reason") or ""),
                    "date_from": str(result.get("date_from") or ""),
                    "date_to": str(result.get("date_to") or ""),
                    "time_periods": list(result.get("time_periods") or []),
                    "anchor_source_id": str(result.get("anchor_source_id") or ""),
                    "before_turns": int(result.get("before_turns") or 0),
                    "after_turns": int(result.get("after_turns") or 0),
                    "projection": str(result.get("projection") or "conversation"),
                    "coverage": coverage,
                    "active_dates": list(result.get("active_dates") or []),
                    "message_count": int(result.get("message_count") or 0),
                }
            },
            trace_receipt=dict(result.get("receipt") or {}) or None,
        )


class BrowseMemoryToolHandler(BaseToolHandler):
    tool_type = "browse_memory"

    def __init__(self, *, timeline_service: Any, read_policy_provider: Callable[[], Any] | None = None) -> None:
        self.timeline_service = timeline_service
        self.read_policy_provider = read_policy_provider
        self.reference_store = None

    def tool_spec(self):
        return BROWSE_MEMORY_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        return {
            "type": self.tool_type,
            **{
                str(key): item
                for key, item in value.items()
                if key != "type" and not str(key).startswith("_tool_")
            },
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        policy, target, arguments, rejection = _prepare_read(
            self.read_policy_provider, call=call, context=context, tool=self.tool_type,
            reference_store=self.reference_store,
        )
        if rejection is not None:
            return rejection
        if target is not None and target.external and not bool(getattr(self.timeline_service, "package_native_dispatch", False)):
            return _memory_rejection(self.tool_type, "unavailable", "precise_cross_conversation_requires_memcore", context=context)
        result = self.timeline_service.browse_memory(
            profile_user_id=target.profile_user_id if target is not None else context.memory_coordinates["profile_user_id"],
            session_id=target.session_id if target is not None else context.memory_coordinates["session_id"],
            character_pack_id=target.character_pack_id if target is not None else context.memory_coordinates["character_pack_id"],
            arguments=arguments,
        )
        if policy is not None and target is not None:
            result = policy.project(context=context, target=target, tool=self.tool_type, result=result)
        complete = bool(result.get("page_complete", True))
        model_result = MemoryModelReferences(self.reference_store, context, read_policy=policy).present(
            result, tool=self.tool_type)
        next_cursor = str(model_result.get("next_cursor") or "").strip()
        continuation = {"cursor": next_cursor} if next_cursor else None
        coverage = dict(result.get("coverage") or {})
        followup_context = self.timeline_service.render_browse_memory_context(
            model_result, include_diagnostics=call.get("include_diagnostics", False))
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=followup_context,
            capability_result=_memory_capability_result(model_result) if _is_program_consumer(context) else None,
            followup_envelope=ToolFollowupEnvelope(
                content=followup_context,
                producer_bounded=bool(result.get("ok")) and (complete or continuation is not None),
                complete=complete,
                continuation=continuation,
                diagnostics={
                    "coverage": coverage,
                    "matched_card_count": int(result.get("matched_card_count") or 0),
                    "returned_card_count": int(result.get("returned_card_count") or 0),
                },
            ),
            state_updates={
                "memory_catalog": {
                    "backend": str(result.get("backend") or ""),
                    "status": str(result.get("status") or ""),
                    "reason": str(result.get("reason") or ""),
                    "node_types": list(result.get("node_types") or []),
                    "coverage": coverage,
                    "matched_card_count": int(result.get("matched_card_count") or 0),
                    "returned_card_count": int(result.get("returned_card_count") or 0),
                    "remaining_card_count": int(result.get("remaining_card_count") or 0),
                }
            },
            trace_receipt=dict(result.get("receipt") or {}) or None,
        )


class OpenMemoryToolHandler(BaseToolHandler):
    tool_type = "open_memory"

    def __init__(self, *, timeline_service: Any, read_policy_provider: Callable[[], Any] | None = None) -> None:
        self.timeline_service = timeline_service
        self.read_policy_provider = read_policy_provider
        self.reference_store = None

    def tool_spec(self):
        return OPEN_MEMORY_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        return {
            "type": self.tool_type,
            **{
                str(key): item
                for key, item in value.items()
                if key != "type" and not str(key).startswith("_tool_")
            },
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        policy, target, arguments, rejection = _prepare_read(
            self.read_policy_provider,
            call=call,
            context=context,
            tool=self.tool_type,
            reference_store=self.reference_store,
        )
        if rejection is not None:
            return rejection
        if (
            target is not None
            and target.external
            and not bool(getattr(self.timeline_service, "package_native_dispatch", False))
        ):
            return _memory_rejection(self.tool_type, "unavailable", "precise_cross_conversation_requires_memcore", context=context)
        coordinates = ({"profile_user_id": target.profile_user_id, "session_id": target.session_id,
                        "character_pack_id": target.character_pack_id} if target is not None else context.memory_coordinates)
        from ..protocol.references import MEMORY_REFERENCE, memory_reference_scope
        def resolve(value):
            if not isinstance(value, str) or not MEMORY_REFERENCE.fullmatch(value):
                return value
            resolved = self.reference_store.resolve_tool_reference(scope=memory_reference_scope(**coordinates), kind="mem", reference=value) if self.reference_store is not None else None
            if resolved is None:
                raise ValueError("memory_reference_unknown")
            return resolved
        try:
            arguments = {key: ([resolve(item) for item in value] if key == "memory_ids" and isinstance(value, list)
                              else resolve(value) if key == "memory_id" else value) for key, value in arguments.items()}
        except ValueError as error:
            return _memory_rejection(self.tool_type, "unknown", str(error), context=context)
        result = self.timeline_service.open_memory(**coordinates, arguments=arguments)
        if policy is not None and target is not None:
            result = policy.project(context=context, target=target, tool=self.tool_type, result=result)
        model_result = MemoryModelReferences(self.reference_store, context, read_policy=policy).present(
            result, tool=self.tool_type)
        followup_context = self.timeline_service.render_open_memory_context(
            model_result, include_diagnostics=call.get("include_diagnostics", False))
        if (
            result.get("view") == "sources"
            and len(followup_context.encode("utf-8")) > self.tool_spec().max_result_bytes
        ):
            # The host's signed cursors and final framing also count toward its
            # transport limit. Report the failure instead of cutting evidence.
            actions = []
            for memory_id in result.get("memory_ids") or [result.get("memory_id")]:
                if not memory_id:
                    continue
                action = {"memory_id": memory_id, "view": "sources", "page_size": 1}
                if result.get("speaker_ids"):
                    action["speaker_ids"] = result["speaker_ids"]
                if result.get("conversation"):
                    action["conversation"] = result["conversation"]
                actions.append(action)
            result = {
                "ok": False,
                "backend": "memcore",
                "status": "unavailable",
                "reason": "source_page_exceeds_host_byte_budget",
                "view": "sources",
                "conversation": result.get("conversation", "current"),
                "suggested_next_actions": actions,
                "page_complete": False,
                "receipt": {
                    "operation": "open_memory",
                    "status": "unavailable",
                    "reason": "source_page_exceeds_host_byte_budget",
                },
            }
            model_result = MemoryModelReferences(self.reference_store, context, read_policy=policy).present(
                result, tool=self.tool_type)
            followup_context = self.timeline_service.render_open_memory_context(
                model_result, include_diagnostics=call.get("include_diagnostics", False))
        source_payload = model_result.get("result") if isinstance(model_result.get("result"), dict) else {}
        complete = bool(model_result.get("page_complete", source_payload.get("page_complete", True)))
        next_cursor = model_result.get("next_cursor") or source_payload.get("next_cursor")
        continuation = {"cursor": str(next_cursor)} if next_cursor else None
        if not complete and continuation is None:
            for item in source_payload.get("items") or []:
                page = item.get("result") or {}
                if page.get("next_cursor"):
                    continuation = {"cursor": page["next_cursor"]}
                    break
                if page.get("suggested_next_actions"):
                    continuation = dict(page["suggested_next_actions"][0])
                    break
        program_result = None
        if _is_program_consumer(context):
            refs = MemoryModelReferences(self.reference_store, context, read_policy=policy)
            program_payload = dict(model_result)
            if "page_complete" not in program_payload and "page_complete" in source_payload:
                program_payload["page_complete"] = bool(source_payload["page_complete"])
            if next_cursor and not program_payload.get("next_cursor"):
                program_payload["next_cursor"] = str(next_cursor)
            if not program_payload.get("sources"):
                structured_sources = refs.structured_sources(result)
                if structured_sources or result.get("view") == "sources":
                    program_payload["sources"] = structured_sources
            program_result = _memory_capability_result(program_payload)
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=followup_context,
            capability_result=program_result,
            followup_envelope=ToolFollowupEnvelope(
                content=followup_context,
                producer_bounded=bool(result.get("ok")),
                complete=complete,
                continuation=continuation,
                diagnostics={
                    "memory_id": str(result.get("memory_id") or ""),
                    "memory_ids": list(result.get("memory_ids") or []),
                    "view": str(result.get("view") or ""),
                    "status": str(result.get("status") or ""),
                },
            ),
            state_updates={
                "open_memory": {
                    "backend": str(result.get("backend") or ""),
                    "status": str(result.get("status") or ""),
                    "reason": str(result.get("reason") or ""),
                    "memory_id": str(result.get("memory_id") or ""),
                    "memory_ids": list(result.get("memory_ids") or []),
                    "view": str(result.get("view") or ""),
                }
            },
            trace_receipt=dict(result.get("receipt") or {}) or None,
        )


class ListMemoryConversationsToolHandler(BaseToolHandler):
    tool_type = "list_memory_conversations"

    def __init__(self, *, read_policy_provider: Callable[[], Any]) -> None:
        self.read_policy_provider = read_policy_provider
        self.reference_store = None

    def tool_spec(self):
        return LIST_MEMORY_CONVERSATIONS_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        return {str(key): item for key, item in value.items() if not str(key).startswith("_tool_")}

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        policy = self.read_policy_provider()
        if policy is None:
            return _memory_rejection(self.tool_type, "unavailable", "memory_read_policy_unavailable", context=context)
        if set(call) - {"type", "cursor", "limit"}:
            return _memory_rejection(self.tool_type, "invalid_arguments", context=context)
        references = MemoryModelReferences(self.reference_store, context, read_policy=policy)
        try:
            call = references.resolve_call(call, tool=self.tool_type)
        except ValueError as error:
            return _memory_rejection(self.tool_type, "unknown", str(error), context=context)
        result = policy.list_conversations(
            context=context, cursor=call.get("cursor", ""), limit=call.get("limit", 20),
        )
        model_result = references.present(result, tool=self.tool_type)
        content = "【可读记忆会话】\n" + json.dumps(model_result, ensure_ascii=False, sort_keys=True)
        next_cursor = str(model_result.get("next_cursor") or "")
        return ToolExecutionResult(
            tool_type=self.tool_type,
            followup_context=content,
            capability_result=_memory_capability_result(model_result) if _is_program_consumer(context) else None,
            followup_envelope=ToolFollowupEnvelope(
                content=content, producer_bounded=True, complete=not bool(next_cursor),
                continuation={"cursor": next_cursor} if next_cursor else None,
                diagnostics={"status": str(result.get("status") or "")},
            ),
        )
