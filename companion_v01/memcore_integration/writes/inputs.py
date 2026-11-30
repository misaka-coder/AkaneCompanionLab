"""Prepare source, author and reference facts for existing memory writes."""

from __future__ import annotations

from companion_v01.skills.requested import WORKBENCH_REQUESTED_SKILLS, stored_requested_skills
from companion_v01.channels.desktop.workbench.memory_requests import WORKBENCH_REQUESTED_MEMORIES, stored_requested_memories

import hashlib
import json
import logging
import re
import time
from typing import Any

from ...store import normalize_character_pack_id


# Mention lists only read the first N inputs; unusable or duplicate entries
# later in the list do not extend that budget.
_MENTION_LIST_LIMIT = 16

# Stored mention ids and display names keep at most this many characters.
_MENTION_TEXT_LIMIT = 160


def _normalize_mention_list(
    raw_mentions: object,
    *,
    dedupe: bool = True,
    include_assistant: bool = True,
) -> list[dict[str, Any]]:
    """Project raw @ entries into the stored mention shape.

    Every caller shares "read the first 16 inputs, drop unusable entries,
    truncate id and display name", but two output differences are real and
    stay visible here: the top-level addressing list keeps duplicates, and
    ``mentioned_actors`` carries no ``is_assistant`` flag.
    """

    mentions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in list(raw_mentions or [])[:_MENTION_LIST_LIMIT]:
        if not isinstance(raw, dict):
            continue
        actor_id = str(raw.get("actor_id") or "").strip()[:_MENTION_TEXT_LIMIT]
        if not actor_id:
            continue
        if dedupe:
            if actor_id in seen_ids:
                continue
            seen_ids.add(actor_id)
        mention: dict[str, Any] = {
            "actor_id": actor_id,
            "display_name": str(raw.get("display_name") or "").strip()[:_MENTION_TEXT_LIMIT],
        }
        if include_assistant:
            mention["is_assistant"] = bool(raw.get("is_assistant"))
        mentions.append(mention)
    return mentions


def _project_forward_references(value: object) -> list[dict[str, Any]]:
    """Project only model-relevant merged-forward evidence into MemCore."""

    references: list[dict[str, Any]] = []
    for raw in list(value or []) if isinstance(value, (list, tuple)) else []:
        if not isinstance(raw, dict):
            continue
        entry = {
            key: raw[key]
            for key in ("source_part_id", "forward_id", "ok", "status", "reason", "node_count")
            if key in raw
        }
        nodes: list[dict[str, Any]] = []
        for raw_node in list(raw.get("nodes") or []):
            if not isinstance(raw_node, dict):
                continue
            node = {
                key: raw_node[key]
                for key in (
                    "index",
                    "actor_id",
                    "actor_display_name",
                    "text",
                    "timestamp",
                    "message_id",
                    "attachment_count",
                )
                if key in raw_node
            }
            mentions = _normalize_mention_list(raw_node.get("mentions"))
            if mentions:
                node["mentions"] = mentions
            nodes.append(node)
        entry["nodes"] = nodes
        references.append(entry)
    return references


class MemcoreInputAssemblyMixin:
    def _question_answer_reference(self, record: dict[str, Any]) -> dict[str, str]:
        """Bind only newly written answer displays, using the domain row's scope."""
        from ..projection.renderers import question_answer_data
        from ...tools.protocol.references import object_reference

        store = self.reference_store
        data = question_answer_data(str(record.get("content") or ""))
        names = ("profile_user_id", "session_id", "character_pack_id")
        if store is None or data is None or not all(name in record for name in names):
            return {}
        # The raw host row retains QuestionService coordinates. The enclosing
        # memory_scope decorator may normalize the MemCore namespace separately.
        coordinates = {name: record[name] for name in names}
        reference = object_reference(store, kind="question", identifier=data["question_id"], coordinates=coordinates)
        return {"question_answer_reference": reference}

    def _build_timeline_input(
        self,
        *,
        role: str,
        record: dict[str, Any],
        actor_stable_id: str = "",
        actor_display_name: str = "",
        observed: bool = False,
        target_actor_id: str = "",
        target_actor_display_name: str = "",
        turn_role: str | None,
        external_event: dict[str, Any] | None = None,
    ) -> Any:
        memcore = self._memcore_module or self._import_memcore()
        raw = dict(record or {})
        source_id = str(raw.get("source_id") or "").strip()
        timestamp = int(raw.get("timestamp") or time.time())
        metadata = raw.get("memory_metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        index_in_vector = bool(raw.get("index_in_vector", True))
        is_standalone = turn_role is None
        is_external_event = external_event is not None
        if external_event is not None:
            event_type = self._kind_suffix(external_event.get("event_type"), fallback="external")
            source = str(external_event.get("source") or "").strip()
            fields = dict(external_event.get("data") or {})
            payload = dict(fields)
            if source:
                payload["source"] = source
            semantic_text = memcore.render_external_event_text(
                event_type=event_type,
                fields=fields,
                source=source,
            )
            kind = f"event.{event_type}"
            origin = memcore.EntryOrigin.ENVIRONMENT
            compatibility_role = kind
            metadata = metadata or self._external_event_metadata(external_event)
        else:
            content = str(raw.get("content") or "")
            semantic_text = content
            payload = {"text": content}
            channel = str(raw.get("channel") or metadata.get("channel") or "")
            if role == "user" and channel in {"desktop", "qq_private", "qq_group"}:
                payload["channel"] = channel
            message_id = str(raw.get("source_message_id") or raw.get("message_id") or "").strip()[:160]
            if message_id:
                payload["message_id"] = message_id
            forward_references = raw.get("forward_references")
            if not forward_references and isinstance(metadata, dict):
                forward_references = metadata.get("forward_references")
            projected_forwards = _project_forward_references(forward_references)
            if projected_forwards:
                payload["forward_references"] = projected_forwards
            addressing = raw.get("message_addressing")
            if isinstance(addressing, dict) and addressing:
                reply_reference = addressing.get("reply_reference")
                if isinstance(reply_reference, dict) and any(
                    str(reply_reference.get(key) or "").strip()
                    for key in ("actor_id", "message_id", "excerpt")
                ):
                    payload["reply_reference"] = {
                        "actor_id": str(reply_reference.get("actor_id") or "").strip()[:160],
                        "actor_display_name": str(
                            reply_reference.get("actor_display_name") or ""
                        ).strip()[:160],
                        "message_id": str(reply_reference.get("message_id") or "").strip()[:160],
                        "excerpt": str(reply_reference.get("excerpt") or "").strip()[:1000],
                    }
                    try:
                        reply_timestamp = int(float(reply_reference.get("timestamp") or 0))
                    except (TypeError, ValueError):
                        reply_timestamp = 0
                    if reply_timestamp > 0:
                        payload["reply_reference"]["timestamp"] = reply_timestamp
                    conversation_kind = str(reply_reference.get("conversation_kind") or "").strip()[:32]
                    conversation_id = str(reply_reference.get("conversation_id") or "").strip()[:160]
                    if conversation_kind:
                        payload["reply_reference"]["conversation_kind"] = conversation_kind
                    if conversation_id:
                        payload["reply_reference"]["conversation_id"] = conversation_id
                    try:
                        attachment_count = max(0, int(reply_reference.get("attachment_count") or 0))
                    except (TypeError, ValueError):
                        attachment_count = 0
                    if attachment_count > 0:
                        payload["reply_reference"]["attachment_count"] = attachment_count
                    reply_mentions = _normalize_mention_list(reply_reference.get("mentions"))
                    if reply_mentions:
                        payload["reply_reference"]["mentions"] = reply_mentions
                additional_mentions = _normalize_mention_list(
                    addressing.get("mentions"),
                    include_assistant=False,
                )
                if additional_mentions:
                    payload["mentioned_actors"] = additional_mentions
            if role == "assistant":
                kind = "message.assistant" if is_standalone else "message.assistant.intermediate"
                origin = memcore.EntryOrigin.ASSISTANT
                compatibility_role = "assistant"
            else:
                kind = "message.user.observed" if observed else "message.user"
                origin = memcore.EntryOrigin.USER
                compatibility_role = "user.observed" if observed else "user"
        has_memory_annotation = self._has_memory_annotation(metadata)
        retrieval_policy = (
            memcore.RetrievalPolicy.NEVER
            if role == "assistant" or (is_standalone and not index_in_vector)
            else memcore.RetrievalPolicy.EXPLICIT
            if is_standalone and is_external_event
            else memcore.RetrievalPolicy.AUTO
        )
        retrieval_visibility = (
            memcore.RetrievalVisibility.NEVER
            if retrieval_policy is memcore.RetrievalPolicy.NEVER
            else memcore.RetrievalVisibility.EXPLICIT
            if is_standalone and is_external_event
            else memcore.RetrievalVisibility.DEFAULT
            if is_standalone and has_memory_annotation
            else memcore.RetrievalVisibility.EXPLICIT
        )
        trace_metadata = {}
        if origin is memcore.EntryOrigin.USER and not observed:
            trace_metadata = self._question_answer_reference(raw)
            requested_skills = stored_requested_skills(metadata)
            if requested_skills:
                trace_metadata = {**trace_metadata, WORKBENCH_REQUESTED_SKILLS: requested_skills}
            requested_memories = stored_requested_memories(metadata)
            if requested_memories:
                trace_metadata = {**trace_metadata, WORKBENCH_REQUESTED_MEMORIES: requested_memories}
        return memcore.TimelineEntryInput(
            source_id=source_id,
            kind=kind,
            origin=origin,
            turn_role=turn_role,
            semantic_text=semantic_text,
            timestamp=timestamp,
            payload=payload,
            trace_metadata=trace_metadata,
            actor=(
                self._build_actor(actor_stable_id, actor_display_name) if origin is memcore.EntryOrigin.USER else None
            ),
            target_actor=(self._build_actor(target_actor_id, target_actor_display_name) if target_actor_id else None),
            memory_metadata=metadata,
            annotation_status=(
                memcore.AnnotationStatus.ACCEPTED_HOST
                if is_standalone and has_memory_annotation and not is_external_event
                else memcore.AnnotationStatus.PLAIN
                if is_standalone and not is_external_event
                else memcore.AnnotationStatus.UNANNOTATED
            ),
            retrieval_policy=retrieval_policy,
            retrieval_visibility=retrieval_visibility,
            semanticize=bool(index_in_vector and role != "assistant"),
            compatibility_role=compatibility_role,
        )

    def _build_tool_entry_pair(self, exchange: dict[str, Any]) -> tuple[Any, Any]:
        memcore = self._memcore_module or self._import_memcore()
        tool_name = str(exchange.get("tool_name") or "unknown").strip() or "unknown"
        tool = self._kind_segment(tool_name, fallback="unknown")
        prefix = str(exchange.get("source_id_prefix") or "").strip()
        effective_ts = int(exchange.get("timestamp") or time.time())
        correlation_id = str(exchange.get("tool_call_id") or "").strip()
        if not correlation_id:
            correlation_id = (
                "call_"
                + hashlib.sha256(f"{tool}|{prefix}|{effective_ts}".encode("utf-8", errors="ignore")).hexdigest()[:16]
            )
        tool_input = exchange.get("tool_input")
        result = exchange.get("result")
        retention_anchor = exchange.get("retention_anchor")
        source = str(exchange.get("source") or "").strip()
        common = {
            "correlation_id": correlation_id,
            "memory_metadata": {},
            "retrieval_policy": memcore.RetrievalPolicy.EXPLICIT,
            "retrieval_visibility": memcore.RetrievalVisibility.EXPLICIT,
            "semanticize": True,
        }
        action = memcore.TimelineEntryInput(
            source_id=f"{prefix}:tool_use" if prefix else "",
            kind=f"tool.{tool}.call",
            origin=memcore.EntryOrigin.ASSISTANT,
            turn_role=memcore.TurnRole.ACTION,
            semantic_text=memcore.render_tool_use_text(tool_input=tool_input),
            timestamp=effective_ts,
            payload={"input": tool_input},
            trace_metadata={"tool_name": tool_name, "status": "running", **dict(exchange.get("action_references") or {})},
            compatibility_role=f"assistant.tool_call {tool} {correlation_id}",
            **common,
        )
        observation_trace = {
            "tool_name": tool_name,
            "status": str(exchange.get("result_status") or "success"),
            **dict(exchange.get("result_references") or {}),
        }
        if isinstance(retention_anchor, dict) and retention_anchor:
            observation_trace["retention_anchor"] = dict(retention_anchor)
        if hint := exchange.get("compact_failure_hint"):
            observation_trace["compact_failure_hint"] = hint
        observation = memcore.TimelineEntryInput(
            source_id=f"{prefix}:tool_result" if prefix else "",
            kind=f"tool.{tool}.result",
            origin=memcore.EntryOrigin.ENVIRONMENT,
            turn_role=memcore.TurnRole.OBSERVATION,
            semantic_text=memcore.render_tool_result_text(result=result, source=source),
            timestamp=effective_ts + 1,
            payload={"output": result, "source": source},
            trace_metadata=observation_trace,
            compatibility_role=f"tool.{tool} {correlation_id}",
            **common,
        )
        return action, observation

    @staticmethod
    def _validate_tool_batch_prepared(prepared: list[tuple[Any, Any]], *, operation: str) -> None:
        """Reject whole-batch violations before any entry is appended.

        Appends are per-entry in the store; duplicate correlation/source ids would
        only fail on the second append, leaving a partial batch behind. Validating
        up front keeps the batch all-or-nothing for construction-visible problems.
        """
        action_by_correlation: dict[str, str] = {}
        source_ids: set[str] = set()
        for action, observation in prepared:
            correlation = str(getattr(action, "correlation_id", "") or "").strip()
            if correlation:
                if correlation in action_by_correlation:
                    raise ValueError("duplicate_tool_call_id_in_batch")
                action_by_correlation[correlation] = str(action.source_id or "")
            for entry in (action, observation):
                source_id = str(getattr(entry, "source_id", "") or "").strip()
                if source_id and source_id in source_ids:
                    raise ValueError("duplicate_tool_entry_source_id_in_batch")
                if source_id:
                    source_ids.add(source_id)

    def _build_actor(self, stable_id: str, display_name: str = "") -> Any | None:
        actor_id = str(stable_id or "").strip()
        if not actor_id:
            return None
        memcore = self._memcore_module or self._import_memcore()
        return memcore.Actor(
            stable_id=actor_id[:160],
            display_name=str(display_name or "").strip()[:160],
        )


logger = logging.getLogger("akane.engine")

class InputRecordHostMixin:
    @staticmethod
    def _pop_user_memory_source_id(
        payload: dict[str, Any],
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        memory_role: str = "user",
    ) -> str:
        raw_idempotency_key = payload.pop("memory_idempotency_key", "")
        if not isinstance(raw_idempotency_key, str) or not raw_idempotency_key.strip():
            return ""
        source_material = json.dumps(
            {
                "profile_user_id": str(profile_user_id),
                "session_id": str(session_id),
                "character_pack_id": normalize_character_pack_id(character_pack_id),
                "memory_idempotency_key": raw_idempotency_key.strip(),
                "role": str(memory_role or "user").strip() or "user",
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(source_material.encode("utf-8", errors="ignore")).hexdigest()
        return f"plugin-event:{digest}"

    @staticmethod
    def _pop_plugin_external_event(
        payload: dict[str, Any],
        *,
        event_allowed: bool,
    ) -> dict[str, Any] | None:
        raw = payload.pop("plugin_external_event", None)
        if not event_allowed or not isinstance(raw, dict) or "data" not in raw:
            return None
        event_type = str(raw.get("event_type") or "").strip().lower()
        source = str(raw.get("source") or "").strip()
        if re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,119}", event_type) is None or not source:
            return None
        try:
            data = json.loads(json.dumps(raw["data"], ensure_ascii=False, allow_nan=False))
        except (TypeError, ValueError, OverflowError, RecursionError):
            return None
        return {"event_type": event_type, "source": source, "data": data}

    @staticmethod
    def _external_event_memory_metadata(event: dict[str, Any]) -> dict[str, Any]:
        _ = event
        return {}

    @staticmethod
    def _render_external_event_memory_content(event: dict[str, Any]) -> str:
        """Return the stable stored identity of one structured external event.

        ``message`` on a plugin turn request is a turn instruction and may
        improve when the plugin is upgraded. It must therefore not be the
        immutable content behind ``memory_idempotency_key``. The structured
        event is the durable stimulus; render only those facts here so the same
        event can be retried with better instructions without colliding, while
        changed event facts still fail the store's normal idempotency check.
        """

        return json.dumps(event, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2)

    @staticmethod
    def _normalize_message_addressing(
        payload: dict[str, Any],
        *,
        fallback_mode: str,
    ) -> dict[str, Any]:
        raw = payload.get("message_addressing")
        if not isinstance(raw, dict):
            return (
                {
                    "mode": "observed",
                    "trigger": "passive",
                    "addressed_to_assistant": False,
                    "explicit_assistant_mention": False,
                    "primary_target": {},
                    "mentions": [],
                }
                if fallback_mode == "observed"
                else {}
            )
        mode = str(raw.get("mode") or fallback_mode).strip().lower()
        if mode not in {"current_request", "observed"}:
            mode = fallback_mode
        trigger = str(raw.get("trigger") or "").strip()[:80]
        mentions = _normalize_mention_list(raw.get("mentions"), dedupe=False)
        addressed_to_assistant = bool(raw.get("addressed_to_assistant"))
        reply_raw = raw.get("reply_reference")
        reply_reference: dict[str, Any] = {}
        if isinstance(reply_raw, dict):
            reply_actor_id = str(reply_raw.get("actor_id") or "").strip()[:160]
            reply_actor_name = str(reply_raw.get("actor_display_name") or "").strip()[:160]
            reply_message_id = str(reply_raw.get("message_id") or "").strip()[:160]
            reply_excerpt = str(reply_raw.get("excerpt") or "").strip()[:1000]
            try:
                reply_timestamp = int(float(reply_raw.get("timestamp") or 0))
            except (TypeError, ValueError):
                reply_timestamp = 0
            reply_conversation_kind = str(reply_raw.get("conversation_kind") or "").strip()[:32]
            reply_conversation_id = str(reply_raw.get("conversation_id") or "").strip()[:160]
            try:
                reply_attachment_count = max(0, int(reply_raw.get("attachment_count") or 0))
            except (TypeError, ValueError):
                reply_attachment_count = 0
            reply_mentions = _normalize_mention_list(reply_raw.get("mentions"))
            if reply_actor_id or reply_message_id or reply_excerpt:
                reply_reference = {
                    "actor_id": reply_actor_id,
                    "actor_display_name": reply_actor_name,
                    "message_id": reply_message_id,
                    "excerpt": reply_excerpt,
                }
                if reply_timestamp > 0:
                    reply_reference["timestamp"] = reply_timestamp
                if reply_conversation_kind:
                    reply_reference["conversation_kind"] = reply_conversation_kind
                if reply_conversation_id:
                    reply_reference["conversation_id"] = reply_conversation_id
                if reply_attachment_count > 0:
                    reply_reference["attachment_count"] = reply_attachment_count
                if reply_mentions:
                    reply_reference["mentions"] = reply_mentions
        primary_raw = raw.get("primary_target")
        primary = dict(primary_raw) if isinstance(primary_raw, dict) else {}
        target_id = str(primary.get("actor_id") or "").strip()[:160]
        target_name = str(primary.get("display_name") or "").strip()[:160]
        if addressed_to_assistant:
            target_id = "assistant"
            target_name = ""
        normalized = {
            "mode": mode,
            "trigger": trigger,
            "addressed_to_assistant": addressed_to_assistant,
            "explicit_assistant_mention": bool(raw.get("explicit_assistant_mention")),
            "primary_target": {
                "actor_id": target_id,
                "display_name": target_name,
            }
            if target_id
            else {},
            "mentions": mentions,
        }
        if reply_reference:
            normalized["reply_reference"] = reply_reference
        return normalized

    @staticmethod
    def _apply_message_addressing(
        record: dict[str, Any],
        addressing: dict[str, Any],
    ) -> tuple[str, str]:
        if not addressing:
            return "", ""
        record["message_addressing"] = dict(addressing)
        if str(addressing.get("mode") or "") == "observed":
            record["kind"] = "message.user.observed"
        target = addressing.get("primary_target")
        if not isinstance(target, dict):
            return "", ""
        target_id = str(target.get("actor_id") or "").strip()
        target_name = str(target.get("display_name") or "").strip()
        if target_id:
            record["target_actor_id"] = target_id
            record["target_actor_display_name"] = target_name
        return target_id, target_name

    @staticmethod
    def _normalize_forward_references(payload: dict[str, Any]) -> list[dict[str, Any]]:
        raw_references = payload.get("forward_references")
        if not isinstance(raw_references, (list, tuple)):
            return []
        references: list[dict[str, Any]] = []
        for raw in raw_references:
            if not isinstance(raw, dict):
                continue
            nodes: list[dict[str, Any]] = []
            for raw_node in list(raw.get("nodes") or []):
                if not isinstance(raw_node, dict):
                    continue
                try:
                    index = max(0, int(raw_node.get("index") or 0))
                except (TypeError, ValueError):
                    index = 0
                try:
                    timestamp = int(float(raw_node.get("timestamp") or 0))
                except (TypeError, ValueError):
                    timestamp = 0
                try:
                    attachment_count = max(0, int(raw_node.get("attachment_count") or 0))
                except (TypeError, ValueError):
                    attachment_count = 0
                node = {
                    "index": index,
                    "actor_id": str(raw_node.get("actor_id") or "").strip(),
                    "actor_display_name": str(
                        raw_node.get("actor_display_name") or raw_node.get("actor_label") or ""
                    ).strip(),
                    "text": str(raw_node.get("text") or ""),
                }
                mentions = _normalize_mention_list(raw_node.get("mentions"))
                if mentions:
                    node["mentions"] = mentions
                message_id = str(raw_node.get("message_id") or "").strip()
                if timestamp > 0:
                    node["timestamp"] = timestamp
                if message_id:
                    node["message_id"] = message_id
                if attachment_count > 0:
                    node["attachment_count"] = attachment_count
                nodes.append(node)
            entry: dict[str, Any] = {
                "source_part_id": str(raw.get("source_part_id") or "").strip(),
                "forward_id": str(raw.get("forward_id") or "").strip(),
                "status": str(raw.get("status") or "unavailable").strip().lower(),
                "nodes": nodes,
            }
            if "ok" in raw:
                entry["ok"] = bool(raw.get("ok"))
            reason = str(raw.get("reason") or "").strip()
            if reason:
                entry["reason"] = reason
            entry["node_count"] = len(nodes)
            if entry["forward_id"] or entry["source_part_id"]:
                references.append(entry)
        return references
