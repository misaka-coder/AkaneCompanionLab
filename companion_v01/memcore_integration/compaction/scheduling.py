"""Session model selection, bounded compaction scheduling and result diagnostics."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any

import config

from ...conversation.private.scope import memory_scope
from ..contracts import resolve_memcore_provider_profile
from .maintenance import MemcoreMaintenanceMixin

logger = logging.getLogger("akane.memcore")

_NO_COOLDOWN_STATUSES = frozenset({"compacted", "not_due", "stale_batch", "stale_projection"})


class MemcoreCompactionMixin(MemcoreMaintenanceMixin):

    @memory_scope
    def chat_input_pressure_snapshot(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        provider_profile: str = "",
    ) -> dict[str, Any]:
        system = self._get_system_or_none(
            operation="chat_input_pressure_snapshot",
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status("chat_input_pressure_snapshot", False, "unavailable", reason=self._reason)
        profile = resolve_memcore_provider_profile(provider_profile) if provider_profile else ""
        pressure = system.read_chat_input_pressure(provider_profile=profile)
        return {
            **self._status("chat_input_pressure_snapshot", True, "available"),
            "available": True,
            **pressure,
        }


    @memory_scope
    def compact_due_background(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        provider_profile: str = "",
        chat_model_override: str | None = None,
    ) -> dict[str, Any]:
        requested_profile = str(provider_profile or "").strip()
        resolved_profile = resolve_memcore_provider_profile(requested_profile) if requested_profile else ""
        if requested_profile and not resolved_profile:
            return self._status(
                "compact_due_background",
                False,
                "invalid_provider_profile",
                reason="provider_profile_unsupported",
            )
        system = self._get_system_or_none(
            operation="compact_due_background",
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status("compact_due_background", False, "unavailable", reason=self._reason)
        if chat_model_override is not None:
            self._remember_compaction_turn_model(
                profile_user_id=profile_user_id, session_id=session_id,
                character_pack_id=character_pack_id, chat_model_override=chat_model_override,
            )
        try:
            with self._lock:
                if self._closing or self._closed:
                    raise RuntimeError("memcore_manager_closed")
                compaction_key = self._compaction_namespace_key(system)
                active = self._background_compactions.get(compaction_key)
                if active is not None and not active.done():
                    self._pending_compactions[compaction_key] = (system, resolved_profile)
                    return {
                        **self._status("compact_due_background", True, "coalesced"),
                        "provider_profile": resolved_profile,
                    }
                if active is not None:
                    self._background_compactions.pop(compaction_key, None)
                    self._pending_compactions.pop(compaction_key, None)
                retry_after = self._compaction_retry_deadline_locked(system)
                retry_after_seconds = max(0.0, retry_after - time.monotonic())
                if retry_after_seconds > 0:
                    return {
                        **self._status("compact_due_background", True, "deferred"),
                        "provider_profile": resolved_profile,
                        "retry_after_seconds": max(1, int(retry_after_seconds + 0.999)),
                    }
                self._compaction_retry_after.pop(compaction_key, None)
                self._submit_compaction_locked(
                    compaction_key=compaction_key,
                    system=system,
                    provider_profile=resolved_profile,
                )
            return {
                **self._status("compact_due_background", True, "scheduled"),
                "provider_profile": resolved_profile,
            }
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore background compaction scheduling failed: %s", reason)
            return self._status("compact_due_background", False, "failed", reason=reason)

    @memory_scope
    def compact_due_sync(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        provider_profile: str = "",
        chat_model_override: str | None = None,
    ) -> dict[str, Any]:
        requested_profile = str(provider_profile or "").strip()
        resolved_profile = resolve_memcore_provider_profile(requested_profile) if requested_profile else ""
        if requested_profile and not resolved_profile:
            return self._status(
                "compact_due_sync",
                False,
                "invalid_provider_profile",
                reason="provider_profile_unsupported",
            )
        system = self._get_system_or_none(
            operation="compact_due_sync",
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return self._status("compact_due_sync", False, "unavailable", reason=self._reason)
        if chat_model_override is not None:
            self._remember_compaction_turn_model(
                profile_user_id=profile_user_id, session_id=session_id,
                character_pack_id=character_pack_id, chat_model_override=chat_model_override,
            )
        try:
            with self._lock:
                compaction_key = self._compaction_namespace_key(system)
                active = self._background_compactions.get(compaction_key)
                retry_after_seconds = max(0.0, self._compaction_retry_deadline_locked(system) - time.monotonic())
                if active is None and retry_after_seconds > 0:
                    return {
                        **self._status("compact_due_sync", True, "deferred"),
                        "provider_profile": resolved_profile,
                        "retry_after_seconds": max(1, int(retry_after_seconds + 0.999)),
                    }
            if active is not None:
                while True:
                    if self._shutdown_event.is_set():
                        return self._status("compact_due_sync", False, "cancelled", reason="shutdown_requested")
                    from ...agent.controls.cancellation import current_cancellation_check
                    cancelled = current_cancellation_check()
                    if cancelled and cancelled():
                        return self._status("compact_due_sync", False, "cancelled", reason="request_cancelled")
                    try:
                        stats = dict(active.result(timeout=0.1))
                        break
                    except FutureTimeoutError:
                        continue
            else:
                with self._lock:
                    self._compaction_retry_after.pop(compaction_key, None)
                    namespace = system.namespace
                    owner_key = (namespace.user_id, namespace.conversation_id, namespace.domain_id or "")
                    self._compaction_failures.pop(owner_key, None)
                    route_stamp = self._maintenance_route_stamp(system)
                    operation_id = self._begin_compaction_observation_locked(system)
                stats = dict(system.compact_due_sync(provider_profile=resolved_profile))
                with self._lock:
                    self._finish_compaction_observation_locked(system, operation_id, stats)
                    if stats.get("status") not in _NO_COOLDOWN_STATUSES:
                        self._record_compaction_retry_locked(system, route_stamp)
            self._log_compaction_stats(
                stats,
                namespace_hash=self._compaction_namespace_hash(system),
                requested_profile=resolved_profile,
            )
            return {
                **self._status("compact_due_sync", True, "completed"),
                "stats": stats,
            }
        except Exception as exc:
            if "operation_id" in locals():
                with self._lock:
                    self._finish_compaction_observation_locked(system, operation_id, {"status": "failed"})
                    self._record_compaction_retry_locked(system, route_stamp)
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore sync compaction failed: %s", reason)
            return self._status("compact_due_sync", False, "failed", reason=reason)

    def _submit_compaction_locked(
        self,
        *,
        compaction_key: tuple[str, str, str, str],
        system: Any,
        provider_profile: str,
    ) -> None:
        operation_id = self._begin_compaction_observation_locked(system)
        try:
            future = self._start_compaction_future(compaction_key, system, provider_profile)
        except Exception:
            self._finish_compaction_observation_locked(system, operation_id, {"status": "failed"})
            raise
        future._akane_maintenance_operation_id = operation_id
        future._akane_maintenance_route_stamp = self._maintenance_route_stamp(system)
        self._background_compactions[compaction_key] = future
        self._background_futures.add(future)
        namespace_hash = self._compaction_namespace_hash(system)
        future.add_done_callback(
            lambda completed, key=compaction_key, namespace_hash=namespace_hash, profile=provider_profile: (
                self._finish_compaction(
                    completed,
                    compaction_key=key,
                    namespace_hash=namespace_hash,
                    requested_profile=profile,
                    system=system,
                )
            )
        )
        future.add_done_callback(lambda _completed: self._finalize_deferred_close_if_ready())

    def _finish_compaction(
        self,
        future: Future[Any],
        *,
        compaction_key: tuple[str, str, str, str],
        namespace_hash: str,
        requested_profile: str,
        system: Any = None,
    ) -> None:
        self._log_compaction_result(
            future,
            namespace_hash=namespace_hash,
            requested_profile=requested_profile,
        )
        if system is not None and not future.cancelled():
            try:
                stats = future.result()
            except Exception:
                stats = None
            del stats
        with self._lock:
            self._background_futures.discard(future)
            self._jobs_condition.notify_all()
            if self._background_compactions.get(compaction_key) is not future:
                return
            self._background_compactions.pop(compaction_key, None)
            pending = self._pending_compactions.pop(compaction_key, None)
            if (system is not None and getattr(future, "_akane_maintenance_route_stamp", None)
                    != self._maintenance_route_stamp(system)):
                self._compaction_retry_after.pop(compaction_key, None)
                self._cancel_maintenance_locked(compaction_key)
                return
            compaction_status = self._compaction_future_status(future)
            if system is not None:
                try:
                    result = future.result()
                except Exception:
                    result = {"status": compaction_status}
                self._finish_compaction_observation_locked(system,
                    getattr(future, "_akane_maintenance_operation_id", ""),
                    result if isinstance(result, dict) else {"status": "invalid_result"})
            if compaction_status not in _NO_COOLDOWN_STATUSES:
                self._record_compaction_retry_locked(system, self._maintenance_route_stamp(system),
                    local_delay=self._compaction_failure_cooldown_seconds())
                if self._compaction_retry_deadline_locked(system) > time.monotonic():
                    self._queue_maintenance_locked(compaction_key, system, requested_profile, compaction_status)
                return
            if (
                compaction_status == "not_due"
                and isinstance(result, dict)
                and (
                    str(result.get("reason") or "") == "history_prefix_no_savings"
                    or str(result.get("history_fallback_reason") or "") == "history_prefix_no_savings"
                )
            ):
                # Prevent tight LLM retry loops when a summary failed to shrink
                # the selected prefix; wait for local cooldown without automatic
                # maintenance re-queueing.
                self._record_compaction_retry_locked(
                    system,
                    self._maintenance_route_stamp(system),
                    local_delay=self._compaction_failure_cooldown_seconds(),
                )
                self._cancel_maintenance_locked(compaction_key)
                return
            # A stale projection result can give way to the already coalesced request.
            # The next core run checks its own measured usage and source versions.
            self._compaction_retry_after.pop(compaction_key, None)
            self._cancel_maintenance_locked(compaction_key)
            if pending is None or self._closing or self._closed:
                return
            system, provider_profile = pending
            if (system.namespace.user_id, system.namespace.conversation_id, system.namespace.domain_id or "") in self._deleting_namespaces:
                return
            try:
                self._submit_compaction_locked(
                    compaction_key=compaction_key,
                    system=system,
                    provider_profile=provider_profile,
                )
            except Exception as exc:
                logger.warning(
                    "memcore coalesced compaction scheduling failed: %s",
                    str(exc) or exc.__class__.__name__,
                )

    @staticmethod
    def _compaction_future_status(future: Future[Any]) -> str:
        if future.cancelled():
            return "cancelled"
        try:
            result = future.result()
        except Exception:
            return "failed"
        return str(result.get("status") or "") if isinstance(result, dict) else "invalid_result"

    @staticmethod
    def _compaction_failure_cooldown_seconds() -> float:
        try:
            value = float(getattr(config, "MEMCORE_COMPACTION_FAILURE_COOLDOWN_SECONDS", 60.0) or 0.0)
        except (TypeError, ValueError):
            value = 60.0
        return max(0.0, min(3600.0, value))

    @staticmethod
    def _compaction_namespace_hash(system: Any) -> str:
        values = MemcoreCompactionMixin._compaction_namespace_key(system)
        if values == ("", "", "", ""):
            return "unknown"
        return hashlib.sha256("\x1f".join(values).encode("utf-8", errors="ignore")).hexdigest()[:12]

    @staticmethod
    def _compaction_namespace_key(system: Any) -> tuple[str, str, str, str]:
        namespace = getattr(system, "namespace", None)
        if namespace is None:
            return ("", "", "", "")
        return (
            str(getattr(namespace, "tenant_id", "") or ""),
            str(getattr(namespace, "user_id", "") or ""),
            str(getattr(namespace, "domain_id", "") or ""),
            str(getattr(namespace, "conversation_id", "") or ""),
        )

    @staticmethod
    def _log_compaction_stats(
        stats: Any,
        *,
        namespace_hash: str,
        requested_profile: str,
    ) -> None:
        if not isinstance(stats, dict):
            logger.warning(
                "memcore_compaction status=invalid_result namespace=%s profile=%s",
                str(namespace_hash or "unknown")[:16],
                str(requested_profile or "default")[:40],
            )
            return
        status = str(stats.get("status") or "unknown")[:40]
        profile = str(stats.get("provider_profile") or requested_profile or "default")[:40]

        def _reason(field: str) -> str:
            return re.sub(r"[\r\n\t]+", " ", str(stats.get(field) or ""))[:120] or "none"

        reason = _reason("reason")

        def _safe_int(value: Any) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return 0

        from memcore.llm.base import safe_llm_failure_code

        def _failure(field: str) -> str:
            value = stats.get(field)
            return safe_llm_failure_code(value) if value else "none"

        fields = (
            "memcore_compaction status=%s stage=%s namespace=%s profile=%s reason=%s "
            "input_reported=%d tool_card_trigger=%d history_trigger=%d compaction_generation=%d "
            "projection_generation=%d tool_card_batches=%d tool_card_saved_estimate=%d "
            "before_estimate=%d after_estimate=%d source_turns=%d source_entries=%d summaries=%d "
            "summary_failure_code=%s tool_card_reason=%s tool_card_failure_code=%s history_fallback_reason=%s"
        )
        args = (
            status,
            str(stats.get("compaction_stage") or "none")[:16],
            str(namespace_hash or "unknown")[:16],
            profile,
            reason,
            _safe_int(stats.get("reported_input_tokens")),
            _safe_int(stats.get("tool_card_input_token_trigger")),
            _safe_int(stats.get("history_input_token_trigger")),
            _safe_int(stats.get("compaction_generation")),
            _safe_int(stats.get("projection_generation")),
            _safe_int(stats.get("tool_card_batch_count")),
            _safe_int(stats.get("estimated_tool_card_saved_tokens")),
            _safe_int(stats.get("before_projected_tokens")),
            _safe_int(stats.get("after_projected_tokens")),
            _safe_int(stats.get("source_turn_count")),
            _safe_int(stats.get("source_entry_count")),
            _safe_int(stats.get("summaries_created")),
            _failure("summary_failure_code"),
            _reason("tool_card_reason"),
            _failure("tool_card_failure_code"),
            _reason("history_fallback_reason"),
        )
        history_fallback_reason = _reason("history_fallback_reason")
        reported_input_tokens = _safe_int(stats.get("reported_input_tokens"))
        history_trigger = _safe_int(stats.get("history_input_token_trigger"))
        structural_stall_reasons = {
            "history_prefix_not_in_request",
            "tool_card_handoff_sources_not_in_request",
            "history_unpaired_tool_boundary",
            "history_pending_task_boundary",
            "history_prefix_no_savings",
        }
        structural_not_due_above_trigger = (
            status == "not_due"
            and history_trigger > 0
            and reported_input_tokens >= history_trigger
            and (
                reason in structural_stall_reasons
                or history_fallback_reason in structural_stall_reasons
            )
        )
        if (
            status in {"failed", "blocked_by_open_turn", "stale_batch"}
            or reason == "history_prefix_no_savings"
            or structural_not_due_above_trigger
        ):
            logger.warning(fields, *args)
        elif status == "compacted":
            logger.info(fields, *args)
        elif status in {"not_due", "busy", "cancelled"}:
            logger.debug(fields, *args)
        else:
            logger.warning(fields, *args)

    @classmethod
    def _log_compaction_result(
        cls,
        future: Any,
        *,
        namespace_hash: str = "unknown",
        requested_profile: str = "",
    ) -> None:
        if future.cancelled():
            logger.debug(
                "memcore_compaction status=cancelled namespace=%s profile=%s",
                str(namespace_hash or "unknown")[:16],
                str(requested_profile or "default")[:40],
            )
            return
        try:
            stats = future.result()
        except Exception as exc:
            logger.warning("memcore background compaction failed: %s", str(exc) or exc.__class__.__name__)
            return
        cls._log_compaction_stats(
            stats,
            namespace_hash=namespace_hash,
            requested_profile=requested_profile,
        )


write_logger = logging.getLogger("akane.engine")

class MemoryCompactionHostMixin:
    def _schedule_memcore_compaction(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        chat_model_override: str = "",
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            return manager.compact_due_background(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                provider_profile=self._chat_provider_protocol_for_memcore(chat_model_override=chat_model_override),
                chat_model_override=chat_model_override,
            )
        except Exception as exc:
            write_logger.warning("memcore compaction scheduling failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}



class MemorySummaryHostMixin:
    def _run_summary_cycle(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> None:
        manager = self._memcore_manager_if_enabled()
        if manager is not None:
            manager.compact_due_sync(
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                provider_profile=self._chat_provider_protocol_for_memcore(),
            )
