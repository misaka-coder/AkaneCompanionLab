"""Read authoritative history and open-turn views with existing source isolation."""

from __future__ import annotations

import logging
from typing import Any

from services.tool_history import isolate_tool_history

from ...conversation.private.scope import memory_scope
from ...tools.protocol.names import canonical_tool_name
from ..contracts import resolve_memcore_provider_profile
from .tool_instructions import KIND as TOOL_INSTRUCTION_KIND, PREFIX as TOOL_INSTRUCTION_PREFIX, client_key, instructions_visible
from .tool_instructions import bookmark_scope_key

logger = logging.getLogger("akane.memcore")


class MemcoreProjectionsMixin:

    @staticmethod
    def _serialize_context_projection(
        projection: Any,
        *,
        projection_messages: list[Any] | None = None,
        has_compact_history: bool | None = None,
        tool_instruction_client_mode: str = "",
        bookmark_scope: str = "",
    ) -> dict[str, Any]:
        selected = list(projection.messages) if projection_messages is None else list(projection_messages)
        selected = [message for message in selected if instructions_visible(message.source_ids,
            generation=int(projection.compaction_generation), client_mode=tool_instruction_client_mode,
            bookmark_scope=bookmark_scope)]
        messages = [
            {
                "turn_id": str(message.turn_id or ""),
                "payload": dict(message.payload),
                "source_ids": list(message.source_ids),
                "payload_hash": str(message.payload_hash or ""),
                "projection_status": str(message.projection_status),
                "projection_index": int(message.projection_index),
                "projection_version": int(message.projection_version),
            }
            for message in selected
        ]
        validation = isolate_tool_history([message["payload"] for message in messages])
        history_validation = {}
        stable_prefix_hash = str(projection.stable_prefix_hash or "")
        if len(selected) != len(projection.messages if projection_messages is None else projection_messages):
            from memcore import stable_projection_hash
            stable_prefix_hash = stable_projection_hash([message["payload"] for message in messages])
        if validation.issues:
            from memcore import stable_projection_hash

            safe_messages = []
            for payload, index in zip(validation.messages, validation.source_indexes):
                message = dict(messages[index])
                if payload != message["payload"]:
                    message.update(payload=payload, payload_hash=stable_projection_hash(payload),
                                   projection_status="canonical_fallback")
                safe_messages.append(message)
            messages = safe_messages
            stable_prefix_hash = stable_projection_hash(validation.messages)
            history_validation = {"status": "isolated", "issue_count": len(validation.issues),
                                  "issues": validation.issues[:100]}
            logger.warning("memcore tool projection isolated: issues=%s", len(validation.issues))
        source_ids = list(dict.fromkeys(source_id for message in messages for source_id in message["source_ids"]))
        compact = (
            bool(getattr(projection, "has_compact_history", False))
            if has_compact_history is None
            else bool(has_compact_history)
        )
        return {
            "provider_profile": str(projection.provider_profile),
            "messages": messages,
            "payloads": [dict(message["payload"]) for message in messages],
            "source_ids": source_ids,
            "message_count": len(messages),
            "source_count": len(source_ids),
            "stable_prefix_hash": stable_prefix_hash,
            "projection_version": int(projection.projection_version),
            "compaction_generation": int(projection.compaction_generation),
            "projection_generation": int(projection.projection_generation),
            "has_compact_history": compact,
            "has_compact_arguments_history": bool(compact and getattr(projection, "has_compact_arguments_history", False)),
            **({"history_validation": history_validation} if history_validation else {}),
        }

    @memory_scope
    def build_context_projection(
        self,
        *,
        provider_profile: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        tool_instruction_client_mode: str = "",
    ) -> dict[str, Any]:
        operation = "build_context_projection"
        profile = resolve_memcore_provider_profile(provider_profile)
        if not profile:
            return {
                **self._status(operation, False, "invalid_provider_profile", reason="provider_profile_unsupported"),
                "provider_profile": "",
                "messages": [],
                "payloads": [],
                "source_ids": [],
                "stable_prefix_hash": "",
                "projection_version": 0,
                "compaction_generation": 0,
                "projection_generation": 0,
            }
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return {
                **self._status(operation, False, "unavailable", reason=self._reason),
                "provider_profile": profile,
                "messages": [],
                "payloads": [],
                "source_ids": [],
                "stable_prefix_hash": "",
                "projection_version": 0,
                "compaction_generation": 0,
                "projection_generation": 0,
            }
        try:
            projection = system.build_context_projection(provider_profile=profile)
            return {
                **self._status(operation, True, "ok"),
                **self._serialize_context_projection(projection, tool_instruction_client_mode=tool_instruction_client_mode,
                                                     bookmark_scope=bookmark_scope_key(system.namespace)),
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore context projection failed: %s", reason)
            return {
                **self._status(operation, False, "failed", reason=reason),
                "provider_profile": profile,
                "messages": [],
                "payloads": [],
                "source_ids": [],
                "stable_prefix_hash": "",
                "projection_version": 0,
                "compaction_generation": 0,
                "projection_generation": 0,
            }

    @memory_scope
    def build_open_turn_projection(
        self,
        *,
        turn_id: str,
        provider_profile: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        tool_instruction_client_mode: str = "",
    ) -> dict[str, Any]:
        operation = "build_open_turn_projection"
        profile = resolve_memcore_provider_profile(provider_profile)
        normalized_turn_id = str(turn_id or "").strip()
        if not profile or not normalized_turn_id:
            return {
                **self._status(
                    operation,
                    False,
                    "invalid",
                    reason="provider_profile_unsupported" if not profile else "turn_id_required",
                ),
                "provider_profile": profile,
                "turn_id": normalized_turn_id,
                "messages": [],
                "payloads": [],
                "source_ids": [],
            }
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return {
                **self._status(operation, False, "unavailable", reason=self._reason),
                "provider_profile": profile,
                "turn_id": normalized_turn_id,
                "messages": [],
                "payloads": [],
                "source_ids": [],
            }
        try:
            focused_builder = getattr(system, "build_open_turn_projection", None)
            if callable(focused_builder):
                projection = focused_builder(
                    turn_id=normalized_turn_id,
                    provider_profile=profile,
                )
                projection_messages = list(projection.messages)
            else:
                projection = system.build_context_projection(provider_profile=profile)
                projection_messages = [
                    message
                    for message in projection.messages
                    if str(message.turn_id or "") == normalized_turn_id
                ]
            return {
                **self._status(operation, True, "ok"),
                "turn_id": normalized_turn_id,
                **self._serialize_context_projection(
                    projection,
                    projection_messages=projection_messages,
                    tool_instruction_client_mode=tool_instruction_client_mode,
                    bookmark_scope=bookmark_scope_key(system.namespace),
                ),
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore open turn projection failed: %s", reason)
            return {
                **self._status(operation, False, "failed", reason=reason),
                "provider_profile": profile,
                "turn_id": normalized_turn_id,
                "messages": [],
                "payloads": [],
                "source_ids": [],
            }

    @memory_scope
    def build_context_surface(
        self,
        *,
        provider_profile: str,
        current_source_id: str = "",
        active_turn_id: str = "",
        active_turn_messages: list[dict[str, Any]] | None = None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        tool_instruction_client_mode: str = "",
        custom_prompts=None,
    ) -> dict[str, Any]:
        """Expose the same stable Context Contract used by external hosts."""

        operation = "build_context_surface"
        profile = resolve_memcore_provider_profile(provider_profile)
        if not profile:
            return {
                **self._status(operation, False, "invalid_provider_profile", reason="provider_profile_unsupported"),
                "version": "context_surface_v1",
                "provider_profile": "",
                "history_messages": [],
                "current_message": None,
                "active_turn_messages": [],
                "projection_hash": "",
                "projection_generation": 0,
                "diagnostics": [],
            }
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return {
                **self._status(operation, False, "unavailable", reason=self._reason),
                "version": "context_surface_v1",
                "provider_profile": profile,
                "history_messages": [],
                "current_message": None,
                "active_turn_messages": [],
                "projection_hash": "",
                "projection_generation": 0,
                "diagnostics": [],
            }
        try:
            surface_builder = getattr(system, "build_context_surface", None)
            if not callable(surface_builder):
                logger.error("memcore context surface unavailable reason=context_surface_contract_missing")
                return {
                    **self._status(
                        operation,
                        False,
                        "unavailable",
                        reason="context_surface_contract_missing",
                    ),
                    "version": "context_surface_v1",
                    "provider_profile": profile,
                    "history_messages": [],
                    "current_message": None,
                    "active_turn_messages": [],
                    "projection_hash": "",
                    "projection_generation": 0,
                    "diagnostics": [],
                }
            hidden_turn_id = str(active_turn_id or "").strip() if not current_source_id else ""
            preference_generation, preference_tail, preference_scope = None, "", ""
            if custom_prompts is not None and tool_instruction_client_mode == "desktop_pet":
                preference_generation, preference_tail = self._reconcile_custom_prompts(
                    system, custom_prompts, source_id=current_source_id, active_turn_id=hidden_turn_id)
                preference_scope = custom_prompts.scope_key
            hidden_sources = set()
            if hidden_turn_id:
                # The focused public projection validates the open owner and
                # retains source ownership even after working compaction.
                focused = system.build_open_turn_projection(turn_id=hidden_turn_id, provider_profile=profile)
                hidden_sources = {source for message in focused.messages for source in message.source_ids}
            surface = surface_builder(
                session_id=session_id,
                provider_profile=profile,
                current_source_id=str(current_source_id or "").strip() or None,
                active_turn_messages=tuple(active_turn_messages or ()),
            )

            result = {
                **self._status(operation, True, "ok"),
                **surface.as_dict(),
                "messages": [dict(message) for message in surface.messages],
            }
            if hidden_turn_id:
                result = split_hidden_turn_surface(result, turn_id=hidden_turn_id, source_ids=hidden_sources)
            store = getattr(system, "store", None)
            get_gens = getattr(store, "get_conversation_generations", None)
            if callable(get_gens):
                generation = int(get_gens(namespace=system.namespace)[0])
            else:
                generation = int(result.get("compaction_generation") or 0)
            if preference_generation is not None and preference_generation != generation:
                raise ValueError("custom_prompt_generation_changed")  # projection reader retries a fresh snapshot
            result = filter_tool_instruction_surface(result, generation=generation,
                client_mode=tool_instruction_client_mode, bookmark_scope=bookmark_scope_key(system.namespace),
                custom_prompt_scope=preference_scope)
            if preference_tail:
                result["custom_prompt_tail"] = preference_tail
            result = isolate_context_surface(result)
            if result.get("history_validation"):
                logger.warning("memcore context history isolated: issues=%s",
                               result["history_validation"]["issue_count"])
            result["open_turn_loaded_capabilities"] = _open_turn_loaded_capabilities(
                system,
                turn_id=str(result.get("current_turn_id") or ""),
                client_mode=tool_instruction_client_mode,
                surface=result,
            )
            return result
        except Exception as exc:
            logger.warning("memcore context surface failed error_type=%s", exc.__class__.__name__)
            return {
                **self._status(operation, False, "failed", reason="context_surface_build_failed"),
                "version": "context_surface_v1",
                "provider_profile": profile,
                "history_messages": [],
                "current_message": None,
                "active_turn_messages": [],
                "projection_hash": "",
                "projection_generation": 0,
                "diagnostics": [],
            }




    @memory_scope
    def compare_context_projection(
        self,
        *,
        provider_profile: str,
        actual_history_messages: list[dict[str, Any]],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        exclude_source_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        operation = "compare_context_projection"
        projection = self.build_context_projection(
            provider_profile=provider_profile,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if not projection.get("ok"):
            return {
                **self._status(
                    operation,
                    False,
                    str(projection.get("status") or "failed"),
                    reason="projection_unavailable",
                ),
                "provider_profile": str(projection.get("provider_profile") or ""),
                "projection_hash": "",
                "actual_history_hash": "",
                "strict_prefix": False,
                "first_divergence_index": -1,
                "divergence_reason": "projection_unavailable",
                "source_ids": [],
            }
        try:
            excluded = {
                str(source_id or "").strip()
                for source_id in list(exclude_source_ids or [])
                if str(source_id or "").strip()
            }
            projected_messages = [
                dict(message.get("payload") or {})
                for message in list(projection.get("messages") or [])
                if not excluded.intersection(str(item or "") for item in list(message.get("source_ids") or []))
            ]
            projected_source_ids = list(
                dict.fromkeys(
                    str(source_id or "")
                    for message in list(projection.get("messages") or [])
                    if not excluded.intersection(str(item or "") for item in list(message.get("source_ids") or []))
                    for source_id in list(message.get("source_ids") or [])
                    if str(source_id or "")
                )
            )
            actual = [dict(message) for message in list(actual_history_messages or [])]
            stable_hash = self._memcore_module.stable_projection_hash
            canonical_bytes = self._memcore_module.canonical_json_bytes
            strict_prefix = bool(self._memcore_module.is_strict_message_prefix(projected_messages, actual))
            divergence_index = -1
            divergence_reason = ""
            for index, (expected, observed) in enumerate(zip(projected_messages, actual)):
                if canonical_bytes(expected) != canonical_bytes(observed):
                    divergence_index = index
                    divergence_reason = "message_mismatch"
                    break
            if divergence_index < 0 and len(projected_messages) > len(actual):
                divergence_index = len(actual)
                divergence_reason = "actual_history_missing_projection_suffix"
            elif divergence_index < 0 and len(projected_messages) < len(actual):
                divergence_index = len(projected_messages)
                divergence_reason = "actual_history_has_extra_suffix"
            return {
                **self._status(operation, True, "match" if strict_prefix else "diverged"),
                "provider_profile": str(projection.get("provider_profile") or ""),
                "projection_hash": str(stable_hash(projected_messages)),
                "actual_history_hash": str(stable_hash(actual)),
                "strict_prefix": strict_prefix,
                "first_divergence_index": divergence_index,
                "divergence_reason": divergence_reason,
                "projection_message_count": len(projected_messages),
                "actual_history_message_count": len(actual),
                "source_ids": projected_source_ids,
                "source_count": len(projected_source_ids),
                "compaction_generation": int(projection.get("compaction_generation") or 0),
                "projection_generation": int(projection.get("projection_generation") or 0),
            }
        except Exception as exc:
            logger.warning("memcore projection shadow comparison failed: %s", exc.__class__.__name__)
            return {
                **self._status(operation, False, "failed", reason="comparison_failed"),
                "provider_profile": str(projection.get("provider_profile") or ""),
                "projection_hash": "",
                "actual_history_hash": "",
                "strict_prefix": False,
                "first_divergence_index": -1,
                "divergence_reason": "comparison_failed",
                "source_ids": [],
            }



def split_hidden_turn_surface(surface, *, turn_id, source_ids):
    """Place the owned suffix after a request-local hidden stimulus exactly once.

    A source-less core surface labels every durable message as history. Use
    the open turn's authoritative sources to move the entire timeline suffix,
    including interleaved independent material, without copying or reordering it.
    """
    from memcore import stable_projection_hash

    history = list(surface.get("history_messages") or [])
    groups = list(surface.get("message_source_ids") or [])[:len(history)]
    if len(groups) != len(history) or not source_ids <= {source for group in groups for source in group}:
        raise ValueError("hidden_turn_projection_incomplete")
    boundary = next((index for index, group in enumerate(groups) if source_ids.intersection(group)), len(history))
    result = {**surface, "current_turn_id": turn_id, "history_messages": history[:boundary],
              "active_turn_messages": [*history[boundary:], *list(surface.get("active_turn_messages") or [])]}
    # Concatenated messages and their source/metadata positions stay identical.
    result["projection_hash"] = stable_projection_hash({key: result.get(key) for key in (
        "version", "provider_profile", "history_messages", "current_message", "active_turn_messages")})
    return result


def filter_tool_instruction_surface(surface, *, generation, client_mode, bookmark_scope="", custom_prompt_scope=""):
    """Keep aligned source/metadata groups while expiring only temporary instructions."""
    history = list(surface.get("history_messages") or [])
    current = surface.get("current_message")
    active = list(surface.get("active_turn_messages") or [])
    messages = [*history, *([current] if current is not None else []), *active]
    groups = list(surface.get("message_source_ids") or [])
    keep = [index for index, group in enumerate(groups)
            if instructions_visible(group, generation=generation, client_mode=client_mode, bookmark_scope=bookmark_scope,
                                    custom_prompt_scope=custom_prompt_scope)]
    if len(keep) == len(groups):
        return surface
    if len(groups) != len(messages):
        raise ValueError("tool_instruction_projection_metadata_mismatch")
    from memcore import stable_projection_hash
    boundary = len(history) + (current is not None)
    result = {**surface,
        "history_messages": [messages[i] for i in keep if i < len(history)],
        "current_message": current if current is not None and len(history) in keep else None,
        "active_turn_messages": [messages[i] for i in keep if i >= boundary],
        "messages": [messages[i] for i in keep]}
    kept = set(keep)
    result["request_background_source_groups"] = tuple(tuple(group) for i, group in enumerate(groups) if group and i not in kept)
    for field in ("message_source_ids", "message_projection_metadata"):
        values = list(surface.get(field) or [])
        result[field] = [values[i] for i in keep]
    result["projection_hash"] = stable_projection_hash({key: result.get(key) for key in (
        "version", "provider_profile", "history_messages", "current_message", "active_turn_messages")})
    return result


def isolate_context_surface(surface):
    history = list(surface.get("history_messages") or [])
    validation = isolate_tool_history(history)
    if not validation.issues:
        return surface
    from memcore import stable_projection_hash

    result = dict(surface)
    result["history_messages"] = validation.messages
    for field in ("message_source_ids", "message_projection_metadata"):
        original = list(surface.get(field) or [])
        if original:
            result[field] = [original[index] for index in validation.source_indexes] + original[len(history):]
    if result.get("message_projection_metadata"):
        metadata = [dict(item) for item in result["message_projection_metadata"]]
        for index, original in enumerate(validation.source_indexes):
            if validation.messages[index] != history[original]:
                metadata[index]["projection_status"] = "canonical_fallback"
        result["message_projection_metadata"] = metadata
    result["messages"] = [*validation.messages,
        *([dict(result["current_message"])] if result.get("current_message") is not None else []),
        *list(result.get("active_turn_messages") or [])]
    result["projection_hash"] = stable_projection_hash({key: result.get(key) for key in (
        "version", "provider_profile", "history_messages", "current_message", "active_turn_messages")})
    result["diagnostics"] = [*list(result.get("diagnostics") or []),
                             {"status": "isolated", "reason": "incomplete_tool_history"}]
    result["history_validation"] = {"status": "isolated", "issue_count": len(validation.issues),
                                     "issues": validation.issues[:100]}
    return result


def _verbatim_visible_source_ids(surface: dict[str, Any]) -> set[str]:
    message_source_ids = list(surface.get("message_source_ids") or ())
    projection_metadata = list(surface.get("message_projection_metadata") or ())
    visible: set[str] = set()
    for idx, group in enumerate(message_source_ids):
        group_ids = [str(sid or "").strip() for sid in (group or ()) if str(sid or "").strip()]
        if len(group_ids) != 1:
            continue
        if idx < len(projection_metadata) and isinstance(projection_metadata[idx], dict):
            turn_id = str(projection_metadata[idx].get("turn_id") or "").strip()
            if turn_id.startswith("working."):
                continue
        visible.add(group_ids[0])
    return visible


def _open_turn_loaded_capabilities(
    system: Any,
    *,
    turn_id: str,
    client_mode: str,
    surface: dict[str, Any],
) -> list[dict[str, Any]]:
    """Summarize capabilities loaded in the current open turn and their surface visibility."""
    normalized_turn_id = str(turn_id or "").strip()
    if normalized_turn_id.startswith("working."):
        normalized_turn_id = normalized_turn_id[len("working."):]
    if not normalized_turn_id:
        return []
    store = getattr(system, "store", None)
    get_turn = getattr(store, "get_turn", None)
    get_turn_entries = getattr(store, "get_turn_entries", None)
    if not callable(get_turn) or not callable(get_turn_entries):
        return []
    turn = get_turn(namespace=system.namespace, turn_id=normalized_turn_id)
    turn_status = getattr(getattr(turn, "status", None), "value", getattr(turn, "status", ""))
    if turn is None or str(turn_status or "").strip().lower() != "open":
        return []
    entries = list(
        get_turn_entries(
            namespace=system.namespace,
            turn_id=normalized_turn_id,
            kinds=(TOOL_INSTRUCTION_KIND,),
        )
        or ()
    )
    if not entries:
        return []
    expected_client = client_key(client_mode)
    visible_verbatim = _verbatim_visible_source_ids(surface)
    records: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        source_id = str(getattr(entry, "source_id", "") or "").strip()
        payload = getattr(entry, "payload", None)
        if not isinstance(payload, dict):
            continue
        if source_id.startswith(TOOL_INSTRUCTION_PREFIX):
            tail = source_id[len(TOOL_INSTRUCTION_PREFIX):].split(":")
            if len(tail) != 3 or tail[1] != expected_client:
                continue
        elif client_key(str(payload.get("client_mode") or "")) != expected_client:
            continue
        is_visible = bool(source_id and source_id in visible_verbatim)
        raw_loaded = payload.get("loaded_capabilities")
        parsed_items: list[tuple[str, str, str]] = []
        if isinstance(raw_loaded, list):
            for raw_item in raw_loaded:
                if not isinstance(raw_item, dict):
                    continue
                kind = str(raw_item.get("kind") or "").strip().lower()
                item_id = str(raw_item.get("id") or "").strip()
                if kind not in {"tool", "skill"} or not item_id:
                    continue
                if kind == "tool":
                    item_id = canonical_tool_name(item_id)
                revision = str(raw_item.get("revision") or "").strip()
                parsed_items.append((kind, item_id, revision))
        else:
            capability_id = str(payload.get("capability_id") or "").strip()
            if capability_id and capability_id != "capability_bundle":
                parsed_items.append(
                    ("tool", canonical_tool_name(capability_id), "")
                )
        for kind, item_id, revision in parsed_items:
            key = (kind, item_id)
            record = records.get(key)
            if record is None:
                record = {
                    "kind": kind,
                    "id": item_id,
                    "loaded_revision": revision,
                    "visible_entries": [],
                }
                records[key] = record
            elif revision:
                record["loaded_revision"] = revision
            if is_visible:
                record["visible_entries"].append({"source_id": source_id, "revision": revision})
    results: list[dict[str, Any]] = []
    for record in records.values():
        visible_entries = record["visible_entries"]
        results.append(
            {
                "kind": record["kind"],
                "id": record["id"],
                "loaded_revision": record["loaded_revision"],
                "visible_entries": visible_entries,
                "visible_revisions": sorted({item["revision"] for item in visible_entries}),
                "visible_in_surface": bool(visible_entries),
            }
        )
    return results
