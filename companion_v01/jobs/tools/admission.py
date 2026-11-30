"""Admit tools and register original durable task payloads and handler ownership.

[关系说明] ../docs/execution_lifecycle.md#准入与受管交接
"""
from __future__ import annotations

import uuid
from typing import Any, Mapping

from companion_v01.channels.protocol import ClientMode
from companion_v01.jobs.contracts import HostJob, HostJobOwner
from companion_v01.jobs.agent_sessions import session_payload, control_coordinates, invocation_key
from companion_v01.jobs.results import _artifact_references, stored_tool_result
from companion_v01.jobs.tools.receipts import _job_accepted_result, _job_failure_result
from companion_v01.jobs.tools.requests import (
    HOST_TOOL_JOB_SOURCE,
    logger,
    _fingerprint,
    _safe_request_context,
)
from companion_v01.tools.contracts import ParentTaskScope, ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.protocol.references import task_reference
from companion_v01.tools.results.continuation import declared_followup


# Distinguishes "this caller has no contract to pass" from "the contract was
# read and the handler declares none".
_UNREAD_SPEC = object()


def _read_tool_spec(handler: Any) -> Any:
    """Read a handler contract, logging the reduction instead of hiding it."""
    getter = getattr(handler, "tool_spec", None)
    try:
        return getter() if callable(getter) else None
    except Exception as exc:
        logger.warning(
            "long tool contract unreadable: handler=%s error=%s",
            type(handler).__name__,
            type(exc).__name__,
        )
        return None


class ToolJobAdmissionMixin:
    def accepts(self, *, handler: Any, context: ToolExecutionContext, spec: Any = _UNREAD_SPEC) -> bool:
        """Whether this call should become a durable background job.

        The execution class and the client context are the only decision inputs.
        A contract already read while preparing the call is reused instead of
        being obtained from the handler a second time; callers that did not
        prepare one may leave ``spec`` unset for a single read here.
        """
        if not (
            context.execution_scope is None
            or context.execution_scope.pending_work is not None
            or (context.parent_task_scope is not None and context.parent_task_scope.pending_work is not None)
        ):
            return False
        if str(getattr(handler, "tool_type", "") or "").strip() == "run_command":
            return False
        if str(context.client_mode or "").strip().lower() not in {
            ClientMode.QQ_TEXT.value,
            ClientMode.DESKTOP_PET.value,
        }:
            return False
        declared = _read_tool_spec(handler) if spec is _UNREAD_SPEC else spec
        return str(getattr(declared, "execution_class", "sync") or "sync").strip().lower() == "long_task"

    def submit(
        self,
        *,
        capability_id: str,
        invocation_id: str,
        call: Mapping[str, Any],
        context: ToolExecutionContext,
        domain_profile_id: str = "",
        turn_id: str = "",
        handler: Any = None,
        managed: Any = None,
    ) -> ToolExecutionResult:
        try:
            selected = handler or self._resolve_handler(
                capability_id=capability_id, context=context, domain_profile_id=domain_profile_id)
            retain = getattr(selected, "retain_invocation", None)
            selected = retain() if callable(retain) else selected
        except Exception as exc:
            logger.error("failed to resolve long tool before admission: %s (%s)", capability_id, type(exc).__name__)
            return _job_failure_result(capability_id, "long_tool_handler_resolution_failed", context=context)
        if selected is None:
            return _job_failure_result(capability_id, "long_tool_handler_unavailable", context=context)
        try:
            return self._submit_retained(capability_id=capability_id, invocation_id=invocation_id,
                call=call, context=context, domain_profile_id=domain_profile_id, turn_id=turn_id,
                selected_handler=selected, managed=managed)
        finally:
            self._release_handler(selected)

    def _submit_retained(self, *, capability_id, invocation_id, call, context,
                         domain_profile_id, turn_id, selected_handler, managed=None):
        conversation_ref = ""
        task_scope = context.execution_scope
        parent_scope = context.parent_task_scope
        suppress_parent_wake = (
            (task_scope is not None)
            or (parent_scope is not None)
            or (context.result_consumer == "program")
        )
        origin_turn_id = str(turn_id or context.request_context.get("_host_origin_turn_id") or "")
        if context.agent_session is not None:
            conversation_ref = context.agent_session.conversation_ref
        elif task_scope is not None:
            conversation_ref = "task:" + task_scope.task_id
        elif self.conversation_ref_issuer is not None:
            try:
                conversation_ref = str(self.conversation_ref_issuer(context) or "").strip()
            except Exception:
                conversation_ref = ""
        if not conversation_ref and parent_scope is not None and parent_scope.task_id:
            conversation_ref = "task:" + str(parent_scope.task_id)
        if not conversation_ref:
            return _job_failure_result(capability_id, "job_conversation_context_unavailable", context=context)

        normalized_call = {
            str(key): value
            for key, value in dict(call or {}).items()
            if not str(key).startswith("_tool_")
        }
        admit = getattr(selected_handler, "admit_execution", None)
        if callable(admit):
            try:
                admission = admit(call=normalized_call, context=context)
            except Exception:
                logger.exception("long tool admission failed: %s", capability_id)
                return _job_failure_result(capability_id, "long_tool_admission_failed", context=context)
            blocked = getattr(admission, "result", None)
            if isinstance(blocked, ToolExecutionResult):
                return blocked
            admitted_call = getattr(admission, "call", None)
            if not isinstance(admitted_call, Mapping):
                return _job_failure_result(capability_id, "long_tool_admission_invalid", context=context)
            normalized_call = dict(admitted_call)
        policy = self._background_policy(selected_handler)
        if policy is None:
            return _job_failure_result(capability_id, "long_tool_policy_invalid", context=context)
        completion_mode, memory_mode = policy
        raw = getattr(getattr(selected_handler, "descriptor", None), "raw", {})
        default_followup = declared_followup(raw) if isinstance(raw, Mapping) and raw else (
            "none" if completion_mode == "silent" else "required")
        # Model-bound jobs publish a durable completion fact. The terminal
        # result decides whether that fact needs a model or direct delivery.
        completion_mode = "agent"
        if suppress_parent_wake:
            # The live task or program consumer consumes the terminal fact.
            # Never wake its parent character, including when recovery settles.
            completion_mode = "silent"
            memory_mode = "current_turn"
        payload = {
            **session_payload(context, goal_service=getattr(self.engine, "goal_service", None)),
            "call": normalized_call,
            "client_mode": str(context.client_mode or ""),
            "domain_profile_id": str(domain_profile_id or ""),
            "current_user_source_id": str(context.current_user_source_id or ""),
            "request_context": _safe_request_context(context.request_context),
            "followup": {"default": default_followup, "consumer": context.result_consumer,
                         "required": context.model_result_required or task_scope is not None},
        }
        if managed is not None:
            # Recovery must never reconstruct a different grant/target or
            # repeat an ordinary action whose original binding was lost.
            payload["managed_invocation"] = True
        if task_scope is not None:
            payload["task_scope"] = {"task_id": task_scope.task_id, "working_directory": task_scope.working_directory}
        if parent_scope is not None:
            payload["parent_task_id"] = str(parent_scope.task_id or "")
        coordinator = getattr(self.engine, "turn_coordinator", None)
        parent_token = coordinator.active_token(*control_coordinates(context)) if (
            coordinator is not None and task_scope is None and (context.result_consumer == "model" or parent_scope is not None)
        ) else ""
        if parent_token:
            payload["parent_turn_token"] = parent_token
        try:
            fingerprint = _fingerprint(normalized_call)
        except (TypeError, ValueError):
            return _job_failure_result(capability_id, "host_job_payload_not_json_safe", context=context)
        scope_key = (
            f"{context.agent_session.agent_id}:{parent_scope.task_id}"
            if context.agent_session is not None and parent_scope is not None and parent_scope.task_id
            else context.agent_session.agent_id if context.agent_session
            else task_scope.task_id if task_scope
            else parent_scope.task_id if parent_scope
            else ""
        )
        idempotency_key = invocation_key(scope_key, str(invocation_id or "").strip() or f"call_{uuid.uuid4().hex}")
        with self._lock:
            existing = self.store.get_by_key(owner=HostJobOwner(context.profile_user_id, context.session_id),
                capability_source=HOST_TOOL_JOB_SOURCE, capability_id=capability_id, idempotency_key=idempotency_key)
            # First-admission observation: retain it (including absence) on
            # retries. Effect/authority fields still pass the Store's unchanged
            # strict immutable comparison. The existing runtime lock prevents
            # simultaneous admissions from capturing two different revisions.
            if existing is not None:
                if "goal_ref" in existing.payload:
                    payload["goal_ref"] = existing.payload["goal_ref"]
                else:
                    payload.pop("goal_ref", None)
            created = self.store.create(
                owner=HostJobOwner(context.profile_user_id, context.session_id),
                capability_source=HOST_TOOL_JOB_SOURCE,
                capability_id=capability_id,
                payload=payload,
                idempotency_key=idempotency_key,
                argument_fingerprint=fingerprint,
                character_pack_id=context.character_pack_id,
                channel=context.client_mode,
                delivery_target=conversation_ref,
                turn_id=str(origin_turn_id or context.current_user_source_id or invocation_id or ""),
                tool_call_id=str(invocation_id or ""),
                completion_mode=completion_mode,
                memory_mode=memory_mode,
            )
        if not created.get("ok"):
            return _job_failure_result(capability_id, str(created.get("reason") or "host_job_create_failed"), context=context)

        job_id = str(created.get("job_id") or "")
        owner = HostJobOwner(context.profile_user_id, context.session_id)
        work = self.completion_work.current(owner=owner, character_pack_id=context.character_pack_id,
            channel=context.client_mode, turn_id=origin_turn_id) if not suppress_parent_wake else None
        if work is not None:
            try:
                admitted_job = self.store.get(job_id, owner=owner)
                if admitted_job is not None:
                    self.completion_work.track(admitted_job, wait=False if managed is not None else not bool(call.get("finish_turn")))
            except Exception as exc:
                # Registration already happened. A failed read cannot erase it
                # or prevent the worker/idle completion path from settling it.
                logger.error("completion reference unavailable: %s", type(exc).__name__)
        check_grant = getattr(selected_handler, "invocation_grant_active", None)
        if callable(check_grant) and not check_grant():
            self.store.revoke_job_capability(job_id, owner=HostJobOwner(context.profile_user_id, context.session_id))
        if parent_token and coordinator.stop_requested(parent_token):
            control_profile, control_session = control_coordinates(context)
            self._revoke_turn(profile_user_id=control_profile, session_id=control_session, turn_token=parent_token)
        pending_works = [
            scope.pending_work
            for scope in (task_scope, parent_scope)
            if scope is not None and scope.pending_work is not None
        ]
        if pending_works:
            owner = HostJobOwner(context.profile_user_id, context.session_id)
            def inspect():
                job = self.store.get(job_id, owner=owner)
                if job is None:
                    return {"status": "unknown", "reason": "host_job_not_found"}
                if job.status in {"queued", "running"}:
                    return None
                if job.model_consumed_by:
                    return {"status": job.status, "already_observed": True}
                from companion_v01.jobs.results import completion_result
                return {"status": job.status, "summary": job.result_summary,
                        "reason": job.last_error, "artifacts": list(job.artifacts),
                        "_execution_result": completion_result(job, store=self.store)}
            for pending_work in pending_works:
                pending_work.track(job_id, inspect=inspect,
                                   cancel=lambda: self.store.request_cancel(job_id, owner=owner))
        existing = created.get("job")
        existing_status = str(getattr(existing, "status", "") or "")
        if created.get("status") != "duplicate" or existing_status == "queued":
            # Freeze outside the job lock: publication revokes jobs while
            # holding the generation lock, so the reverse order can deadlock.
            retain = getattr(selected_handler, "retain_invocation", None)
            try:
                candidate = retain() if callable(retain) else selected_handler
            except Exception as exc:
                logger.error("failed to retain long tool worker: %s (%s)", capability_id, type(exc).__name__)
                return self._submission_failed(
                    capability_id, job_id, owner=HostJobOwner(context.profile_user_id, context.session_id),
                    reason="long_tool_handler_retention_failed", settle_queued=created.get("status") != "duplicate",
                    context=context)
            with self._lock:
                admitted = self._admitted_handlers.setdefault(job_id, candidate)
                if managed is not None:
                    self._managed_calls.setdefault(job_id, managed)
            if admitted is not candidate:
                self._release_handler(candidate)
            scheduled = self._schedule(job_id)
            if not scheduled.get("ok"):
                with self._lock:
                    removed = self._admitted_handlers.pop(job_id, None)
                    self._managed_calls.pop(job_id, None)
                self._release_handler(removed)
                return self._submission_failed(
                    capability_id, job_id, owner=HostJobOwner(context.profile_user_id, context.session_id),
                    reason=str(scheduled.get("reason") or "host_job_schedule_failed"),
                    settle_queued=created.get("status") != "duplicate",
                    context=context)
        elif (
            isinstance(existing, HostJob)
            and existing.completion_status == "pending"
            and not (existing.completion_mode == "silent" and existing.memory_mode == "current_turn")
            and not suppress_parent_wake
        ):
            self._schedule_completion(existing)

        result = _job_accepted_result(
            capability_id,
            job_id=job_id,
            task_ref=task_reference(self.store, context, job_id),
            duplicate=created.get("status") == "duplicate",
            job_status=existing_status or "queued",
            control_state=str(getattr(existing, "control_state", "") or ("paused" if existing_status == "paused" else "running")),
            followup_default=(existing.payload.get("followup") or {}).get("default", default_followup)
                if isinstance(existing, HostJob) else default_followup,
            context=context,
        )
        return result

    def record_completed_child(
        self,
        *,
        context: ToolExecutionContext,
        capability_id: str,
        call: Mapping[str, Any] | None,
        result: ToolExecutionResult,
        status: str = "",
        last_error: str = "",
        invocation_id: str = "",
        parent_task_scope: ParentTaskScope | None = None,
    ) -> dict[str, Any]:
        """Persist a finished synchronous child tool result without entering queued."""
        if not isinstance(context, ToolExecutionContext):
            return {"ok": False, "reason": "tool_execution_context_required"}
        if not isinstance(result, ToolExecutionResult):
            return {"ok": False, "reason": "tool_execution_result_required"}
        capability = str(capability_id or result.tool_type or "").strip()
        if not capability:
            return {"ok": False, "reason": "capability_id_required"}

        task_scope = context.execution_scope
        effective_parent = parent_task_scope if parent_task_scope is not None else context.parent_task_scope
        normalized_call = {
            str(key): value
            for key, value in dict(call or {}).items()
            if not str(key).startswith("_tool_")
        }
        try:
            fingerprint = _fingerprint(normalized_call)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "host_job_payload_not_json_safe"}

        raw_status = str(status or "").strip().lower()
        if raw_status in {"completed", "ok", "success", "succeeded"}:
            terminal_status = "succeeded"
        elif raw_status in {"failed", "rejected", "error", "unavailable", "blocked", "timed_out"}:
            terminal_status = "failed"
        elif raw_status == "cancelled":
            terminal_status = "cancelled"
        elif raw_status:
            return {"ok": False, "reason": "host_job_terminal_status_invalid"}
        else:
            hook_status = "succeeded"
            hook_fn = getattr(self.engine, "_tool_hook_result_status", None)
            if callable(hook_fn):
                hook_status, hook_reason = hook_fn(result)
            else:
                hook_reason = ""
            if hook_status == "cancelled":
                terminal_status = "cancelled"
            elif hook_status != "succeeded":
                terminal_status = "failed"
            else:
                terminal_status = "succeeded"
            if not last_error and hook_reason:
                last_error = str(hook_reason)

        error_text = str(last_error or "").strip()
        if terminal_status in {"failed", "cancelled"} and not error_text:
            cap = result.capability_result
            if cap is not None and getattr(cap, "reason", ""):
                error_text = str(cap.reason)
            else:
                error_text = terminal_status
        if terminal_status == "succeeded":
            error_text = ""

        try:
            stored_result = stored_tool_result(result)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "host_job_result_not_json_safe"}
        artifacts = _artifact_references(result)
        summary = str(
            result.followup_context
            or (result.followup_envelope.content if result.followup_envelope is not None else "")
            or ""
        )

        payload: dict[str, Any] = {
            **session_payload(context, goal_service=getattr(self.engine, "goal_service", None)),
            "call": normalized_call,
            "client_mode": str(context.client_mode or ""),
            "current_user_source_id": str(context.current_user_source_id or ""),
            "request_context": _safe_request_context(context.request_context),
            "followup": {"default": "none", "consumer": context.result_consumer, "required": False},
        }
        if task_scope is not None:
            payload["task_scope"] = {"task_id": task_scope.task_id, "working_directory": task_scope.working_directory}
        if effective_parent is not None and str(effective_parent.task_id or "").strip():
            payload["parent_task_id"] = str(effective_parent.task_id).strip()

        scope_key = (
            f"{context.agent_session.agent_id}:{effective_parent.task_id}"
            if context.agent_session is not None and effective_parent is not None and effective_parent.task_id
            else context.agent_session.agent_id if context.agent_session is not None
            else task_scope.task_id if task_scope is not None
            else str(effective_parent.task_id) if effective_parent is not None and effective_parent.task_id
            else ""
        )
        idempotency_key = invocation_key(
            scope_key,
            str(invocation_id or "").strip() or f"child_{uuid.uuid4().hex}",
        )
        owner = HostJobOwner(context.profile_user_id, context.session_id)
        created = self.store.record_completed_child(
            owner=owner,
            capability_source=HOST_TOOL_JOB_SOURCE,
            capability_id=capability,
            payload=payload,
            idempotency_key=idempotency_key,
            argument_fingerprint=fingerprint,
            status=terminal_status,
            result_summary=summary,
            last_error=error_text,
            artifacts=artifacts,
            result=stored_result,
            character_pack_id=str(context.character_pack_id or ""),
            channel=str(context.client_mode or ""),
            turn_id=str(context.request_context.get("_host_origin_turn_id") or ""),
            tool_call_id=str(invocation_id or ""),
        )
        if not created.get("ok"):
            return {
                "ok": False,
                "reason": str(created.get("reason") or "host_job_record_completed_child_failed"),
            }
        job_id = str(created.get("job_id") or "")
        reference = task_reference(self.store, context, job_id)
        return {
            "ok": True,
            "job_id": job_id,
            "task_ref": reference,
            "status": terminal_status,
            "duplicate": created.get("status") == "duplicate",
        }

    def _resolve_handler(
        self,
        *,
        capability_id: str,
        context: ToolExecutionContext,
        domain_profile_id: str,
    ) -> Any:
        client_payload = {"client_mode": str(context.client_mode or "")}
        client_context = self.engine._resolve_client_protocol_context(client_payload)
        handlers = self.engine._resolve_tool_handlers(
            client_context=client_context,
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            domain_profile_id=str(domain_profile_id or ""),
        )
        return handlers.get(str(capability_id or ""))

    @staticmethod
    def _background_policy(handler: Any) -> tuple[str, str] | None:
        getter = getattr(handler, "background_job_policy", None)
        try:
            policy = getter() if callable(getter) else ("agent", "timeline")
        except Exception:
            return None
        if not isinstance(policy, tuple) or len(policy) != 2:
            return None
        completion = str(policy[0] or "agent").strip().lower()
        memory = str(policy[1] or "timeline").strip().lower()
        if completion not in {"agent", "silent"}:
            return None
        if memory not in {"current_turn", "timeline"}:
            return None
        return completion, memory
