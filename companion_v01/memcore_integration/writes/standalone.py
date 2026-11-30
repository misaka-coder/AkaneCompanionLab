"""Standalone messages and events through the existing memory runtime."""

from __future__ import annotations

import logging
import time
from typing import Any

from companion_v01.channels.qq.inbound.record_ids import _passive_record_source_id

from ...conversation.private.scope import memory_scope
from ...text_utils import (
    detect_time_of_day_from_text,
    extract_semantic_tags,
    infer_time_of_day,
    timestamp_to_date_label,
)

logger = logging.getLogger("akane.memcore")

class MemcoreStandaloneWritesMixin:
    @memory_scope
    def append_standalone_message(
        self,
        record: dict[str, Any],
        *,
        role: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        actor_stable_id: str = "",
        actor_display_name: str = "",
        observed: bool = False,
        target_actor_id: str = "",
        target_actor_display_name: str = "",
    ) -> dict[str, Any]:
        """Append a message that intentionally has no model-response turn."""

        normalized_role = str(role or "").strip().lower()
        if normalized_role not in {"user", "assistant"}:
            return self._status(
                "append_standalone_message",
                False,
                "invalid_record",
                source_id=str((record or {}).get("source_id") or ""),
                reason="role_must_be_user_or_assistant",
            )
        return self._append_standalone_turn(
            operation="append_standalone_message",
            role=normalized_role,
            record=record,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            actor_stable_id=actor_stable_id,
            actor_display_name=actor_display_name,
            observed=observed,
            target_actor_id=target_actor_id,
            target_actor_display_name=target_actor_display_name,
        )

    @memory_scope
    def append_standalone_event(
        self,
        event: dict[str, Any],
        *,
        source_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        timestamp: int = 0,
        turn_id: str = "",
    ) -> dict[str, Any]:
        """Append an external event, optionally into an already-open host turn."""

        operation = "append_standalone_event"
        normalized_source_id = str(source_id or "").strip()
        if not normalized_source_id:
            return self._status(operation, False, "invalid_event", reason="source_id_required")
        if not isinstance(event, dict) or not str(event.get("event_type") or "").strip():
            return self._status(
                operation,
                False,
                "invalid_event",
                source_id=normalized_source_id,
                reason="event_type_required",
            )
        fields = event.get("fields")
        if not isinstance(fields, dict):
            return self._status(
                operation,
                False,
                "invalid_event",
                source_id=normalized_source_id,
                reason="event_fields_must_be_object",
            )
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status(
                operation,
                False,
                "unavailable",
                source_id=normalized_source_id,
                reason=self._reason,
            )
        effective_timestamp = int(timestamp or time.time())
        try:
            entry = self._build_timeline_input(
                role="event",
                record={
                    "source_id": normalized_source_id,
                    "timestamp": effective_timestamp,
                    "memory_metadata": {},
                    "index_in_vector": True,
                },
                turn_role="intermediate" if turn_id else None,
                external_event={
                    "event_type": str(event.get("event_type") or "").strip(),
                    "source": str(event.get("source") or "").strip(),
                    "data": {str(key): str(value) for key, value in fields.items()},
                },
            )
            written = (system.append_entry(entry, turn_id=turn_id)
                       if turn_id else system.append_standalone_entry(entry))
            return self._status(
                operation,
                True,
                "recorded",
                source_id=str(written.source_id or normalized_source_id),
                index_status=str(written.index_status or ""),
            )
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(
                operation,
                False,
                "failed",
                source_id=normalized_source_id,
                reason=reason,
            )

    @memory_scope
    def append_completion_boundary_event(
        self,
        event: dict[str, Any],
        *,
        source_id: str,
        turn_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        timestamp: int = 0,
    ) -> dict[str, Any]:
        """Record a host completion display once, without weakening general writes.

        A retry may read an identical boundary even after its turn has closed;
        it never appends to a closed turn. Timestamps describe the first write,
        not the retry, and are deliberately not part of the identity check.
        """
        operation = "append_completion_boundary_event"
        sid = str(source_id or "").strip()
        tid = str(turn_id or "").strip()
        if not sid or not tid:
            return self._status(operation, False, "invalid_event", source_id=sid,
                                reason="source_id_and_turn_id_required")
        if (not isinstance(event, dict)
                or event.get("event_type") != "task.work.completed"
                or event.get("source") != "host.jobs"
                or not isinstance(event.get("fields"), dict)):
            return self._status(operation, False, "invalid_event", source_id=sid,
                                reason="host_job_completion_boundary_required")
        system = self._get_system_or_none(
            operation=operation, profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id,
        )
        if system is None or self._store is None:
            return self._status(operation, False, "unavailable", source_id=sid,
                                reason=self._reason or "memcore_store_unavailable")
        try:
            entry = self._build_timeline_input(
                role="event",
                record={"source_id": sid, "timestamp": int(timestamp or time.time()),
                        "memory_metadata": {}, "index_in_vector": True},
                turn_role="intermediate",
                external_event={"event_type": "task.work.completed", "source": "host.jobs",
                                "data": {str(key): str(value)
                                         for key, value in event["fields"].items()}},
            )
            # Keep the check and first append in the manager's existing write lock.
            # A global source id can already belong to another hard namespace.
            with self._lock:
                existing = system.store.get_record_by_source_id(sid)
                if existing is not None:
                    if not self._record_belongs_to_namespace(existing, system.namespace):
                        return self._status(operation, False, "conflict", source_id=sid,
                                            reason="source_id_owned_by_other_namespace")
                    if (str(existing.get("turn_id") or "") != tid
                            or str(existing.get("actor_id") or "") != system.namespace.actor_id()
                            or str(existing.get("kind") or "") != entry.kind
                            or str(existing.get("role") or "") != entry.compatibility_role
                            or str(existing.get("turn_role") or "") != str(entry.turn_role)
                            or str(existing.get("origin") or "") != str(entry.origin)
                            or existing.get("payload") != entry.payload
                            or str(existing.get("semantic_text") or "") != entry.semantic_text):
                        return self._status(operation, False, "conflict", source_id=sid,
                                            reason="completion_boundary_source_id_conflict")
                    return self._status(operation, True, "already_recorded", source_id=sid,
                                        index_status=str(existing.get("index_status") or ""))
                written = system.append_entry(entry, turn_id=tid)
            return self._status(operation, True, "recorded",
                                source_id=str(written.source_id or sid),
                                index_status=str(written.index_status or ""))
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", source_id=sid, reason=reason)

    def _append_standalone_turn(
        self,
        *,
        operation: str,
        role: str,
        record: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        actor_stable_id: str = "",
        actor_display_name: str = "",
        observed: bool = False,
        target_actor_id: str = "",
        target_actor_display_name: str = "",
    ) -> dict[str, Any]:
        source_id = str((record or {}).get("source_id") or "").strip()
        if not source_id:
            return self._status(operation, False, "invalid_record", reason="source_id_required")
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status(operation, False, "unavailable", source_id=source_id, reason=self._reason)

        try:
            entry = self._build_timeline_input(
                role=role,
                record=record,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
                observed=observed,
                target_actor_id=target_actor_id,
                target_actor_display_name=target_actor_display_name,
                turn_role=None,
            )
            written = system.append_standalone_entry(entry)
            return self._status(
                operation,
                True,
                "recorded",
                source_id=str(written.source_id or source_id),
                index_status=str(written.index_status or ""),
            )
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", source_id=source_id, reason=reason)


write_logger = logging.getLogger("akane.engine")

class StandaloneMemoryHostMixin:
    def _append_memcore_passive_message(
        self,
        *,
        user_record: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        actor_stable_id: str = "",
        actor_display_name: str = "",
        target_actor_id: str = "",
        target_actor_display_name: str = "",
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            return manager.append_standalone_message(
                user_record,
                role="user",
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
                observed=True,
                target_actor_id=target_actor_id,
                target_actor_display_name=target_actor_display_name,
            )
        except Exception as exc:
            write_logger.warning("memcore passive message append failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}

    def _append_memcore_standalone_assistant(
        self,
        *,
        assistant_record: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
    ) -> dict[str, Any]:
        """Persist a visible reply whose triggering group message already exists."""

        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            return manager.append_standalone_message(
                assistant_record,
                role="assistant",
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
            )
        except Exception as exc:
            write_logger.warning("memcore standalone assistant append failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}



class PassiveMemoryRecordsMixin:
    def record_passive_qq_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._record_passive_qq_message(payload, schedule_maintenance=True)

    def record_plugin_timeline_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist a typed plugin event without opening a model-response turn."""

        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {"ok": False, "status": "unavailable", "reason": "memcore_not_enabled"}
        source_id = str(payload.get("source_id") or "").strip()
        session_id = str(payload.get("user_id") or payload.get("session_id") or "default_session")
        profile_user_id = str(payload.get("real_user_id") or payload.get("profile_user_id") or session_id)
        character_pack_id = self._resolve_payload_character_pack_id(payload)
        event = payload.get("event") if isinstance(payload.get("event"), dict) else None
        if not source_id or event is None:
            return {"ok": False, "status": "invalid_event", "reason": "event_contract_invalid"}
        result = manager.append_standalone_event(
            event,
            source_id=source_id,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
            timestamp=int(payload.get("timestamp") or time.time()),
        )
        if bool(result.get("ok")) and self._memcore_owns_compaction():
            result = {
                **result,
                "compaction": self._schedule_memcore_compaction(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    character_pack_id=character_pack_id,
                ),
            }
        return result

    def record_passive_qq_messages(self, payloads: list[dict[str, Any]]) -> dict[str, Any]:
        """Record one ordered passive-message batch and schedule maintenance once."""

        normalized = [dict(item) for item in list(payloads or []) if isinstance(item, dict)]
        if not normalized:
            return {"ok": False, "status": "empty_batch", "results": []}
        identities = {
            (
                str(item.get("real_user_id") or item.get("profile_user_id") or "").strip(),
                str(item.get("user_id") or item.get("session_id") or "").strip(),
                str(self._resolve_payload_character_pack_id(item) or "").strip(),
            )
            for item in normalized
        }
        if len(identities) != 1:
            return {
                "ok": False,
                "status": "mixed_batch_scope",
                "reason": "passive_batch_requires_one_conversation",
                "results": [],
            }
        from ...local_timings import LocalTimings
        stages = LocalTimings()
        results: list[dict[str, Any]] = []
        for item in normalized:
            try:
                result = self._record_passive_qq_message(item, schedule_maintenance=False)
            except Exception as exc:
                result = {
                    "ok": False,
                    "status": "record_failed",
                    "reason": exc.__class__.__name__,
                }
            results.append(dict(result or {}))
        stages.mark("memory_record_ms")
        successful = [item for item in results if bool(item.get("ok"))]
        maintenance: dict[str, Any] = {}
        if successful:
            sample = successful[0]
            if self._memcore_owns_compaction():
                maintenance = self._schedule_memcore_compaction(
                    profile_user_id=str(sample.get("profile_user_id") or ""),
                    session_id=str(sample.get("session_id") or ""),
                    character_pack_id=str(sample.get("character_pack_id") or ""),
                )
        failed_count = len(results) - len(successful)
        stages.mark("maintenance_schedule_ms")
        return {
            "ok": failed_count == 0,
            "status": "recorded" if failed_count == 0 else "partially_recorded",
            "count": len(results),
            "recorded_count": len(successful),
            "failed_count": failed_count,
            "results": results,
            "maintenance": maintenance,
            "local_stages": stages.snapshot(),
        }

    def _record_passive_qq_message(
        self,
        payload: dict[str, Any],
        *,
        schedule_maintenance: bool,
    ) -> dict[str, Any]:
        turn_character_pack_id = self._resolve_payload_character_pack_id(payload)
        actor_stable_id, actor_display_name = self._resolve_turn_actor(payload)
        from companion_v01.conversation.targets import is_service_domain, registry_for, trusted_target
        dialogue_target = trusted_target(payload)
        if is_service_domain(turn_character_pack_id) and dialogue_target is None:
            raise ValueError("dialogue_target_requires_host_context")
        if dialogue_target is not None:
            registry_for(self).validate(dialogue_target)
        session_id = str(payload.get("user_id") or payload.get("session_id") or "default_session")
        profile_user_id = str(payload.get("real_user_id") or session_id)
        user_message = str(payload.get("message") or "").strip()
        memory_user_message = str(payload.get("memory_message") or user_message).strip()
        if not user_message:
            return {
                "ok": False,
                "status": "empty_message",
                "session_id": session_id,
                "profile_user_id": profile_user_id,
                "character_pack_id": turn_character_pack_id,
            }
        now_ts = int(payload.get("timestamp") or time.time())
        date_label = timestamp_to_date_label(now_ts)
        time_of_day = detect_time_of_day_from_text(user_message) or infer_time_of_day(now_ts)
        addressing = self._normalize_message_addressing(
            payload,
            fallback_mode="observed",
        )
        forward_references = self._normalize_forward_references(payload)
        memory_metadata = {
            "source": "qq_group_passive",
            "client_mode": str(payload.get("client_mode") or "qq_text"),
            "passive": True,
            "message_addressing": addressing,
        }
        if forward_references:
            memory_metadata["forward_references"] = forward_references
        user_record = self.store.add_message(
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=turn_character_pack_id,
            role="user",
            content=memory_user_message,
            timestamp=now_ts,
            date_label=date_label,
            time_of_day=time_of_day,
            semantic_tags=extract_semantic_tags(memory_user_message),
            memory_metadata=memory_metadata,
            index_in_vector=False,
            # A replayed queued message must reuse the same record instead of
            # appending a second copy of the same group history.
            source_id=_passive_record_source_id(
                payload,
                profile_user_id=profile_user_id,
                character_pack_id=turn_character_pack_id,
            ),
        )
        source_message_id = str(payload.get("source_message_id") or "").strip()
        if source_message_id:
            user_record["source_message_id"] = source_message_id
        target_actor_id, target_actor_display_name = self._apply_message_addressing(
            user_record,
            addressing,
        )
        if forward_references:
            user_record["forward_references"] = forward_references
        memcore_result = self._append_memcore_passive_message(
            user_record=user_record,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=turn_character_pack_id,
            actor_stable_id=actor_stable_id,
            actor_display_name=actor_display_name,
            target_actor_id=target_actor_id,
            target_actor_display_name=target_actor_display_name,
        )
        # MemCore owns the durable conversation. An empty result means MemCore
        # holds no authority for this record, but an explicit failure must reach
        # the caller instead of a success receipt that hides a lost message.
        memcore_failure = ""
        if memcore_result and not bool(memcore_result.get("ok")):
            memcore_failure = str(memcore_result.get("reason") or "") or "memcore_write_rejected"
        compaction_result = (
            self._schedule_memcore_compaction(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=turn_character_pack_id,
            )
            if schedule_maintenance and not memcore_failure and self._memcore_owns_compaction()
            else {}
        )
        return {
            "ok": not memcore_failure,
            "status": "recorded" if not memcore_failure else "record_failed",
            "reason": memcore_failure,
            "source_id": str(user_record.get("source_id") or ""),
            "session_id": session_id,
            "profile_user_id": profile_user_id,
            "character_pack_id": turn_character_pack_id,
            "memcore": memcore_result,
            "compaction": compaction_result,
        }
