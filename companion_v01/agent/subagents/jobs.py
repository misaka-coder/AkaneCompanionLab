"""Durable child executions using the shared Host Job authority."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import uuid
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from companion_v01.jobs.contracts import HostJob, HostJobOwner, JOB_TERMINAL_STATUSES
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.store.agent_recovery import validated_agent_recovery
from .providers import SubagentProviderRegistry
from .contracts import SubagentRunResult, SubagentStartRequest
from ..controls.coordinator import may_control_actor_task
from companion_v01.jobs.due import HostLoopDuePort
from .recovery import (RouteReferenceRegistry, recovery_checkpoint, recovery_revision, next_checkpoint,
                       EPISODE_SECONDS)


HOST_SUBAGENT_JOB_SOURCE = "subagent"
HOST_SUBAGENT_SESSION_SOURCE = "subagent_session"
logger = logging.getLogger("akane.host_subagent_jobs")


class HostSubagentJobRuntime:
    """Persist child runs and reuse their history without another state machine."""

    def __init__(
        self,
        *,
        store: HostJobStore,
        providers: SubagentProviderRegistry,
        provider_name: str,
        background_tasks: Any,
        completion_publisher: Callable[[HostJob], Any] | None = None,
        task_controller: Callable[[str, str], dict[str, Any]] | None = None,
        completion_work: Any = None,
        memory_deleter: Callable[..., dict[str, Any]] | None = None,
        goal_continuation: Any = None,
        due_port: HostLoopDuePort | None = None,
        recovery_route_resolver: Callable[[HostJob], Any] | None = None,
    ) -> None:
        self.store = store
        self.providers = providers
        self.provider_name = str(provider_name or "").strip()
        self.background_tasks = background_tasks
        self.completion_publisher = completion_publisher
        self.task_controller = task_controller
        self.completion_work = completion_work
        self.memory_deleter = memory_deleter
        self.goal_continuation = goal_continuation
        self._scheduled: set[str] = set()
        self._lock = threading.RLock()
        self._shutdown = threading.Event()
        self.due_port = due_port or HostLoopDuePort()
        self.recovery_route_resolver = recovery_route_resolver
        self._route_references = RouteReferenceRegistry()
        self._project_references: dict[str, tuple[str, str]] = {}
        self._manual_confirmations: dict[str, dict[str, str]] = {}
        self._due_handles: dict[str, Any] = {}
        self._recovery_observer: Callable[[HostJob, dict[str, Any]], Any] | None = None
        self._terminal_observers: list[Callable[[HostJob], None]] = []

    def request_shutdown(self) -> None:
        self._shutdown.set()
        with self._lock:
            handles = list(self._due_handles.values())
            self._due_handles.clear()
        for handle in handles:
            self.due_port.cancel_due(handle)

    def bind_loop(self, loop) -> None:
        self.due_port.bind_loop(loop)

    def bind_recovery_observer(self, observer: Callable[[HostJob, dict[str, Any]], Any]) -> None:
        """Display projection only; it cannot authorize or settle recovery."""
        self._recovery_observer = observer

    def bind_terminal_observer(self, callback: Callable[[HostJob], None]) -> None:
        """Register a terminal-job observer once; callbacks never gate execution."""
        if not callable(callback):
            return
        with self._lock:
            if callback not in self._terminal_observers:
                self._terminal_observers.append(callback)

    def _notify_terminal_observers(self, terminal: HostJob | None) -> None:
        if terminal is None or terminal.status not in JOB_TERMINAL_STATUSES:
            return
        with self._lock:
            observers = list(self._terminal_observers)
        for observer in observers:
            try:
                observer(terminal)
            except Exception:
                logger.warning("subagent terminal observer failed: %s", terminal.job_id, exc_info=True)

    def _emit_recovery_state(self, job_id: str, owner: HostJobOwner) -> None:
        try:
            job = self.store.get(job_id, owner=owner)
            if job is None or not recovery_checkpoint(job):
                return
            recovery = self.recovery_snapshot(job)
            revision = recovery_revision(job)
            snapshot = {"run_id": job_id, "execution_epoch": job.attempts,
                        "state_revision": revision, "recovery": recovery}
            self.record_progress(agent_id=str(job.payload.get("child_session_id") or ""), run_id=job_id,
                owner=owner, event={"type": "model_recovery", "progress_id": f"recovery-state-v1:{revision}",
                    "execution_epoch": job.attempts, "state_revision": revision,
                    "stage": str(recovery.get("stage") or "cleared")})
            if self._recovery_observer is not None:
                self._recovery_observer(job, snapshot)
        except Exception:
            logger.warning("subagent recovery observation unavailable", exc_info=False)

    def bind_project(self, agent_id, *, owner, working_directory, project_id="", defer_if_busy=False):
        with self._lock:
            return self.store.rebind_subagent_project(agent_id, owner=owner, working_directory=working_directory,
                                                     project_id=project_id, defer_if_busy=defer_if_busy)

    @staticmethod
    def bound_working_directory(job: HostJob) -> str:
        """The child's own project: an explicit rebinding wins over the payload."""

        checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
        binding = checkpoint.get("project_binding") if isinstance(checkpoint.get("project_binding"), dict) else {}
        return str(binding.get("working_directory", (job.payload or {}).get("working_directory", "")))

    def register(self, *, owner: HostJobOwner, label: str, character_pack_id: str, channel: str,
                 actor_id: str, idempotency_key: str, conversation_ref: str,
                 working_directory: str = "", snapshot_id: str = "",
                 initialize_snapshot: Callable[[str, bool], None] | None = None) -> dict[str, Any]:
        """Register a named, idle session; this host operation never runs a model."""
        if not label.strip() or len(label) > 80 or "\x00" in label:
            return {"ok": False, "reason": "subagent_label_invalid"}
        if not conversation_ref:
            return {"ok": False, "reason": "subagent_conversation_context_unavailable"}
        # Disjoint IDs: an unpublished snapshot left by a crash is never adopted
        # by the default empty-session path, even for the same registration key.
        agent_id = (_snapshot_session_id(owner, idempotency_key) if snapshot_id
                    else _child_session_id(owner, idempotency_key))
        payload = {"child_session_id": agent_id, "label": label.strip(), "working_directory": working_directory,
                   "execution_context": {"actor_stable_id": actor_id}, "origin": "registration"}
        with self._lock:
            if snapshot_id:
                payload["dispatch_snapshot_id"] = snapshot_id
                old = self.store.get_by_key(owner=owner, capability_source=HOST_SUBAGENT_SESSION_SOURCE,
                    capability_id="register_subagent", idempotency_key=idempotency_key)
                if old is not None and (old.character_pack_id != character_pack_id or old.channel != channel
                        or old.payload != payload):
                    return {"ok": False, "reason": "subagent_snapshot_registration_conflict"}
                if initialize_snapshot is None:
                    return {"ok": False, "reason": "subagent_snapshot_boundary_unavailable"}
                try:
                    initialize_snapshot(agent_id, old is not None)
                except Exception:
                    logger.warning("subagent context snapshot unavailable", exc_info=False)
                    return {"ok": False, "reason": "subagent_snapshot_unavailable"}
            created = self.store.create(owner=owner, capability_source=HOST_SUBAGENT_SESSION_SOURCE,
                capability_id="register_subagent", payload=payload, idempotency_key=idempotency_key,
                argument_fingerprint=_fingerprint(payload), character_pack_id=character_pack_id, channel=channel,
                delivery_target=conversation_ref, completion_mode="silent", memory_mode="current_turn")
            if not created.get("ok"):
                return created
            job_id = created["job_id"]
            record = self.store.subagent_record(agent_id, owner=owner,
                character_pack_id=character_pack_id, channel=channel)
            if record["deleted"] or record["deleting"]:
                return {"ok": False, "reason": "subagent_deleted"}
            job = self.store.get(job_id, owner=owner)
            if job.status == "queued":
                claimed = self.store.claim(job_id, worker_id="subagent-registration")
                if not claimed.get("ok"):
                    return claimed
                saved = self.store.succeed(job_id, claim_token=claimed["claim_token"], result_summary="Session registered.")
                if not saved.get("ok"):
                    return saved
            elif job.status != "succeeded":
                return {"ok": False, "reason": "subagent_registration_incomplete"}
            return {"ok": True, "status": "registered", "agent_id": agent_id,
                    "duplicate": created.get("status") == "duplicate"}

    def record_progress(self, *, agent_id: str, run_id: str, owner: HostJobOwner,
                        event: dict[str, Any]) -> dict[str, Any]:
        """Persist one public process fact; observations never gate the run."""

        if not str(run_id or "").strip():
            return {"ok": False, "reason": "subagent_run_required"}
        try:
            return self.store.append_subagent_progress(run_id, owner=owner,
                                                       event={**dict(event), "agent_id": str(agent_id or "")})
        except Exception:
            logger.warning("subagent progress record failed: %s", run_id)
            return {"ok": False, "reason": "subagent_progress_record_failed"}

    def resolve_target(self, target, *, owner, character_pack_id="", channel=""):
        """Resolve a stable ID or an unambiguous name in the accessible collection."""
        scope = dict(owner=owner, character_pack_id=character_pack_id, channel=channel)
        value = str(target or "").strip()
        record = self.store.subagent_record(value, **scope)
        if record and not record["deleted"] and not record["deleting"]:
            return {"ok": True, "agent_id": value}
        matches, cursor = [], 0
        while True:
            page = self.store.list_subagents(cursor=cursor, limit=50, include_archived=True, **scope)
            matches.extend(item for item in page["agents"] if item["label"] == value and item["status"] != "deleting")
            cursor = page.get("next_cursor")
            if cursor is None:
                break
        if len(matches) == 1:
            return {"ok": True, "agent_id": matches[0]["agent_id"]}
        return {"ok": False, "reason": "subagent_target_ambiguous" if matches else "subagent_not_found",
                "candidates": matches}

    def session(self, agent_id: str, *, owner: HostJobOwner, character_pack_id: str = "",
                channel: str = "") -> dict[str, Any]:
        """Public, model-free view of one child: status, project and receipts."""

        record = self.store.subagent_record(agent_id, owner=owner, character_pack_id=character_pack_id, channel=channel)
        if record is None or record["deleted"] or record["deleting"]:
            return {"ok": False, "reason": "subagent_not_found"}
        latest = record["job"]
        job = self.store.subagent_run_head(latest.job_id) or latest
        payload = job.payload or {}
        if character_pack_id and job.character_pack_id != character_pack_id:
            return {"ok": False, "reason": "subagent_not_found"}
        if channel and job.channel != channel:
            return {"ok": False, "reason": "subagent_not_found"}
        checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
        inputs = [dict(item) for item in list(checkpoint.get("inputs") or []) if isinstance(item, dict)]
        return {
            "ok": True,
            "agent_id": agent_id,
            "job_id": job.job_id,
            "latest_job_id": latest.job_id,
            "label": str(payload.get("label") or ""),
            "archived": record["archived"],
            "status": "idle" if job.capability_source == HOST_SUBAGENT_SESSION_SOURCE else job.status,
            "control_state": "" if job.capability_source == HOST_SUBAGENT_SESSION_SOURCE else job.control_state,
            "project": {"working_directory": self.bound_working_directory(job),
                        "project_id": str((checkpoint.get("project_binding") or {}).get("project_id") or "")},
            "pending_inputs": [{"message_id": str((item.get("message") or {}).get("message_id") or ""),
                                "task": str(item.get("task") or "")[:500]} for item in inputs if not item.get("consumed")],
            "reply": {"message_id": str(payload.get("message_id") or ""),
                      "reply_to": str(payload.get("reply_to") or ""),
                      "status": job.status,
                      "text": "" if job.capability_source == HOST_SUBAGENT_SESSION_SOURCE else str(job.result_summary or "")[:4000],
                      "reason": str(job.last_error or "")[:500]},
            "completion": {"status": job.completion_status,
                           "model_consumed": bool(job.model_consumed_by),
                           "delivery": dict(job.delivery_receipt or {})},
            "progress": self.store.subagent_progress(job.job_id, owner=owner),
            "artifacts": [dict(item) for item in job.artifacts],
            "origin": str(payload.get("origin") or "delegation"),
            "execution_epoch": job.attempts,
            "state_revision": recovery_revision(job),
            "recovery": self.recovery_snapshot(job),
        }

    def history(self, agent_id: str, *, owner: HostJobOwner, character_pack_id: str = "",
                channel: str = "", cursor: int = 0,
                limit: int = 20) -> dict[str, Any]:
        """Paginated public record: runs, accepted messages and final answers."""

        record = self.store.subagent_record(agent_id, owner=owner, character_pack_id=character_pack_id,
                                            channel=channel)
        if record is None or record["deleted"] or record["deleting"]:
            return {"ok": False, "reason": "subagent_not_found"}
        job = record["job"]
        if character_pack_id and job.character_pack_id != character_pack_id:
            return {"ok": False, "reason": "subagent_not_found"}
        if channel and job.channel != channel:
            return {"ok": False, "reason": "subagent_not_found"}
        limit = max(1, min(50, int(limit)))
        page = self.store.subagent_history(agent_id, owner=owner, cursor=max(0, int(cursor)), limit=limit)
        entries: list[dict[str, Any]] = []
        for run in page["runs"]:
            payload = run.payload or {}
            checkpoint = run.checkpoint if isinstance(run.checkpoint, dict) else {}
            entries.append({
                "kind": "run",
                "sequence": run.sequence,
                "job_id": run.job_id,
                "status": run.status,
                "origin": str(payload.get("origin") or "delegation"),
                "message_id": str(payload.get("message_id") or ""),
                "reply_to": str(payload.get("reply_to") or ""),
                "task": str(payload.get("task") or "")[:1000],
                "answer": str(run.result_summary or "")[:4000],
                "reason": str(run.last_error or "")[:500],
                "progress": [dict(item) for item in list(checkpoint.get("progress") or [])
                             if isinstance(item, dict)],
                "inputs": [dict(item) for item in checkpoint.get("inputs", [])],
                "artifacts": [dict(item) for item in run.artifacts],
            })
        return {"ok": True, "agent_id": agent_id, "entries": entries,
                "next_cursor": page["next_cursor"], "total": page["total"]}

    def submit(
        self,
        *,
        owner: HostJobOwner,
        task: str,
        label: str = "",
        working_directory: str = "",
        next_working_directory: str | None = None,
        allowed_tools: tuple[str, ...] = (),
        model: str = "",
        reasoning_effort: str = "",
        execution_context: dict[str, str] | None = None,
        conversation_ref: str,
        character_pack_id: str = "",
        channel: str = "",
        turn_id: str = "",
        tool_call_id: str = "",
        idempotency_key: str = "",
        agent_id: str = "",
        message_id: str = "",
        sender_kind: str = "",
        sender_id: str = "",
        reply_to: str = "",
        reply_delivery: dict[str, Any] | None = None,
        origin: str = "delegation",
        artifacts: tuple[dict[str, str], ...] = (),
        input_record: dict[str, Any] | None = None,
        allow_other_actor: bool = False,
        completion_mode: str = "agent",
        only_if_idle: bool = False,
        room_post_guard: Callable[[sqlite3.Connection], str] | None = None,
        separate_turn: bool = False,
    ) -> dict[str, Any]:
        # Read the latest run and admit its successor as one local transition.
        # The lock never spans model/tool execution.
        with self._lock:
            stable_key = str(idempotency_key or message_id or tool_call_id or f"subagent:{uuid.uuid4().hex}")
            if not isinstance(task, str) or not task.strip() or len(task) > 24000 or "\x00" in task:
                return {"ok": False, "reason": "subagent_task_invalid"}
            origin_kind = str(origin or "delegation").strip().lower()
            if origin_kind not in {"delegation", "dialogue"}:
                return {"ok": False, "reason": "subagent_origin_invalid"}
            message = {"message_id": str(message_id or ""), "sender_kind": str(sender_kind or ""),
                       "sender_id": str(sender_id or ""), "reply_to": str(reply_to or ""),
                       "artifacts": [dict(item) for item in artifacts], "reply_delivery": dict(reply_delivery or {}),
                       "origin": origin_kind, "input_record": dict(input_record or {})}
            child_session_id = str(agent_id or _child_session_id(owner, stable_key))
            request = SubagentStartRequest(
                task=task, child_session_id=child_session_id,
                parent_profile_user_id=owner.profile_user_id, parent_session_id=owner.session_id,
                label=str(label or ""), working_directory=str(working_directory or ""),
                allowed_tools=tuple(allowed_tools or ()), model=str(model or ""),
                reasoning_effort=str(reasoning_effort or ""), execution_context=dict(execution_context or {}),
                message_id=message["message_id"], sender_kind=message["sender_kind"],
                sender_id=message["sender_id"], reply_to=message["reply_to"],
                artifacts=artifacts, input_record=dict(input_record or {}))
            if agent_id:
                if not re.fullmatch(r"subagent_[a-f0-9]{32}", agent_id):
                    return {"ok": False, "reason": "subagent_id_invalid"}
                prior = self.store.subagent_record(agent_id, owner=owner, character_pack_id=character_pack_id,
                    channel=channel)
                if not prior:
                    return {"ok": False, "reason": "subagent_not_found"}
                if prior["deleted"] or prior["deleting"]:
                    return {"ok": False, "reason": "subagent_deleted"}
                # A follow-up task keeps the session's chosen name.
                label = str(prior["job"].payload.get("label") or label)
                previous = prior["job"]
                next_binding = (previous.checkpoint or {}).get("next_project_binding")
                known = self.store.subagent_message_record(message_id, owner=owner) if message_id else None
                if known is not None:
                    original = known["job"]
                    if (original.payload.get("child_session_id") != child_session_id
                            or known["message"]["task"] != task or known["message"]["message"] != message):
                        return {"ok": False, "reason": "subagent_input_idempotency_collision"}
                    return {"ok": True, "status": "accepted", "duplicate": True, "job_id": original.job_id,
                            "child_session_id": child_session_id, "agent_id": child_session_id,
                            "job_status": original.status, "control_state": original.control_state}
                receipt = self.store.subagent_input_receipt(agent_id, stable_key, owner=owner)
                if receipt:
                    if receipt["task"] != task or dict(receipt.get("message") or {}) != message:
                        return {"ok": False, "reason": "subagent_input_idempotency_collision"}
                    return {"ok": True, "status": "steered", "duplicate": True, "job_id": receipt["job_id"],
                            "child_session_id": agent_id, "agent_id": agent_id, "job_status": previous.status,
                            "control_state": previous.control_state}
                # A later actor may already be queued. The initiator/owner can
                # still address the current head without entering that actor's run.
                head = self.store.subagent_run_head(previous.job_id)
                if only_if_idle and (head or previous).status not in JOB_TERMINAL_STATUSES:
                    # The same admission lock also protects human input. A wake
                    # must never steer it or enqueue behind it after an idle probe.
                    return {"ok": False, "status": "rejected", "reason": "initiative_agent_busy"}
                if head is not None and self.bound_working_directory(head) != working_directory:
                    return {"ok": False, "reason": "subagent_workspace_changed"}
                if head is not None and may_control_actor_task(
                        str(head.payload.get("execution_context", {}).get("actor_stable_id") or ""),
                        str((execution_context or {}).get("actor_stable_id") or ""), operator=allow_other_actor):
                    previous = head
                prior_context = previous.payload.get("execution_context") or {}
                same_authority = may_control_actor_task(str(prior_context.get("actor_stable_id") or ""),
                    str((execution_context or {}).get("actor_stable_id") or ""), operator=allow_other_actor)
                if not separate_turn and room_post_guard is None and previous.status in {"queued", "running", "paused"} and same_authority:
                    if self.bound_working_directory(previous) != working_directory:
                        return {"ok": False, "reason": "subagent_workspace_changed"}
                    admitted = self.store.append_subagent_input(previous.job_id, owner=owner,
                        source_id=stable_key, task=task, message=message,
                        next_run={"payload": {"label": label,
                            "working_directory": request.working_directory,
                            "allowed_tools": list(request.allowed_tools), "model": request.model,
                            "reasoning_effort": request.reasoning_effort,
                            "execution_context": dict(request.execution_context)},
                            "delivery_target": str(conversation_ref or previous.delivery_target), "completion_mode": completion_mode,
                            "turn_id": turn_id, "tool_call_id": tool_call_id})
                    if admitted.get("ok"):
                        successor = admitted.get("job_id")
                        if successor:
                            self._emit_recovery_state(previous.job_id, owner)
                            # An earlier input from another actor may precede this
                            # successor. Wake the actual head after retiring the wait.
                            self._schedule_next(previous.job_id)
                            return {**admitted, "agent_id": agent_id, "child_session_id": agent_id}
                        return {**admitted, "status": "steered", "job_id": previous.job_id,
                                "agent_id": agent_id, "child_session_id": agent_id, "job_status": previous.status,
                                "control_state": previous.control_state}
                    # It may have closed between the read and mailbox admission.
                    if admitted.get("reason") not in {"subagent_execution_finished", "subagent_execution_finishing"}:
                        return admitted
                if next_binding is not None:
                    working_directory = next_binding["working_directory"]
                elif next_working_directory is not None:
                    working_directory = next_working_directory
            request = replace(request, label=str(label or ""), working_directory=str(working_directory or ""))
            reason = self.providers.validate(self.provider_name, request)
            if reason:
                return {"ok": False, "status": "failed", "reason": reason}
            reference = str(conversation_ref or "").strip()
            if not reference:
                return {"ok": False, "status": "failed", "reason": "subagent_conversation_context_unavailable"}
            payload = _request_payload(request)
            payload["origin"] = origin_kind
            if reply_delivery:
                payload["reply_delivery"] = dict(reply_delivery)
            fingerprint = _fingerprint(payload)
            created = self.store.create(
                owner=owner,
                capability_source=HOST_SUBAGENT_JOB_SOURCE,
                capability_id="spawn_subagent",
                payload=payload,
                idempotency_key=stable_key,
                argument_fingerprint=fingerprint,
                character_pack_id=character_pack_id,
                channel=channel,
                delivery_target=reference,
                turn_id=turn_id,
                tool_call_id=tool_call_id,
                completion_mode=completion_mode,
                memory_mode="current_turn",
                room_post_guard=room_post_guard,
            )
            if not created.get("ok"):
                return {
                    "ok": False,
                    "status": "failed",
                    "reason": str(created.get("reason") or "subagent_job_create_failed"),
                }
            job_id = str(created.get("job_id") or "")
            existing = created.get("job") if isinstance(created.get("job"), HostJob) else None
            existing_status = str(getattr(existing, "status", "") or "")
            if created.get("status") != "duplicate" or existing_status == "queued":
                if not self._schedule(job_id):
                    self._settle_scheduler_failure(job_id, owner=owner)
                    return {
                        "ok": False,
                        "status": "failed",
                        "reason": "subagent_scheduler_failed",
                        "job_id": job_id,
                    }
            elif existing is not None and existing.completion_status == "pending":
                self._publish(existing)
            return {
                "ok": True,
                "status": "accepted",
                "reason": "subagent_job_persisted",
                "job_id": job_id,
                "job_status": existing_status or "queued",
                "control_state": str(getattr(existing, "control_state", "") or ("paused" if existing_status == "paused" else "running")).strip().lower(),
                "child_session_id": str((existing.payload if existing else payload).get("child_session_id") or ""),
                "agent_id": child_session_id,
                "duplicate": created.get("status") == "duplicate",
            }

    def input_is_waiting(self, job_id: str, *, owner: HostJobOwner) -> bool:
        """Observe one admitted input, not the Agent's newer queue head.

        Missing/terminal records are no longer in flight. Unknown states and
        read failures stay pending; this query never advances or recovers work.
        """
        try:
            job = self.store.get(job_id, owner=owner)
            return job is not None and job.status not in JOB_TERMINAL_STATUSES
        except Exception:
            logger.warning("subagent input status unavailable", exc_info=False)
            return True

    def recover(self) -> int:
        scheduled = 0
        for job_id in self.store.pending_job_ids(capability_source=HOST_SUBAGENT_JOB_SOURCE, include_future=True):
            if self._schedule(job_id):
                scheduled += 1
        return scheduled

    def recovery_snapshot(self, job: HostJob) -> dict[str, Any]:
        value = recovery_checkpoint(job)
        if not value:
            return {}
        supported = validated_agent_recovery(job) is not None
        if supported and value.get("stage") == "cleared":
            return {}
        stage = str(value.get("stage") or "manual_required") if supported else "manual_required"
        handoff = value.get("handoff") or {} if supported else {}
        reason = str(value.get("manual_reason") or "") if supported else "recovery_unsupported"
        stopped = job.status in JOB_TERMINAL_STATUSES or job.cancel_requested or bool(job.scope_revoked_reason)
        due = max(float(job.available_at), float(value.get("retry_after_at") or 0) if supported else 0)
        can_continue = supported and job.status == "paused" and not stopped and time.time() >= due
        return {"stage": stage, "last_failure": dict(handoff.get("failure") or {}),
                "actual_attempts": (value.get("episode") or {}).get("actual_requests") if supported else None,
                "next_retry_at": due if stage == "waiting_service" else None,
                "stoppable": not stopped, "continuable": can_continue,
                "continue_block_reason": reason or ("retry_after_pending" if time.time() < due else ""),
                "reason": reason}

    def continue_recovery(self, job_id: str, *, owner: HostJobOwner, expected_execution_epoch: int,
                          expected_revision: int, request_id: str) -> dict[str, Any]:
        """Explicit confirmation of the current route, along the original Job."""
        with self._lock:
            current = self.store.get(job_id, owner=owner)
            first = (current is not None and current.attempts == expected_execution_epoch
                     and recovery_checkpoint(current).get("revision") == expected_revision)
            if first:
                goal_ref = recovery_checkpoint(current).get("goal_ref") or {}
                if (goal_ref or self.goal_continuation is not None) and (self.goal_continuation is None or not self.goal_continuation.validate_recovery_authority(
                        agent_id=str(current.payload.get("child_session_id") or ""), reference=goal_ref)):
                    return {"ok": False, "reason": "goal_authority_changed"}
            confirmation = {}
            if first:
                if time.time() < max(current.available_at, float(recovery_checkpoint(current).get("retry_after_at") or 0)):
                    return {"ok": False, "reason": "retry_after_pending"}
                if self.recovery_route_resolver is None:
                    return {"ok": False, "reason": "route_identity_unverifiable"}
                try:
                    route = self.recovery_route_resolver(current)
                    captured = self._route_references.capture(route)
                    confirmation = {"route_ref": captured["route_ref"], "project_ref": self._capture_project(current)}
                except Exception:
                    return {"ok": False, "reason": "route_unavailable"}
            result = self.store.continue_agent_recovery(job_id, owner=owner,
                expected_attempts=expected_execution_epoch, expected_revision=expected_revision,
                request_id=request_id)
            if result.get("ok") and first:
                self._manual_confirmations[job_id] = confirmation
        if result.get("ok") and first and not self._schedule(job_id):
            return {**result, "ok": False, "reason": "subagent_scheduler_failed"}
        if result.get("ok") and first:
            self._emit_recovery_state(job_id, owner)
        return result

    def set_archived(self, agent_id: str, *, owner: HostJobOwner, character_pack_id: str = "",
                     channel: str = "", archived: bool, actor_id: str = "", operator: bool = False):
        """Reversible view preference, never a stop, report-consumption or deletion."""
        scope = dict(owner=owner, character_pack_id=character_pack_id, channel=channel)
        with self._lock:
            record = self.store.subagent_record(agent_id, **scope)
            if record is None or record["deleted"] or record["deleting"]:
                return {"ok": False, "reason": "subagent_not_found"}
            # Desktop edits the same collection as Workbench. A shared QQ group
            # still requires the real task actor or verified owner, not an ID/name.
            if channel == "qq_text":
                if not actor_id:
                    return {"ok": False, "reason": "subagent_control_not_authorized"}
                permitted = self.management_access(agent_id, **scope, actor_id=actor_id, operator=operator)
                if not permitted.get("ok"):
                    return permitted
            self.store.set_agent_view_preference(**scope, agent_id=agent_id, archived=archived)
        return {"ok": True, "status": "archived" if archived else "restored", "archived": archived}

    def delete(self, agent_id: str, *, owner: HostJobOwner, character_pack_id: str = "",
               channel: str = "", actor_id: str = "", operator: bool = False) -> dict[str, Any]:
        if self.memory_deleter is None:
            return {"ok": False, "reason": "subagent_memory_delete_unavailable"}
        permitted = self.management_access(agent_id, owner=owner, character_pack_id=character_pack_id,
            channel=channel, actor_id=actor_id, operator=operator)
        if not permitted.get("ok"):
            return permitted
        started = self.store.begin_subagent_deletion(agent_id, owner=owner, character_pack_id=character_pack_id,
                                                     channel=channel)
        if not started.get("ok") or started.get("status") == "deleted":
            return started
        ids = self.store.subagent_delete_ids(agent_id, owner=owner)
        try:
            deleted = self.memory_deleter(agent_id, retry_source_ids=ids)
        except Exception:
            return {"ok": False, "status": "partial", "reason": "subagent_memory_delete_failed"}
        if deleted.get("retry_source_ids"):
            self.store.subagent_delete_ids(agent_id, owner=owner, source_ids=deleted["retry_source_ids"])
        if deleted.get("ok"):
            self.store.finish_subagent_deletion(agent_id, owner=owner)
            self.store.subagent_delete_ids(agent_id, owner=owner, source_ids=[])
        return {key: value for key, value in deleted.items() if key != "retry_source_ids"}

    def management_access(self, agent_id: str, *, owner: HostJobOwner, character_pack_id: str,
                          channel: str, actor_id: str, operator: bool = False):
        record = self.store.subagent_record(agent_id, owner=owner, character_pack_id=character_pack_id, channel=channel)
        if record is None:
            return {"ok": False, "reason": "subagent_not_found"}
        job = self.store.subagent_run_head(record["job"].job_id) or record["job"]
        task_actor = str(job.payload.get("execution_context", {}).get("actor_stable_id") or "")
        if not may_control_actor_task(task_actor, actor_id, operator=operator):
            return {"ok": False, "reason": "subagent_control_not_authorized"}
        return {"ok": True}

    def control(self, job_id: str, *, owner: HostJobOwner, action: str,
                expected_execution_epoch: int | None = None,
                expected_revision: int | None = None) -> dict[str, Any]:
        notify_terminal = False
        with self._lock:
            before = self.store.get(job_id, owner=owner)
            result = self._control_locked(job_id, owner=owner, action=action,
                expected_execution_epoch=expected_execution_epoch, expected_revision=expected_revision)
            notify_terminal = bool(
                before is not None
                and before.status not in JOB_TERMINAL_STATUSES
                and result.get("ok")
                and result.get("status") == "cancelled"
            )
        if notify_terminal:
            self._notify_terminal_observers(self.store.get(job_id, owner=owner))
        return result

    def _control_locked(self, job_id: str, *, owner: HostJobOwner, action: str,
                        expected_execution_epoch: int | None, expected_revision: int | None) -> dict[str, Any]:
        """Control a child through its live TaskWork and durable job record."""

        job = self.store.get(job_id, owner=owner)
        if job is None or job.capability_source != HOST_SUBAGENT_JOB_SOURCE:
            return {"ok": False, "status": "unknown", "reason": "host_job_not_found"}
        if ((expected_execution_epoch is not None and job.attempts != expected_execution_epoch)
                or (expected_revision is not None and recovery_revision(job) != expected_revision)):
            return {"ok": False, "reason": "subagent_execution_stale"}
        normalized = str(action or "").strip().lower()
        if normalized not in {"pause", "resume", "stop"}:
            return {"ok": False, "status": "invalid", "reason": "host_job_control_action_invalid"}
        payload = job.payload if isinstance(job.payload, dict) else {}
        task_id = str(payload.get("child_session_id") or "")
        head = self.store.subagent_run_head(job.job_id)
        fence = {"expected_attempts": job.attempts,
                 "expected_recovery_revision": recovery_revision(job)}
        if job.status == "running" and self.task_controller is not None and task_id:
            if normalized == "stop":
                live = self.task_controller(task_id, "stop", run_id=job.job_id, execution_epoch=job.attempts)
                stored = self.store.request_cancel(job.job_id, owner=owner, **fence)
                if not live.get("ok") and live.get("reason") != "task_not_running":
                    return live
                return stored
            live = self.task_controller(task_id, normalized, run_id=job.job_id, execution_epoch=job.attempts)
            if not live.get("ok"):
                return live
            persisted = self.store.control(
                job.job_id, owner=owner, action=normalized, running_pause=True, **fence,
            )
            if persisted.get("ok"):
                return {**persisted, "task": live}
            return persisted
        persisted = self.store.control(job.job_id, owner=owner, action=normalized, **fence)
        if persisted.get("ok") and normalized in {"pause", "stop"}:
            handle = self._due_handles.pop(job_id, None)
            if handle is not None:
                self.due_port.cancel_due(handle)
        if (persisted.get("ok") and normalized in {"pause", "stop"} and task_id
                and self.goal_continuation is not None and head is not None and head.job_id == job.job_id):
            self.goal_continuation.disarm(profile_user_id=task_id, session_id=task_id,
                character_pack_id="", reason="user_" + normalized)
        if persisted.get("ok") and persisted.get("status") == "cancelled":
            self._schedule_next(job.job_id)
        if persisted.get("ok") and normalized == "resume" and persisted.get("status") == "queued":
            if not self._schedule(job.job_id):
                return {"ok": False, "status": "failed", "reason": "subagent_scheduler_failed"}
        return persisted

    def _schedule(self, job_id: str) -> bool:
        if self._shutdown.is_set():
            return False
        with self._lock:
            if job_id in self._scheduled:
                return True
            head = self.store.subagent_run_head(job_id)
            if head is None or head.job_id != job_id or head.status != "queued":
                return True
            job = head
            recovery = recovery_checkpoint(job)
            if recovery and recovery.get("stage") != "cleared":
                manual_reason = self._recovery_preflight(job)
                if manual_reason:
                    saved = self.store.mark_agent_recovery_manual(job_id, owner=job.owner,
                        expected_attempts=job.attempts, expected_revision=recovery_revision(job),
                        reason=manual_reason)
                    if saved.get("ok"):
                        self._emit_recovery_state(job_id, job.owner)
                    return bool(saved.get("ok"))
            if job.available_at > time.time():
                self._due_handles[job_id] = self.due_port.schedule_due(key="agent-job:" + job_id,
                    due_at=job.available_at, callback=lambda: self._wake_due(job_id))
                return True
            self._scheduled.add(job_id)
        try:
            self.background_tasks.submit(
                lane="subagents",
                name="one-shot-subagent",
                fn=self._run,
                args=(job_id,),
            )
            return True
        except Exception:
            with self._lock:
                self._scheduled.discard(job_id)
            return False

    def _wake_due(self, job_id: str) -> None:
        with self._lock:
            self._due_handles.pop(job_id, None)
        if not self._shutdown.is_set():
            self._schedule(job_id)

    def _recovery_preflight(self, job: HostJob) -> str:
        value = recovery_checkpoint(job)
        if value.get("kind") != "agent_model_recovery" or value.get("version") != 1:
            return "recovery_unsupported"
        if value.get("stage") != "waiting_service":
            return "recovery_unsupported"
        anchors = value.get("anchors") or {}
        if not anchors.get("input_source_id") or not anchors.get("turn_id"):
            return "anchors_unavailable"
        goal_ref = value.get("goal_ref") or {}
        if (goal_ref or self.goal_continuation is not None) and (self.goal_continuation is None or not self.goal_continuation.validate_recovery_authority(
                agent_id=str(job.payload.get("child_session_id") or ""), reference=goal_ref)):
            return "goal_authority_changed"
        if job.job_id in self._manual_confirmations:
            binding = self._project_binding(job)
            confirmation = self._manual_confirmations[job.job_id]
            if self._project_references.get(confirmation["project_ref"]) != binding:
                return "project_changed"
            return "project_unavailable" if binding[0] and not Path(binding[0]).is_dir() else ""
        episode = value.get("episode") or {}
        now, start = time.time(), float(episode.get("started_at", 0))
        if now < start:
            return "clock_discontinuity"
        if now - start >= EPISODE_SECONDS:
            return "episode_exhausted"
        if not self._route_references.known(str(value.get("route_ref") or "")):
            return "route_identity_unverifiable"
        binding = self._project_binding(job)
        if self._project_references.get(str(value.get("project_ref") or "")) != binding:
            return "project_changed"
        if binding[0] and not Path(binding[0]).is_dir():
            return "project_unavailable"
        return ""

    def _project_binding(self, job: HostJob) -> tuple[str, str]:
        return (self.bound_working_directory(job),
                str(((job.checkpoint or {}).get("project_binding") or {}).get("project_id") or ""))

    def _capture_project(self, job: HostJob) -> str:
        with self._lock:
            binding = self._project_binding(job)
            for reference, existing in self._project_references.items():
                if existing == binding:
                    return reference
            reference = "project_" + uuid.uuid4().hex
            self._project_references[reference] = binding
            return reference

    def _stage_recovery(self, job: HostJob, token: str, facts: dict[str, Any]) -> dict[str, Any]:
        if self._shutdown.is_set() or self._cancel_requested(job):
            return {"ok": False, "reason": "subagent_cancelled"}
        current = self.store.get(job.job_id, owner=job.owner)
        blocked = str(facts.get("blocked_reason") or "")
        if blocked:
            previous = recovery_checkpoint(current)
            saved = self.store.stage_agent_recovery(job.job_id, claim_token=token,
                expected_attempts=job.attempts,
                checkpoint={**{key: previous[key] for key in ("route_ref", "project_ref", "goal_ref", "episode",
                            "handoff", "retry_after_at", "next_attempt_at") if key in previous}, "anchors": facts["anchors"]})
            return {**saved, "stage_revision": saved.get("revision"), "manual_reason": blocked}
        goal_ref = (self.goal_continuation.capture_recovery_authority(
                    agent_id=str(job.payload.get("child_session_id") or "")) if self.goal_continuation is not None else {})
        checkpoint, manual = next_checkpoint(current, {**facts, "project_ref": self._capture_project(job),
                                                      "goal_ref": goal_ref}, now=time.time())
        if self.goal_continuation is not None and not self.goal_continuation.validate_recovery_authority(
                agent_id=str(job.payload.get("child_session_id") or ""), reference=checkpoint["goal_ref"]):
            manual = "goal_authority_changed"
        if not checkpoint["anchors"].get("input_source_id") or not checkpoint["route_ref"]:
            return {"ok": False, "reason": "subagent_recovery_anchors_unavailable"}
        saved = self.store.stage_agent_recovery(job.job_id, claim_token=token,
            expected_attempts=job.attempts, checkpoint=checkpoint)
        return {key: value for key, value in {**saved, "stage_revision": saved.get("revision"),
                "manual_reason": manual}.items() if key in {"ok", "status", "reason", "job_id", "revision",
                "stage_revision", "execution_epoch", "manual_reason"}}

    def _admit_recovery_probe(self, job: HostJob, token: str) -> str:
        """Re-read authority after lane/coordinator waits, before generation."""
        current = self.store.get(job.job_id, owner=job.owner)
        if (self._shutdown.is_set() or current is None or current.status != "running"
                or current.attempts != job.attempts or current.claim_token != token
                or current.cancel_requested or current.control_state != "running"):
            return "recovery_unsupported"
        reason = self._recovery_preflight(current)
        return reason

    def _schedule_next(self, job_id: str):
        while not self._shutdown.is_set():
            head = self.store.subagent_run_head(job_id)
            if head is None or head.job_id == job_id or head.status != "queued":
                return
            if self._schedule(head.job_id):
                return
            self._settle_scheduler_failure(head.job_id, owner=head.owner)
            job_id = head.job_id

    def _run(self, job_id: str) -> None:
        claim_token = ""
        job: HostJob | None = None
        lease = None
        try:
            if self._shutdown.is_set():
                return
            with self._lock:
                queued = self.store.subagent_run_head(job_id)
                if queued and queued.job_id == job_id and recovery_checkpoint(queued).get("stage") not in {None, "cleared"}:
                    reason = self._recovery_preflight(queued)
                    if reason:
                        saved = self.store.mark_agent_recovery_manual(job_id, owner=queued.owner,
                            expected_attempts=queued.attempts, expected_revision=recovery_revision(queued), reason=reason)
                        if saved.get("ok"):
                            self._emit_recovery_state(job_id, queued.owner)
                        return
                claim = self.store.claim(job_id, worker_id=f"subagent:{threading.get_ident()}", lease_seconds=300)
            if not claim.get("ok"):
                return
            claim_token = str(claim.get("claim_token") or "")
            job = claim.get("job") if isinstance(claim.get("job"), HostJob) else None
            if job is None or job.capability_source != HOST_SUBAGENT_JOB_SOURCE:
                raise RuntimeError("subagent_job_record_invalid")
            request = _request_from_job(job)
            recovery = recovery_checkpoint(job)
            recovering = bool(recovery and recovery.get("stage") != "cleared")
            confirmed = job_id in self._manual_confirmations
            confirmation = self._manual_confirmations.get(job_id, {})
            if recovering:
                # Preserve an explicitly confirmed route across subsequent
                # probes too. Restart loses the registry and requires confirmation.
                snapshot = self._route_references.request_snapshot(
                    str(confirmation.get("route_ref") or recovery.get("route_ref") or ""))
                if snapshot is not None:
                    request = replace(request, model=snapshot["model"], reasoning_effort=snapshot["reasoning_effort"],
                        execution_context={**request.execution_context, **snapshot["execution_context"]})
            request = replace(request, execution_epoch=job.attempts,
                recovery_context={**recovery, "confirm_current_route": confirmed} if recovering else {},
                recovery_stage=lambda facts: self._stage_recovery(job, claim_token, facts),
                recovery_route=lambda route: self._route_references.capture(route,
                    expected=str(confirmation.get("route_ref") or recovery.get("route_ref") or "") if recovering else ""),
                recovery_success=lambda: self._clear_recovery(job, claim_token),
                recovery_admit=lambda: self._admit_recovery_probe(job, claim_token))
            from companion_v01.jobs.leases import JobClaimLease
            lease = JobClaimLease(self.store, job, claim_token, lease_seconds=300).start()
            # Retire persisted activity Jobs at the storage boundary, before
            # they can reach an ordinary child provider or prepare its memory.
            metadata = request.execution_context
            if job.payload.get("origin") == "activity" or metadata.get("activity_id") or metadata.get("activity_kind"):
                result = SubagentRunResult("failed", request.child_session_id,
                    reason="activity_background_retired_use_conversation")
            else:
                result = self.providers.execute(
                    self.provider_name,
                    request,
                    # A fresh run can stage a manual wait for an unarmed old
                    # goal. Only an admitted recovery attempt borrows that
                    # goal's recovery authority as an execution fence.
                    cancelled=lambda: lease.lost or self._cancel_requested(job)
                        or (recovering and self._recovery_authority_revoked(job)),
                )
            lease.raise_if_lost()
            stage_receipt = dict(result.recovery_stage_receipt)
            if result.status == "recovery_blocked" and recovering and result.recovery_resources_released is True:
                saved = self.store.stage_agent_recovery(job_id, claim_token=claim_token,
                    expected_attempts=job.attempts,
                    checkpoint={key: recovery[key] for key in ("anchors", "route_ref", "project_ref", "goal_ref", "episode",
                                "handoff", "retry_after_at", "next_attempt_at") if key in recovery})
                blocked_reason = (result.reason if result.reason in {"anchors_unavailable", "model_route_changed",
                    "route_identity_unverifiable", "project_unavailable", "goal_authority_changed"}
                    else "recovery_unsupported")
                stage_receipt = {**saved, "stage_revision": saved.get("revision"), "manual_reason": blocked_reason}
            if stage_receipt.get("ok") is True and result.recovery_resources_released is True:
                # The provider returned after its coordinator, MemCore guard and
                # plugin scope released. Drain the last heartbeat before the
                # Store's final live lease/token/revision/head/control CAS.
                lease.close()
                lease.raise_if_lost()
                staged = self.store.get(job_id, owner=job.owner)
                staged_recovery = recovery_checkpoint(staged)
                with self._lock:
                    released = self.store.release_agent_recovery(job_id, claim_token=claim_token,
                        expected_attempts=job.attempts, expected_revision=int(stage_receipt["stage_revision"]),
                        available_at=float(staged_recovery.get("next_attempt_at") or time.time()),
                        manual_reason=str(stage_receipt.get("manual_reason") or ""), artifacts=result.artifacts)
                if not released.get("ok"):
                    # No waiting success is published. Cancellation/pause or an
                    # expired claim retain their real Store outcome.
                    current = self.store.get(job_id, owner=job.owner)
                    if current and current.cancel_requested:
                        self.store.confirm_cancelled(job_id, claim_token=claim_token)
                    elif current and current.control_state == "paused":
                        with self._lock:
                            self.store.release_agent_recovery(job_id, claim_token=claim_token,
                                expected_attempts=job.attempts,
                                expected_revision=int(recovery_checkpoint(current).get("revision", 0)),
                                available_at=float(staged_recovery.get("next_attempt_at") or time.time()),
                                manual_reason="user_paused", artifacts=result.artifacts)
                self._emit_recovery_state(job_id, job.owner)
                return
            settled = self._settle(job, claim_token=claim_token, result=result)
            if settled:
                self._emit_recovery_state(job_id, job.owner)
                terminal = self.store.get(job.job_id, owner=job.owner)
                if terminal is not None and terminal.completion_status == "pending":
                    self._publish(terminal)
        except Exception as exc:
            if job is not None and claim_token and (lease is None or not lease.lost):
                settled = self.store.fail(
                    job.job_id,
                    claim_token=claim_token,
                    error=(str(exc) if str(exc).startswith("subagent_") else f"subagent_{type(exc).__name__}"),
                    retryable=False,
                )
                if settled.get("ok"):
                    terminal = self.store.get(job.job_id, owner=job.owner)
                    if terminal is not None and terminal.completion_status == "pending":
                        self._publish(terminal)
            logger.exception("host subagent job failed: %s", job_id)
        finally:
            if lease is not None:
                lease.close()
            with self._lock:
                self._scheduled.discard(job_id)
                self._manual_confirmations.pop(job_id, None)
            current = self.store.get(job_id, owner=job.owner) if job is not None else None
            if current is not None and current.status == "queued":
                self._schedule(job_id)
            self._schedule_next(job_id)

            if job is not None and current is not None and current.status in JOB_TERMINAL_STATUSES:
                terminal = self.store.get(job.job_id, owner=job.owner)
                try:
                    if self.goal_continuation is not None:
                        self.goal_continuation.after_agent_job(
                            agent_id=str(job.payload.get("child_session_id") or ""),
                            succeeded=bool(terminal and terminal.status == "succeeded"), run_id=job.job_id)
                finally:
                    self._notify_terminal_observers(terminal)

    def _clear_recovery(self, job: HostJob, token: str) -> None:
        from companion_v01.model_runtime.retry import current_request_budget
        current = self.store.get(job.job_id, owner=job.owner)
        recovery = recovery_checkpoint(current)
        if recovery and recovery.get("stage") != "cleared":
            saved = self.store.clear_agent_recovery(job.job_id, claim_token=token,
                expected_attempts=job.attempts, expected_revision=int(recovery["revision"]),
                budget_snapshot=current_request_budget().snapshot() if current_request_budget() is not None else None)
            if not saved.get("ok"):
                raise RuntimeError("subagent_recovery_clear_rejected")
            self._emit_recovery_state(job.job_id, job.owner)

    def _recovery_authority_revoked(self, job: HostJob) -> bool:
        current = self.store.get(job.job_id, owner=job.owner)
        if current is None:
            return True
        recovery = recovery_checkpoint(current)
        if not recovery or recovery.get("stage") == "cleared":
            # A successful probe returned this run to the ordinary Agent loop.
            # Its own goal updates must not be compared with the old episode's
            # captured revision; live stop/revoke checks remain with the caller.
            return False
        reference = recovery.get("goal_ref") or {}
        if recovery and (reference or self.goal_continuation is not None) and (self.goal_continuation is None or not self.goal_continuation.validate_recovery_authority(
                agent_id=str(job.payload.get("child_session_id") or ""), reference=reference)):
            return True
        binding = self._project_binding(current)
        return bool(recovery and binding[0] and not Path(binding[0]).is_dir())

    def _settle(self, job: HostJob, *, claim_token: str, result: SubagentRunResult) -> bool:
        artifacts = {str(item.get("handle") or ""): dict(item) for item in (*job.artifacts, *result.artifacts)}
        facts = {"agent_id": result.child_session_id, "model": result.model, "usage": dict(result.usage),
                 "reply_text": result.reply_text}
        if result.deliveries:
            facts["deliveries"] = [dict(item) for item in result.deliveries]
        if result.status == "succeeded":
            settled = self.store.succeed(
                job.job_id,
                claim_token=claim_token,
                result_summary=result.summary,
                artifacts=tuple(artifacts.values()),
                result=facts,
            )
        elif result.status == "cancelled":
            settled = self.store.confirm_cancelled(job.job_id, claim_token=claim_token,
                                                   result_summary=result.summary, artifacts=tuple(artifacts.values()), result=facts)
        else:
            settled = self.store.fail(
                job.job_id,
                claim_token=claim_token,
                error=result.reason or "subagent_failed",
                retryable=False,
                result_summary=result.summary,
                artifacts=tuple(artifacts.values()),
                result=facts,
            )
        return bool(settled.get("ok"))

    def _cancel_requested(self, job: HostJob) -> bool:
        current = self.store.get(job.job_id, owner=job.owner)
        return (self._shutdown.is_set() or current is None or current.status != "running"
                or current.claim_token != job.claim_token or bool(current.cancel_requested))

    def _settle_scheduler_failure(self, job_id: str, *, owner: HostJobOwner) -> None:
        claim = self.store.claim(job_id, worker_id="subagent-admission", lease_seconds=30)
        if not claim.get("ok"):
            return
        settled = self.store.fail(
            job_id,
            claim_token=claim.get("claim_token"),
            error="subagent_scheduler_failed",
            retryable=False,
        )
        if not settled.get("ok"):
            return
        terminal = self.store.get(job_id, owner=owner)
        if terminal is not None:
            self.store.mark_completion_delivered(
                terminal.job_id,
                completion_event_id=terminal.completion_event_id,
            )
            self._notify_terminal_observers(terminal)

    def _publish(self, job: HostJob) -> None:
        if self.completion_publisher is None:
            return
        try:
            self.completion_publisher(job)
        except Exception:
            logger.exception("subagent completion publish failed: %s", job.job_id)


def _request_payload(request: SubagentStartRequest) -> dict[str, Any]:
    return {
        "task": request.task,
        "child_session_id": request.child_session_id,
        "parent_profile_user_id": request.parent_profile_user_id,
        "parent_session_id": request.parent_session_id,
        "label": request.label,
        "working_directory": request.working_directory,
        "allowed_tools": list(request.allowed_tools),
        "model": request.model,
        "reasoning_effort": request.reasoning_effort,
        "execution_context": dict(request.execution_context),
        "message_id": request.message_id,
        "sender_kind": request.sender_kind,
        "sender_id": request.sender_id,
        "reply_to": request.reply_to,
        "artifacts": [dict(item) for item in request.artifacts],
        "input_record": dict(request.input_record),
    }


def _request_from_job(job: HostJob) -> SubagentStartRequest:
    payload = job.payload if isinstance(job.payload, dict) else {}
    checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
    binding = checkpoint.get("project_binding") if isinstance(checkpoint.get("project_binding"), dict) else {}
    return SubagentStartRequest(
        task=str(payload.get("task") or ""),
        child_session_id=str(payload.get("child_session_id") or ""),
        parent_profile_user_id=job.owner.profile_user_id,
        parent_session_id=job.owner.session_id,
        label=str(payload.get("label") or ""),
        working_directory=str(binding.get("working_directory", payload.get("working_directory", ""))),
        allowed_tools=tuple(str(item or "") for item in list(payload.get("allowed_tools") or [])),
        model=str(payload.get("model") or ""),
        reasoning_effort=str(payload.get("reasoning_effort") or ""),
        execution_context=dict(payload.get("execution_context") or {}),
        run_id=job.job_id,
        message_id=str(payload.get("message_id") or ""),
        sender_kind=str(payload.get("sender_kind") or ""),
        sender_id=str(payload.get("sender_id") or ""),
        reply_to=str(payload.get("reply_to") or ""),
        artifacts=tuple(payload.get("artifacts") or ()),
        input_record=dict(payload.get("input_record") or {}),
        conversation_ref=job.delivery_target,
        reply_delivery=dict(payload.get("reply_delivery") or {}),
    )


def _fingerprint(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _snapshot_session_id(owner: HostJobOwner, idempotency_key: str) -> str:
    material = json.dumps(["snapshot-v1", owner.profile_user_id, owner.session_id, idempotency_key]).encode()
    return "subagent_" + hashlib.sha256(material).hexdigest()[:32]


def _child_session_id(owner: HostJobOwner, idempotency_key: str) -> str:
    material = "\x00".join((owner.profile_user_id, owner.session_id, idempotency_key))
    return "subagent_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


__all__ = ["HOST_SUBAGENT_JOB_SOURCE", "HostSubagentJobRuntime"]
