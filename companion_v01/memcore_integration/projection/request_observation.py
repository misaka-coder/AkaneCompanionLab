"""Record and bind the real provider request to existing memory evidence."""

from __future__ import annotations

import logging
from typing import Any

from ...conversation.private.scope import memory_scope
from ..contracts import resolve_memcore_provider_profile
from .replay import verified_terminal_projection_replay

logger = logging.getLogger("akane.memcore")

class MemcoreRequestObservationMixin:
    @memory_scope
    def record_request_projection(
        self,
        *,
        turn_id: str,
        provider_profile: str,
        turn_messages: list[dict[str, Any]],
        history_messages: list[dict[str, Any]],
        history_message_indexes: list[int] | None = None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        audit_history_messages: list[dict[str, Any]] | None = None,
        attempt: int = 0,
        model_route: Any = "",
        system_prefix: Any = "",
        tool_schema: Any = (),
        created_at: int | None = None,
    ) -> dict[str, Any]:
        operation = "record_request_projection"
        profile = resolve_memcore_provider_profile(provider_profile)
        if not profile:
            return self._status(
                operation,
                False,
                "invalid_provider_profile",
                reason="provider_profile_unsupported",
            )
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status(operation, False, "unavailable", reason=self._reason)
        try:
            projection_input = self._memcore_module.ProjectionMessageInput
            prepared = [
                projection_input(
                    provider_profile=profile,
                    payload=dict(message.get("payload") or {}),
                    source_ids=tuple(message.get("source_ids") or ()),
                    projection_index=int(message.get("projection_index", -1)),
                    projection_status=message.get("projection_status") or "complete",
                    projection_version=int(message.get("projection_version") or 1),
                )
                for message in list(turn_messages or [])
                if isinstance(message, dict)
            ]
            if len(prepared) != len(turn_messages or []):
                return self._status(operation, False, "invalid_request", reason="turn_messages_must_be_objects")
            actual_history = [dict(message) for message in list(history_messages or [])]
            request_indexes = ([int(index) for index in history_message_indexes]
                               if history_message_indexes is not None else None)

            def terminal_replay_receipt():
                terminal_status = verified_terminal_projection_replay(
                    system=system, turn_id=str(turn_id or "").strip(), provider_profile=profile,
                    turn_messages=prepared, history_messages=actual_history,
                    history_message_indexes=request_indexes,
                )
                if not terminal_status:
                    return None
                return {
                    **self._status(operation, True, "skipped", reason="projection_turn_not_open"),
                    "turn_id": str(turn_id or "").strip(), "provider_profile": profile,
                    "turn_status": terminal_status, "recorded": False,
                }

            replay = terminal_replay_receipt()
            if replay is not None:
                return replay
            try:
                result = system.record_request_projection(
                    turn_id=str(turn_id or "").strip(),
                    provider_profile=profile,
                    turn_messages=prepared,
                    history_messages=actual_history,
                    history_message_indexes=request_indexes,
                    audit_history_messages=(
                        [dict(message) for message in list(audit_history_messages or [])]
                        if audit_history_messages is not None
                        else None
                    ),
                    attempt=int(attempt),
                    model_route=model_route,
                    system_prefix=system_prefix,
                    tool_schema=tool_schema,
                    created_at=created_at,
                )
            except Exception as exc:
                # A stop/completion can win between the read and atomic commit.
                # Recheck only this known conflict, and only accept an exact
                # terminal replay. All genuine immutable conflicts still fail.
                if str(exc) == "projection_immutable_conflict":
                    replay = terminal_replay_receipt()
                    if replay is not None:
                        return replay
                raise
            audit = result.audit
            return {
                **self._status(operation, True, "recorded"),
                "turn_id": str(audit.turn_id),
                "attempt": int(audit.attempt),
                "provider_profile": str(audit.provider_profile),
                "projection_count": len(result.projections),
                "source_ids": list(
                    dict.fromkeys(source_id for item in result.projections for source_id in item.source_ids)
                ),
                "projection_hashes": [str(item.payload_hash or "") for item in result.projections],
                "model_route_hash": str(audit.model_route_hash or ""),
                "system_prefix_hash": str(audit.system_prefix_hash or ""),
                "tool_schema_hash": str(audit.tool_schema_hash or ""),
                "history_hash": str(audit.history_hash or ""),
                "full_prefix_hash": str(audit.full_prefix_hash or ""),
                "projection_version": int(audit.projection_version),
                "media_omitted": bool(audit.media_omitted),
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore request projection failed: %s", reason)
            return self._status(operation, False, "failed", reason=reason)

    def bind_request_projection_messages(
        self,
        *,
        messages: list[dict[str, Any]],
        active_turn_id: str,
    ) -> dict[str, Any]:
        """Expose MemCore's generic source-turn binding without host grouping."""

        operation = "bind_request_projection_messages"
        if not self.available or self._memcore_module is None:
            return self._status(operation, False, "unavailable", reason=self._reason)
        binder = getattr(self._memcore_module, "bind_request_projection_messages", None)
        if not callable(binder):
            return self._status(operation, False, "unavailable", reason="request_binding_api_unavailable")
        try:
            result = binder(messages, active_turn_id=active_turn_id)
        except Exception as exc:
            logger.warning("memcore %s failed: %s", operation, exc.__class__.__name__)
            return self._status(operation, False, "failed", reason="request_binding_failed")
        if not bool(getattr(result, "ok", False)):
            return self._status(
                operation,
                False,
                str(getattr(result, "status", "rejected") or "rejected"),
                reason=str(getattr(result, "reason", "request_binding_rejected") or "request_binding_rejected"),
            )
        active_group = getattr(result, "active_group", None)
        groups = []
        for group in tuple(getattr(result, "groups", ()) or ()):
            groups.append(
                {
                    "turn_id": str(getattr(group, "turn_id", "") or ""),
                    "relation": str(getattr(group, "relation", "") or ""),
                    "request_indexes": [int(index) for index in tuple(getattr(group, "request_indexes", ()) or ())],
                }
            )
        active_messages = []
        for message in tuple(getattr(active_group, "messages", ()) or ()):
            active_messages.append(
                {
                    "payload": dict(getattr(message, "payload", {}) or {}),
                    "source_ids": list(getattr(message, "source_ids", ()) or ()),
                    "turn_id": str(getattr(message, "source_turn_id", "") or ""),
                    "projection_index": int(getattr(message, "projection_index", -1)),
                    "projection_status": str(getattr(message, "projection_status", "complete") or "complete"),
                    "projection_version": int(getattr(message, "projection_version", 0)),
                    "request_index": int(getattr(message, "request_index", -1)),
                }
            )
        return {
            **self._status(operation, True, "bound"),
            "active_turn_id": str(active_turn_id or "").strip(),
            "active_messages": active_messages,
            "active_request_indexes": [int(index) for index in tuple(active_group.request_indexes or ())],
            "groups": groups,
        }


write_logger = logging.getLogger("akane.engine")

class MemoryRequestObserverHostMixin:
    def _build_memcore_binding_observer(
        self,
        *,
        model_client: Any,
        generation_context: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        request_projection_state: dict[str, Any] | None = None,
    ) -> Any:
        if isinstance(request_projection_state, dict) and request_projection_state.get(
            "record_request_projection"
        ) is False:
            return None
        if not bool(getattr(model_client, "supports_request_observer", False)):
            return None
        manager = getattr(self, "memcore_manager", None)
        recorder = getattr(manager, "record_request_projection", None)
        binder = getattr(manager, "bind_request_projection_messages", None)
        projection_read = generation_context.get("memcore_projection_read")
        if not callable(recorder) or not callable(binder) or not isinstance(projection_read, dict):
            return None
        turn_id = str(projection_read.get("current_turn_id") or "").strip()
        current_messages = [
            dict(message)
            for message in list(projection_read.get("current_turn_messages") or [])
            if isinstance(message, dict)
        ]
        if not turn_id or not current_messages:
            return None
        frozen_turn_messages: list[dict[str, Any]] = []
        frozen_request_indexes: list[int] = []

        def observe(request: dict[str, Any]) -> dict[str, Any]:
            nonlocal frozen_turn_messages, frozen_request_indexes
            if not isinstance(request, dict):
                return {"ok": False, "status": "failed", "reason": "request_observation_invalid"}
            if isinstance(request_projection_state, dict):
                from ...tools.exposure.discovery import visible_tool_result_messages
                request_projection_state["visible_tool_history"] = visible_tool_result_messages(request.get("history_messages", []))
            persistent_messages = [
                dict(message)
                for message in list(request.get("persistent_turn_messages") or [])
                if isinstance(message, dict)
            ]
            if not frozen_turn_messages:
                if not persistent_messages:
                    return {"ok": False, "status": "failed", "reason": "persistent_turn_messages_missing"}
                if len(persistent_messages) != len(current_messages):
                    stale_frozen_turn = bool(current_messages) and all(
                        str(message.get("projection_status") or "").strip().lower() == "request_frozen"
                        for message in current_messages
                    )
                    if not stale_frozen_turn:
                        return {"ok": False, "status": "failed", "reason": "persistent_turn_count_mismatch"}
                    # An idempotently replayed stimulus can resolve to an
                    # already completed/aborted turn.  That stale turn is not
                    # writable, and its request-frozen user/tool/assistant sequence no
                    # longer has the same shape as this delivery attempt.
                    # Preserve the model reply while declining to mutate the
                    # stale projection; normal writable turns still take the
                    # strict record-and-verify path below.
                    write_logger.warning(
                        "memcore request projection skipped reason=persistent_turn_count_mismatch "
                        "projected_count=%s request_count=%s",
                        len(current_messages),
                        len(persistent_messages),
                    )
                    return {
                        "ok": True,
                        "status": "skipped",
                        "reason": "persistent_turn_count_mismatch",
                        "recorded": False,
                    }
                prepared: list[dict[str, Any]] = []
                for metadata, actual in zip(current_messages, persistent_messages):
                    actual_role = str(actual.get("role") or "").strip().lower()
                    if actual_role not in {"user", "assistant", "tool"}:
                        return {"ok": False, "status": "failed", "reason": "current_turn_role_invalid"}
                    source_ids = [
                        str(source_id or "").strip()
                        for source_id in list(metadata.get("source_ids") or [])
                        if str(source_id or "").strip()
                    ]
                    if not source_ids:
                        return {"ok": False, "status": "failed", "reason": "current_turn_source_ids_missing"}
                    prepared.append(
                        {
                            **metadata,
                            "payload": dict(actual),
                            "source_ids": source_ids,
                        }
                    )
                binding = binder(messages=prepared, active_turn_id=turn_id)
                if not isinstance(binding, dict) or not binding.get("ok"):
                    detail = str((binding or {}).get("reason") or "request_binding_failed")
                    return {
                        "ok": False,
                        "status": "failed",
                        "reason": "context_authority_failed",
                        "detail": detail,
                    }
                frozen_turn_messages = [
                    dict(message)
                    for message in list(binding.get("active_messages") or [])
                    if isinstance(message, dict)
                ]
                frozen_request_indexes = [int(index) for index in list(binding.get("active_request_indexes") or [])]
                if not frozen_turn_messages or len(frozen_request_indexes) != len(frozen_turn_messages):
                    return {
                        "ok": False,
                        "status": "failed",
                        "reason": "context_authority_failed",
                        "detail": "active_turn_binding_invalid",
                    }
            result = recorder(
                turn_id=turn_id,
                provider_profile=str(request.get("protocol") or ""),
                turn_messages=[dict(message) for message in frozen_turn_messages],
                history_messages=[dict(message) for message in persistent_messages],
                history_message_indexes=list(frozen_request_indexes),
                audit_history_messages=[
                    dict(message)
                    for message in list(request.get("audit_history_messages") or [])
                    if isinstance(message, dict)
                ],
                attempt=0,
                model_route=request.get("model_route") or {},
                system_prefix=request.get("system_prefix") or "",
                tool_schema=request.get("tool_schema") or [],
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
            )
            if isinstance(result, dict) and result.get("ok"):
                capture = getattr(manager, "capture_compaction_request", None)
                if callable(capture):
                    request["_compaction_current_source_groups"] = tuple(
                        tuple(message.get("source_ids") or ()) for message in current_messages
                    )
                    try:
                        capture(request=request, generation_context=generation_context,
                                profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id)
                    except Exception as exc:
                        # Optional background maintenance must not cancel an
                        # otherwise valid user/tool request. The next boundary
                        # can capture again; no empty summary is published.
                        write_logger.warning("memcore prefix capture failed: %s", exc.__class__.__name__)
                        generation_context["memcore_compaction_capture"] = {"status": "failed", "reason": "prefix_capture_failed"}
                if result.get("status") == "skipped" and result.get("recorded") is False:
                    receipt = {key: result.get(key) for key in (
                        "status", "reason", "recorded", "turn_id", "provider_profile", "turn_status")}
                    generation_context["memcore_request_projection"] = receipt
                    return {"ok": True, **receipt}
                if isinstance(request_projection_state, dict) and persistent_messages:
                    first_message = persistent_messages[0]
                    if str(first_message.get("role") or "").strip().lower() == "user":
                        raw_current_prompt = request.get("current_user_prompt")
                        frozen_prompt = (
                            raw_current_prompt
                            if isinstance(raw_current_prompt, str) and raw_current_prompt
                            else self._provider_message_text(first_message.get("content"))
                        )
                        if frozen_prompt:
                            if str(current_messages[0].get("turn_id") or "").startswith("working."):
                                request_projection_state["current_user_prompt"] = frozen_prompt
                            else:
                                request_projection_state.setdefault("current_user_prompt", frozen_prompt)
                            request_projection_state.setdefault("turn_id", turn_id)
                generation_context["memcore_request_projection"] = {
                    key: result.get(key)
                    for key in (
                        "status",
                        "turn_id",
                        "attempt",
                        "provider_profile",
                        "projection_count",
                        "projection_hashes",
                        "history_hash",
                        "full_prefix_hash",
                        "media_omitted",
                    )
                }
                return {"ok": True, "status": "recorded"}
            failure_reason = str((result or {}).get("reason") or "request_projection_record_failed")
            if failure_reason.startswith("projection_audit_"):
                write_logger.warning("memcore audit persistence failed reason=%s", failure_reason)
                public_reason = "audit_persistence_failed"
            else:
                # The binding above already proved that the provider-visible
                # current turn matches the authoritative MemCore projection.
                # Persisting a request audit is evidence about that request;
                # it is not permission to send it.  A recorder outage must be
                # observable, but must not cancel an otherwise valid Agent
                # decision or discard completed tool results.
                write_logger.warning("memcore request projection persistence failed reason=%s", failure_reason)
                public_reason = "request_projection_record_failed"
            failure = {
                "status": str((result or {}).get("status") or "failed"),
                "reason": public_reason,
                "detail": failure_reason,
                "delivery_status": "model_reply_preserved",
            }
            generation_context["memcore_request_projection"] = {
                "status": "degraded",
                "reason": public_reason,
                "detail": failure_reason,
            }
            generation_context["memcore_request_projection_failure"] = failure
            return {"ok": True, "status": "degraded", "reason": public_reason}

        observe.capture_compaction_context = callable(getattr(manager, "capture_compaction_request", None))
        return observe

    @staticmethod
    def _provider_message_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return ""
        image_label_prefixes = (
            "【图片来源】",
            "【屏幕时间序列",
            "[以下是图片的静态首帧",
            "[图片未能加载：",
        )
        parts: list[str] = []
        for index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            block_type = str(block.get("type") or "").strip().lower()
            if block_type in {"image_url", "input_image", "image"} or "image_url" in block:
                if parts:
                    break
                continue
            if block_type not in {"text", "input_text"}:
                continue
            text = block.get("text")
            if text is None:
                text = block.get("input_text")
            if isinstance(text, str):
                # Runtime image items attach synthetic source/screen/GIF labels
                # after the primary user_prompt text block; re-joining them into
                # current_user_prompt duplicates them on the next tool round and
                # breaks both append-only prefix caching and frozen projection
                # immutability.
                if index > 0 and parts and text.startswith(image_label_prefixes):
                    break
                parts.append(text)
        return "".join(parts)

    @staticmethod
    def _request_projection_user_prompt(
        request_projection_state: dict[str, Any] | None,
        fallback: str,
        *,
        generation_context: dict[str, Any] | None = None,
    ) -> str:
        if isinstance(generation_context, dict):
            projection = generation_context.get("memcore_projection_read")
            if isinstance(projection, dict):
                current_messages = list(projection.get("current_turn_messages") or [])
                if current_messages and isinstance(current_messages[0], dict):
                    if str(current_messages[0].get("turn_id") or "").startswith("working."):
                        return str(fallback or "")
        if isinstance(request_projection_state, dict):
            frozen = request_projection_state.get("current_user_prompt")
            if isinstance(frozen, str) and frozen:
                return frozen
        return str(fallback or "")
