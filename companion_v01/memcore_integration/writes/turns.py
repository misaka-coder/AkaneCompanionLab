"""Write and settle memory turns through the existing manager and host paths."""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any
from services import provider_continuation as continuation

from ...conversation.private.scope import current_private_scope, memory_scope
from ...prompts.history.assistant import ASSISTANT_HISTORY_PROJECTION_VERSION, project_assistant_history_payload
from ..contracts import resolve_memcore_provider_profile, safe_memcore_failure_code
from ..projection.tool_reasoning import tool_reasoning_scope

logger = logging.getLogger("akane.memcore")


class MemcoreTurnWritesMixin:


    @memory_scope
    def begin_input_turn(
        self,
        record: dict[str, Any],
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        actor_stable_id: str = "",
        actor_display_name: str = "",
        target_actor_id: str = "",
        target_actor_display_name: str = "",
        external_event: dict[str, Any] | None = None,
        turn_id: str = "",
    ) -> dict[str, Any]:
        """Open one V2 model-response turn around a user or external stimulus."""

        operation = "begin_input_turn"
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
            self.publish_experience_notes(profile_user_id=profile_user_id, session_id=session_id,
                                          character_pack_id=character_pack_id)
            opened_at = int(time.time())
            entry = self._build_timeline_input(
                role="user",
                record=record,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
                target_actor_id=target_actor_id,
                target_actor_display_name=target_actor_display_name,
                turn_role="stimulus",
                external_event=external_event,
            )
            resolved_turn_id = str(turn_id or "").strip() or self._stable_turn_id(source_id)
            handle = system.begin_turn(
                stimuli=[entry],
                annotation_target_ids=[source_id],
                turn_id=resolved_turn_id,
                # Turn lifecycle time is host processing time, not the
                # stimulus publication time. External finance/news events may
                # arrive late and must not be born stale.
                opened_at=opened_at,
            )
            stored = handle.stimuli[0]
            writable = str(handle.status) == "open"
            return {
                **self._status(
                    operation,
                    True,
                    "opened" if writable else str(handle.status),
                    source_id=stored.source_id,
                    index_status=stored.index_status,
                ),
                "turn_id": str(handle.turn_id),
                "writable": writable,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", source_id=source_id, reason=reason)

    @memory_scope
    def begin_existing_input_turn(
        self,
        *,
        source_id: str,
        stimulus_source_ids: list[str] | None = None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        turn_id: str = "",
    ) -> dict[str, Any]:
        """Open a response turn around an already persisted standalone input."""

        operation = "begin_existing_input_turn"
        resolved_source_id = str(source_id or "").strip()
        if not resolved_source_id:
            return self._status(operation, False, "invalid_record", reason="source_id_required")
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
                source_id=resolved_source_id,
                reason=self._reason,
            )
        try:
            opened_at = int(time.time())
            begin_existing = getattr(system, "begin_turn_from_existing_sources", None)
            if not callable(begin_existing):
                return self._status(
                    operation,
                    False,
                    "unsupported",
                    source_id=resolved_source_id,
                    reason="existing_stimulus_turn_unsupported",
                )
            linked_source_ids = list(
                dict.fromkeys(
                    str(item or "").strip()
                    for item in [*list(stimulus_source_ids or []), resolved_source_id]
                    if str(item or "").strip()
                )
            )
            handle = begin_existing(
                stimulus_source_ids=linked_source_ids,
                annotation_target_ids=[resolved_source_id],
                turn_id=str(turn_id or "").strip() or self._stable_turn_id(resolved_source_id),
                opened_at=opened_at,
            )
            writable = str(handle.status) == "open"
            return {
                **self._status(
                    operation,
                    True,
                    "opened" if writable else str(handle.status),
                    source_id=resolved_source_id,
                    index_status=handle.stimuli[0].index_status,
                ),
                "turn_id": str(handle.turn_id),
                "writable": writable,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(
                operation,
                False,
                "failed",
                source_id=resolved_source_id,
                reason=reason,
            )

    @memory_scope
    def begin_hidden_host_turn(
        self,
        *,
        referenced_source_ids: list[str] | None = None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        turn_id: str = "",
    ) -> dict[str, Any]:
        """Open a writable turn without rewriting already persisted stimuli.

        Delayed host decisions such as ambient group participation may add an
        ephemeral instruction to the current provider request.  That request
        tail is not a new conversation fact, but any tools and final assistant
        message still need a real turn owner.  A prompt-invisible host stimulus
        provides that owner while the referenced passive messages remain
        immutable standalone timeline entries.
        """

        operation = "begin_hidden_host_turn"
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status(operation, False, "unavailable", reason=self._reason)
        try:
            memcore = self._memcore_module or self._import_memcore()
            opened_at = int(time.time())
            source_id = f"host-turn:{hashlib.sha256(f'{session_id}|{time.time_ns()}'.encode()).hexdigest()[:32]}"
            resolved_references = list(
                dict.fromkeys(
                    str(item or "").strip()
                    for item in list(referenced_source_ids or [])
                    if str(item or "").strip()
                )
            )
            entry = memcore.TimelineEntryInput(
                kind="event.host_turn",
                origin=memcore.EntryOrigin.ENVIRONMENT,
                turn_role=memcore.TurnRole.STIMULUS,
                semantic_text="",
                timestamp=opened_at,
                payload={"referenced_source_ids": resolved_references},
                source_id=source_id,
                retrieval_policy=memcore.RetrievalPolicy.NEVER,
                retrieval_visibility=memcore.RetrievalVisibility.NEVER,
                semanticize=False,
                prompt_visible=False,
            )
            handle = system.begin_turn(
                stimuli=[entry],
                annotation_target_ids=[source_id],
                turn_id=str(turn_id or "").strip() or self._stable_turn_id(source_id),
                opened_at=opened_at,
            )
            writable = str(handle.status) == "open"
            return {
                **self._status(
                    operation,
                    True,
                    "opened" if writable else str(handle.status),
                    source_id=source_id,
                    index_status=handle.stimuli[0].index_status,
                ),
                "turn_id": str(handle.turn_id),
                "writable": writable,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", reason=reason)

    @memory_scope
    def append_turn_intermediate(
        self,
        record: dict[str, Any],
        *,
        turn_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        operation = "append_turn_intermediate"
        source_id = str((record or {}).get("source_id") or "").strip()
        resolved_turn_id = str(turn_id or "").strip()
        if not source_id or not resolved_turn_id:
            return self._status(
                operation,
                False,
                "invalid_record",
                source_id=source_id,
                reason="source_id_and_turn_id_required",
            )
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
                role="assistant",
                record=record,
                turn_role="intermediate",
            )
            stored = system.append_entry(entry, turn_id=resolved_turn_id)
            return {
                **self._status(
                    operation,
                    True,
                    "recorded",
                    source_id=stored.source_id,
                    index_status=stored.index_status,
                ),
                "turn_id": resolved_turn_id,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", source_id=source_id, reason=reason)

    @memory_scope
    def append_turn_user_input(
        self,
        record: dict[str, Any],
        *,
        turn_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        actor_stable_id: str = "",
        actor_display_name: str = "",
    ) -> dict[str, Any]:
        """Append a real user steer to an already-open model turn.

        It is an intermediate entry in the turn lifecycle, but remains a
        ``message.user`` event.  Provider projection therefore renders the
        normal timestamped user message instead of a host-authored system note.
        """

        operation = "append_turn_user_input"
        source_id = str((record or {}).get("source_id") or "").strip()
        resolved_turn_id = str(turn_id or "").strip()
        if not source_id or not resolved_turn_id:
            return self._status(
                operation,
                False,
                "invalid_record",
                source_id=source_id,
                reason="source_id_and_turn_id_required",
            )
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
                role="user",
                record=record,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
                turn_role="intermediate",
            )
            stored = system.append_entry(entry, turn_id=resolved_turn_id)
            return {
                **self._status(
                    operation,
                    True,
                    "recorded",
                    source_id=stored.source_id,
                    index_status=stored.index_status,
                ),
                "turn_id": resolved_turn_id,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", source_id=source_id, reason=reason)

    @memory_scope
    def inspect_turn_source(
        self,
        source_id: str,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        """Inspect one source id without projecting message content.

        Maintenance migrations use this to distinguish an idempotent rerun from
        a cross-namespace collision.  The public result deliberately omits raw
        content, actor identity, paths, and namespace identifiers.
        """

        operation = "inspect_turn_source"
        sid = str(source_id or "").strip()
        if not sid:
            return self._status(operation, False, "invalid_source", reason="source_id_required")
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None or self._store is None:
            return self._status(operation, False, "unavailable", source_id=sid, reason=self._reason)
        try:
            record = system.store.get_record_by_source_id(sid)
            if record is None:
                return {
                    **self._status(operation, True, "missing", source_id=sid),
                    "exists": False,
                }
            namespace = getattr(system, "namespace", None)
            if namespace is None or not self._record_belongs_to_namespace(record, namespace):
                return {
                    **self._status(
                        operation,
                        False,
                        "conflict",
                        source_id=sid,
                        reason="source_id_owned_by_other_namespace",
                    ),
                    "exists": True,
                }
            return {
                **self._status(operation, True, "found", source_id=sid),
                "exists": True,
                "role": str(record.get("role") or ""),
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return {
                **self._status(operation, False, "failed", source_id=sid, reason=reason),
                "exists": False,
            }



    @memory_scope
    def complete_input_turn(
        self,
        *,
        turn_id: str,
        assistant_record: dict[str, Any],
        memory_metadata: dict[str, Any] | None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        provider_output_raw: str = "",
        provider_profile: str = "",
        provider_projection: dict[str, Any] | None = None,
        provider_continuation: dict[str, Any] | None = None,
        annotation_status: str = "accepted_model",
        append_final: bool = True,
    ) -> dict[str, Any]:
        operation = "complete_input_turn"
        resolved_turn_id = str(turn_id or "").strip()
        source_id = str((assistant_record or {}).get("source_id") or "").strip()
        if not resolved_turn_id or (append_final and not source_id):
            return self._status(
                operation,
                False,
                "invalid_record",
                source_id=source_id,
                reason="turn_id_and_source_id_required",
            )
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status(operation, False, "unavailable", source_id=source_id, reason=self._reason)
        try:
            resolved_provider_profile = (
                resolve_memcore_provider_profile(provider_profile)
                if isinstance(provider_projection, dict) or (provider_profile and not append_final)
                else ""
            )
            mirror = getattr(self, "owner_private_group_memory", None)
            if mirror is not None and append_final and str((assistant_record or {}).get("content") or "").strip():
                mirror.prepare_completion(system=system, turn_id=resolved_turn_id, final_id=source_id,
                                          character_id=character_pack_id)
            projected = (
                project_assistant_history_payload(dict(provider_projection))
                if resolved_provider_profile and isinstance(provider_projection, dict) else None
            )
            result = system.complete_turn(
                turn_id=resolved_turn_id,
                semantic_text=str((assistant_record or {}).get("content") or ""),
                provider_output_raw=str(provider_output_raw or ""),
                memory_annotation=memory_metadata if isinstance(memory_metadata, dict) else None,
                annotation_status=str(annotation_status or "missing"),
                timestamp=int((assistant_record or {}).get("timestamp") or time.time()),
                source_id=source_id if append_final else "",
                append_final=append_final,
                payload={
                    "semantic_tags": list((assistant_record or {}).get("semantic_tags") or []),
                },
                provider_profile=resolved_provider_profile,
                provider_projection=(
                    self._memcore_module.ProjectionMessageInput(
                        provider_profile=resolved_provider_profile,
                        payload=projected,
                        source_ids=(source_id,),
                        projection_version=ASSISTANT_HISTORY_PROJECTION_VERSION,
                    )
                    if projected is not None
                    else None
                ),
            )
            final_entry = getattr(result, "final_entry", None)
            result_status = str(getattr(result, "status", "") or "")
            if getattr(result, "completed", False):
                scope = tool_reasoning_scope(profile_user_id, session_id, character_pack_id)
                if (append_final and projected is not None and provider_continuation
                        and getattr(final_entry, "source_id", None) == source_id
                        and isinstance(projected.get("content"), str)):
                    self.closed_tool_reasoning.remember_final(
                        scope=scope, turn_id=resolved_turn_id, source_id=source_id,
                        content=projected["content"], state=provider_continuation,
                    )
                self.closed_tool_reasoning.close(
                    scope, resolved_turn_id,
                )
            notes = (self.publish_experience_notes(profile_user_id=profile_user_id, session_id=session_id,
                     character_pack_id=character_pack_id, turn_id=resolved_turn_id)
                     if getattr(result, "completed", False) or result_status == "already_completed" else None)
            if mirror is not None and getattr(result, "completed", False):
                mirror.notify_completion()
            return {
                **self._status(
                    operation,
                    bool(getattr(result, "completed", False)) or result_status == "already_completed",
                    result_status or "failed",
                    source_id=str(getattr(final_entry, "source_id", "") or ""),
                    index_status=str(getattr(final_entry, "index_status", "") or ""),
                    reason=str(getattr(result, "reason", "") or ""),
                ),
                "turn_id": resolved_turn_id,
                "notes": notes,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, reason)
            return self._status(operation, False, "failed", source_id=source_id, reason=reason)

    @memory_scope
    def abort_input_turn(
        self,
        *,
        turn_id: str,
        reason: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        operation = "abort_input_turn"
        resolved_turn_id = str(turn_id or "").strip()
        if not resolved_turn_id:
            return self._status(operation, False, "invalid_record", reason="turn_id_required")
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status(operation, False, "unavailable", reason=self._reason)
        try:
            result = system.abort_turn(resolved_turn_id, reason=str(reason or "aborted"))
            if result.status in {"aborted", "already_aborted"}:
                self.closed_tool_reasoning.clear(
                    tool_reasoning_scope(profile_user_id, session_id, character_pack_id), resolved_turn_id,
                )
                self.publish_experience_notes(profile_user_id=profile_user_id, session_id=session_id,
                    character_pack_id=character_pack_id, turn_id=resolved_turn_id)
            return {
                **self._status(
                    operation,
                    str(getattr(result, "status", "")) in {"aborted", "already_aborted"},
                    str(getattr(result, "status", "") or "failed"),
                    reason=str(getattr(result, "reason", "") or ""),
                ),
                "turn_id": resolved_turn_id,
            }
        except Exception as exc:
            failed_reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore %s failed: %s", operation, failed_reason)
            return self._status(operation, False, "failed", reason=failed_reason)


write_logger = logging.getLogger("akane.engine")

class MemoryTurnHostMixin:
    def _begin_memcore_input_turn(
        self,
        *,
        user_record: dict[str, Any],
        external_event: dict[str, Any] | None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        actor_stable_id: str,
        actor_display_name: str,
        target_actor_id: str = "",
        target_actor_display_name: str = "",
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            result = manager.begin_input_turn(
                user_record,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
                target_actor_id=target_actor_id,
                target_actor_display_name=target_actor_display_name,
                external_event=external_event,
            )
            self._warn_memcore_write_result("input turn open", result)
            if not isinstance(result, dict):
                return {
                    "ok": False,
                    "status": "failed",
                    "reason": "invalid_input_turn_open_result",
                    "turn_id": "",
                    "writable": False,
                }
            normalized = dict(result)
            status = str(normalized.get("status") or "").strip().lower()
            turn_id = str(normalized.get("turn_id") or "").strip()
            writable = bool(
                normalized.get("ok") and turn_id and status in {"open", "opened"} and normalized.get("writable", True)
            )
            normalized["writable"] = writable
            if not writable:
                # ``begin_turn`` is idempotent and may return the old handle for
                # an already completed/aborted stimulus.  Such a handle is
                # useful evidence, but it is not a writable current turn.
                # Never pass its id to tool/metadata writers.
                normalized["turn_id"] = ""
                if turn_id and status:
                    write_logger.warning(
                        "memcore input turn is not writable status=%s",
                        status[:80],
                    )
            else:
                self._track_open_memcore_turn_for_guard(
                    turn_id=turn_id,
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    character_pack_id=character_pack_id,
                )
            return normalized
        except Exception as exc:
            exception_code = f"exception_{type(exc).__name__}"
            write_logger.warning("memcore input turn open failed reason=%s", type(exc).__name__)
            return {
                "ok": False,
                "status": "failed",
                "reason": exception_code,
                "turn_id": "",
                "writable": False,
            }

    def _begin_memcore_existing_input_turn(
        self,
        *,
        source_id: str,
        stimulus_source_ids: list[str] | None = None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            result = manager.begin_existing_input_turn(
                source_id=source_id,
                stimulus_source_ids=stimulus_source_ids,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
            )
            self._warn_memcore_write_result("existing input turn open", result)
            if not isinstance(result, dict):
                return {
                    "ok": False,
                    "status": "failed",
                    "reason": "invalid_existing_input_turn_open_result",
                    "turn_id": "",
                    "writable": False,
                }
            normalized = dict(result)
            status = str(normalized.get("status") or "").strip().lower()
            turn_id = str(normalized.get("turn_id") or "").strip()
            writable = bool(
                normalized.get("ok") and turn_id and status in {"open", "opened"} and normalized.get("writable", True)
            )
            normalized["writable"] = writable
            if not writable:
                normalized["turn_id"] = ""
            else:
                self._track_open_memcore_turn_for_guard(
                    turn_id=turn_id,
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    character_pack_id=character_pack_id,
                )
            return normalized
        except Exception as exc:
            write_logger.warning("memcore existing input turn open failed reason=%s", type(exc).__name__)
            return {
                "ok": False,
                "status": "failed",
                "reason": f"exception_{type(exc).__name__}",
                "turn_id": "",
                "writable": False,
            }

    def _begin_memcore_hidden_host_turn(
        self,
        *,
        referenced_source_ids: list[str] | None = None,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            result = manager.begin_hidden_host_turn(
                referenced_source_ids=referenced_source_ids,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
            )
            self._warn_memcore_write_result("hidden host turn open", result)
            normalized = dict(result) if isinstance(result, dict) else {}
            status = str(normalized.get("status") or "").strip().lower()
            turn_id = str(normalized.get("turn_id") or "").strip()
            writable = bool(
                normalized.get("ok") and turn_id and status in {"open", "opened"} and normalized.get("writable", True)
            )
            normalized["writable"] = writable
            if not writable:
                normalized["turn_id"] = ""
            else:
                self._track_open_memcore_turn_for_guard(
                    turn_id=turn_id,
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    character_pack_id=character_pack_id,
                )
            return normalized
        except Exception as exc:
            write_logger.warning("memcore hidden host turn open failed reason=%s", type(exc).__name__)
            return {
                "ok": False,
                "status": "failed",
                "reason": f"exception_{type(exc).__name__}",
                "turn_id": "",
                "writable": False,
            }

    @staticmethod
    def _memcore_input_turn_failure(result: Any) -> dict[str, Any] | None:
        if not isinstance(result, dict) or not result:
            return None
        status = str(result.get("status") or "failed").strip().lower()
        writable = bool(
            result.get("writable")
            or (result.get("ok") and str(result.get("turn_id") or "").strip() and status in {"open", "opened"})
        )
        if writable:
            return None
        detail = safe_memcore_failure_code(
            result.get("reason") or status,
            fallback="input_turn_unavailable",
        )
        return {
            "status": safe_memcore_failure_code(status, fallback="failed"),
            "reason": "input_turn_not_writable",
            "detail": detail,
            "delivery_status": "model_reply_preserved",
        }

    @staticmethod
    def _attach_nonfatal_memcore_failure(
        final_output: dict[str, Any],
        failure: dict[str, Any] | None,
    ) -> None:
        if not isinstance(failure, dict) or not failure:
            return
        if isinstance(final_output.get("_memcore_failure"), dict):
            return
        final_output["_memcore_failure"] = {
            "status": safe_memcore_failure_code(
                failure.get("status"),
                fallback="failed",
            ),
            "reason": safe_memcore_failure_code(
                failure.get("reason"),
                fallback="memcore_write_failed",
            ),
            "detail": safe_memcore_failure_code(
                failure.get("detail"),
                fallback="unavailable",
            ),
            "delivery_status": "model_reply_preserved",
        }

    def _append_memcore_turn_intermediate(
        self,
        *,
        turn_id: str,
        assistant_record: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None or not str(turn_id or "").strip():
            return {}
        try:
            result = manager.append_turn_intermediate(
                assistant_record,
                turn_id=turn_id,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
            )
            self._warn_memcore_write_result("intermediate append", result)
            return result
        except Exception as exc:
            write_logger.warning("memcore intermediate append failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}

    def _append_memcore_turn_user_input(
        self,
        *,
        turn_id: str,
        user_record: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        actor_stable_id: str,
        actor_display_name: str,
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None or not str(turn_id or "").strip():
            return {"ok": False, "status": "unavailable", "reason": "open_memcore_turn_missing"}
        append_input = getattr(manager, "append_turn_user_input", None)
        if not callable(append_input):
            return {"ok": False, "status": "unavailable", "reason": "turn_user_input_append_unavailable"}
        try:
            result = append_input(
                user_record,
                turn_id=turn_id,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
            )
            self._warn_memcore_write_result("turn user input append", result)
            return result if isinstance(result, dict) else {
                "ok": False,
                "status": "failed",
                "reason": "invalid_turn_user_input_append_result",
            }
        except Exception as exc:
            write_logger.warning("memcore turn user input append failed: %s", type(exc).__name__)
            return {"ok": False, "status": "failed", "reason": f"exception_{type(exc).__name__}"}

    def _complete_memcore_input_turn(
        self,
        *,
        turn_id: str,
        assistant_record: dict[str, Any],
        memory_metadata: dict[str, Any] | None,
        provider_output_raw: str,
        chat_model_override: str = "",
        execution_target: Any = None,
        annotation_status: str = "",
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        append_final: bool = True,
        provider_continuation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None or not str(turn_id or "").strip():
            return {}
        try:
            provider_profile = ""
            provider_projection: dict[str, Any] | None = None
            if str(provider_output_raw or "") or not append_final:
                provider_profile = self._chat_provider_protocol_for_memcore(
                    chat_model_override=chat_model_override,
                    execution_target=execution_target,
                )
                if provider_profile and str(provider_output_raw or ""):
                    provider_projection = {
                        "role": "assistant",
                        "content": str(provider_output_raw),
                    }
            result = manager.complete_input_turn(
                turn_id=turn_id,
                assistant_record=assistant_record,
                memory_metadata=memory_metadata,
                provider_output_raw=str(provider_output_raw or ""),
                provider_profile=provider_profile,
                provider_projection=provider_projection,
                provider_continuation=provider_continuation,
                annotation_status=(
                    str(annotation_status or "").strip()
                    or ("accepted_model" if isinstance(memory_metadata, dict) else "missing")
                ),
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                append_final=append_final,
            )
            self._warn_memcore_write_result("input turn completion", result)
            return result
        except Exception as exc:
            write_logger.warning("memcore input turn completion failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}

    def _finalize_memcore_input_turn_for_delivery(
        self,
        *,
        final_output: dict[str, Any],
        turn_id: str,
        assistant_record: dict[str, Any],
        memory_metadata: dict[str, Any] | None,
        provider_output_raw: str,
        chat_model_override: str,
        execution_target: Any = None,
        annotation_status: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        provider_continuation: dict[str, Any] | None = None,
        capture_workbench_source: bool = False,
    ) -> bool:
        """Close a MemCore turn without discarding an already generated reply.

        ``complete_turn`` is idempotent, so one immediate retry is safe for a
        transient store failure.  If both attempts fail, close the open turn
        through the explicit abort path and attach a bounded, path-free status
        to the real model result.  A successful abort becomes a terminal turn
        and schedules the same provider-aware compaction path.
        """

        final_output.pop('_workbench_final_source', None)
        if not str(turn_id or "").strip():
            return True
        private_scope = current_private_scope(self)
        if provider_continuation and (
            (private_scope and private_scope.shared)
            or not continuation.safe_for_history(provider_continuation, self._sanitize_tool_trace_text)
        ):
            provider_continuation = None
        completion: dict[str, Any] = {}
        for _attempt in range(2):
            completion = self._complete_memcore_input_turn(
                turn_id=turn_id,
                assistant_record=assistant_record,
                memory_metadata=memory_metadata,
                provider_output_raw="" if final_output.get("_notification_suppressed") else provider_output_raw,
                provider_continuation=provider_continuation,
                chat_model_override=chat_model_override,
                execution_target=execution_target,
                annotation_status=annotation_status,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                append_final=not bool(
                    final_output.get("_tool_finished_turn") or final_output.get("_notification_suppressed")
                ),
            )
            if not completion or bool(completion.get("ok")):
                if completion and completion.get("ok"):
                    source = completion.get('source_id')
                    if (capture_workbench_source and source and source == assistant_record.get('source_id')
                            and completion.get('turn_id') == turn_id and final_output.get('speech')
                            and not final_output.get('_notification_suppressed') and not final_output.get('_tool_finished_turn')):
                        final_output['_workbench_final_source'] = source
                    self._clear_open_memcore_turn_guard(turn_id)
                    if final_output.get("_notification_suppressed"):
                        try:
                            receipt = self.record_plugin_timeline_event(
                                {
                                    "source_id": f"{turn_id}:notification_suppressed",
                                    "user_id": session_id,
                                    "real_user_id": profile_user_id,
                                    "character_pack_id": character_pack_id,
                                    "timestamp": int(time.time()),
                                    "event": {
                                        "event_type": "notification.delivery",
                                        "source": "host",
                                        "fields": {
                                            "status": "suppressed",
                                            "reason": str(final_output["_notification_suppressed"]),
                                            "scope": "final_text_and_automatic_emotion",
                                            "text_sent": "false",
                                        },
                                    },
                                }
                            )
                        except Exception:
                            receipt = {"ok": False}
                        if not receipt.get("ok"):
                            self._attach_nonfatal_memcore_failure(
                                final_output,
                                {"status": "failed", "reason": "notification_suppression_receipt_failed"},
                            )
                return True
        aborted = self._abort_memcore_input_turn(
            turn_id=turn_id,
            reason="input_turn_completion_failed",
            chat_model_override=chat_model_override,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        final_output["_memcore_failure"] = {
            "status": str(completion.get("status") or "failed")[:40],
            "reason": "input_turn_completion_failed",
            "recovery_status": "aborted" if bool((aborted or {}).get("ok")) else "abort_failed",
            "delivery_status": "model_reply_preserved",
        }
        return False

    def _abort_memcore_input_turn(
        self,
        *,
        turn_id: str,
        reason: str,
        chat_model_override: str = "",
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None or not str(turn_id or "").strip():
            return {}
        try:
            result = manager.abort_input_turn(
                turn_id=turn_id,
                reason=reason,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
            )
            self._warn_memcore_write_result("input turn abort", result)
            if isinstance(result, dict) and bool(result.get("ok")):
                self._clear_open_memcore_turn_guard(turn_id)
                compaction = self._schedule_memcore_compaction(
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    character_pack_id=character_pack_id,
                    chat_model_override=chat_model_override,
                )
                if compaction:
                    result = {**result, "compaction": compaction}
            return result
        except Exception as exc:
            write_logger.warning("memcore input turn abort failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}

    @staticmethod
    def _warn_memcore_write_result(operation: str, result: Any) -> None:
        if not isinstance(result, dict) or bool(result.get("ok")):
            return
        write_logger.warning(
            "memcore %s rejected status=%s reason=%s",
            operation,
            str(result.get("status") or "unknown")[:80],
            str(result.get("reason") or "")[:160],
        )
