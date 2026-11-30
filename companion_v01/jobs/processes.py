"""Join original process runs to durable tasks and Agent completion."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from companion_v01.channels.protocol import ClientMode
from companion_v01.execution.contracts import (
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_RUNNING,
)
from companion_v01.execution.runs.models import ExecutionRunOwner, ExecutionRunTerminalEvent
from companion_v01.jobs.contracts import HostJob, HostJobOwner
from companion_v01.jobs.leases import JobClaimLease
from companion_v01.jobs.agent_sessions import session_payload, control_coordinates
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext


HOST_EXECUTION_JOB_SOURCE = "execution"


logger = logging.getLogger("akane.host_execution_jobs")


@dataclass(slots=True)
class _TrackedRun:
    job_id: str
    job_owner: HostJobOwner
    run_owner: ExecutionRunOwner
    claim_token: str
    lease: JobClaimLease
    armed: bool = False
    start_observed: bool = False
    settlement: dict[str, Any] | None = None
    terminal: ExecutionRunTerminalEvent | None = None


class HostExecutionJobRuntime:
    """Persist process identity before spawn and wake the Agent after long runs.

    ``ExecutionRunStore`` remains the live process/output authority. ``HostJob``
    adds restart-safe ownership, completion identity, and delivery. A Job starts
    provisionally silent so a command that finishes inside ``run_command`` does not
    create a redundant second reply; observing ``running`` arms its completion.
    """

    def __init__(
        self,
        *,
        store: HostJobStore,
        conversation_ref_issuer: Callable[[ToolExecutionContext], str] | None,
        completion_publisher: Callable[[HostJob], Any] | None = None,
        completion_work: Any = None,
        turn_coordinator: Any = None,
        goal_service: Any = None,
    ) -> None:
        self.store = store
        self.conversation_ref_issuer = conversation_ref_issuer
        self.completion_publisher = completion_publisher
        self.completion_work = completion_work
        self.turn_coordinator = turn_coordinator
        self.goal_service = goal_service
        self._runs: dict[str, _TrackedRun] = {}
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._closed = False

    def close(self, *, timeout: float = 0.0) -> bool:
        """Close admission; retain live claims until actual terminal observation.

        Engine shutdown only signals the provider. It does not prove that its
        watcher/process has drained, so an incomplete close remains retryable.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            self._closed = True
            while any(run.settlement is None for run in self._runs.values()):
                for run in tuple(self._runs.values()):
                    if run.settlement is None and run.terminal is not None:
                        try:
                            # Retry only persistence of an already observed
                            # terminal. Never relaunch or re-cancel the command.
                            self._settle(run, run.terminal)
                        except Exception as exc:
                            logger.warning("execution job terminal persistence pending: %s (%s)",
                                           run.job_id, type(exc).__name__)
                            return False
                if all(run.settlement is not None for run in self._runs.values()):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            tracked = tuple(self._runs.values())
            self._runs.clear()
        for run in tracked:
            run.lease.close()
        return True

    @staticmethod
    def accepts(context: ToolExecutionContext) -> bool:
        return context.execution_scope is None and str(context.client_mode or "").strip().lower() in {
            ClientMode.QQ_TEXT.value,
            ClientMode.DESKTOP_PET.value,
        }

    def bind_provider(self, provider: Any) -> None:
        store = getattr(provider, "store", None)
        binder = getattr(store, "bind_terminal_observer", None)
        if not callable(binder):
            raise TypeError("execution_terminal_observer_unavailable")
        binder(self.observe_terminal)

    def begin(
        self,
        *,
        run_id: str,
        run_owner: ExecutionRunOwner,
        context: ToolExecutionContext,
        argument_fingerprint: str,
    ) -> dict[str, Any]:
        if not self.accepts(context):
            return {"ok": True, "status": "skipped", "tracked": False}
        if self._closed:
            return {"ok": False, "status": "unavailable", "reason": "execution_job_runtime_closed"}
        conversation_ref = ""
        if context.agent_session is not None:
            conversation_ref = context.agent_session.conversation_ref
        elif self.conversation_ref_issuer is not None:
            try:
                conversation_ref = str(self.conversation_ref_issuer(context) or "").strip()
            except Exception:
                conversation_ref = ""
        if not conversation_ref:
            return {
                "ok": False,
                "status": "unavailable",
                "reason": "job_conversation_context_unavailable",
            }
        job_owner = HostJobOwner(context.profile_user_id, context.session_id)
        parent_token = self.turn_coordinator.active_token(*control_coordinates(context)) if self.turn_coordinator is not None else ""
        created = self.store.create(
            owner=job_owner,
            capability_source=HOST_EXECUTION_JOB_SOURCE,
            capability_id="run_command",
            payload={"run_id": run_id, **session_payload(context, goal_service=self.goal_service),
                     "request_context": {key: context.request_context[key] for key in (
                         "actor_stable_id", "actor_profile_user_id", "authorization_profile_user_id")
                         if key in context.request_context},
                     **({"parent_turn_token": parent_token} if parent_token else {})},
            idempotency_key=run_id,
            argument_fingerprint=str(argument_fingerprint or ""),
            character_pack_id=context.character_pack_id,
            channel=context.client_mode,
            delivery_target=conversation_ref,
            turn_id=str(context.request_context.get("_host_origin_turn_id") or ""),
            tool_call_id=str(context.invocation_id or run_id),
            completion_mode="silent",
            # Synchronous completion is already paired in the calling turn.
            # arm_agent_completion promotes this only after run_command yields.
            memory_mode="current_turn",
        )
        if not created.get("ok") or created.get("status") == "duplicate":
            return {
                "ok": False,
                "status": str(created.get("status") or "failed"),
                "reason": str(created.get("reason") or "host_job_create_failed"),
            }
        job_id = str(created.get("job_id") or "")
        claimed = self.store.claim(
            job_id,
            worker_id=f"execution:{run_owner.provider_id}",
            lease_seconds=900.0,
        )
        if not claimed.get("ok"):
            return {
                "ok": False,
                "status": str(claimed.get("status") or "failed"),
                "reason": str(claimed.get("reason") or "host_job_claim_failed"),
            }
        lease = JobClaimLease(self.store, claimed["job"], str(claimed["claim_token"]), lease_seconds=900)
        with self._lock:
            # close() may race with the Store admission above. Its lock is the
            # final authority before publishing another live execution owner.
            if self._closed:
                lease.close()
                self.store.fail(job_id, claim_token=claimed["claim_token"],
                                error="execution_job_runtime_closed", retryable=False)
                return {"ok": False, "status": "unavailable", "reason": "execution_job_runtime_closed"}
            try:
                lease.start()
            except Exception:
                lease.close()
                self.store.fail(job_id, claim_token=claimed["claim_token"],
                                error="host_job_lease_start_failed", retryable=False)
                return {"ok": False, "status": "failed", "reason": "host_job_lease_start_failed"}
            self._runs[run_id] = _TrackedRun(
                job_id=job_id,
                job_owner=job_owner,
                run_owner=run_owner,
                claim_token=str(claimed.get("claim_token") or ""),
                lease=lease,
            )
        return {"ok": True, "status": "running", "tracked": True, "job_id": job_id}

    def track_result(self, *, context, run_id, reader, wait=True):
        if self.completion_work is None:
            return
        job = self.store.get_by_key(owner=HostJobOwner(context.profile_user_id, context.session_id),
            capability_source=HOST_EXECUTION_JOB_SOURCE, capability_id="run_command", idempotency_key=run_id)
        if job is not None:
            self.completion_work.track(job, read=reader, wait=wait)

    def request_cancel(self, *, context, run_id):
        """Withdraw automatic completion before the provider can stop the run."""
        if not self.accepts(context):
            return
        job = self.store.execution_job(owner=HostJobOwner(context.profile_user_id, context.session_id), run_id=run_id)
        if job is None or (job.character_pack_id, job.channel) != (context.character_pack_id, context.client_mode):
            return
        from companion_v01.jobs.agent_sessions import restore_session
        session = restore_session(job)
        if (session.agent_id if session else "") != (context.agent_session.agent_id if context.agent_session else ""):
            return
        actor = str((job.payload.get("request_context") or {}).get("actor_stable_id") or "")
        if actor and actor != str(context.request_context.get("actor_stable_id") or ""):
            return
        self.store.request_cancel(job.job_id, owner=job.owner)
        if self.completion_work is not None:
            self.completion_work.hold(self.store.get(job.job_id, owner=job.owner))

    def observe_query(self, *, context, mapped):
        """Terminal observation suppresses a notice, never a later output page."""
        if not self.accepts(context) or context.result_consumer != "model":
            return
        job = self.store.get_by_key(owner=HostJobOwner(context.profile_user_id, context.session_id),
            capability_source=HOST_EXECUTION_JOB_SOURCE, capability_id="run_command",
            idempotency_key=str(mapped.data.get("run_id") or ""))
        if job is None or (job.character_pack_id, job.channel) != (context.character_pack_id, context.client_mode):
            return
        if self.completion_work is not None:
            self.completion_work.observe(job, mapped)
        from companion_v01.execution.contracts import EXEC_TERMINAL_STATUSES
        ended = mapped.event_status in EXEC_TERMINAL_STATUSES or (
            mapped.event_status == "already_ended" and mapped.reason in EXEC_TERMINAL_STATUSES)
        consumed_by = str(context.request_context.get("_host_origin_turn_id") or context.invocation_id or "")
        if ended and job.status in {"running", "succeeded", "failed", "cancelled"} and consumed_by:
            if self.completion_work is not None:
                self.completion_work.query(job, consumed_by=consumed_by, terminal_observed=True)
            else:
                self.store.consume_model_completion(job, consumed_by=consumed_by, terminal_observed=True)

    def observe_start(
        self,
        run_id: str,
        *,
        status: str,
        exit_code: int | None,
        reason: str,
    ) -> dict[str, Any]:
        """Commit whether the initiating tool call returned sync or async."""

        with self._lock:
            tracked = self._runs.get(str(run_id or ""))
        if tracked is None:
            return {"ok": False, "reason": "execution_job_tracking_missing"}
        tracked.start_observed = True
        normalized_status = str(status or "").strip().lower()
        if normalized_status == EXEC_STATUS_RUNNING:
            armed = self.store.arm_agent_completion(tracked.job_id, owner=tracked.job_owner)
            if not armed.get("ok"):
                return {"ok": False, "reason": "host_job_completion_arm_failed"}
            tracked.armed = True
            completed = self.store.get(tracked.job_id, owner=tracked.job_owner)
            if completed is not None and completed.completion_status == "pending":
                self._publish(completed)
                with self._lock:
                    self._runs.pop(run_id, None)
            return {"ok": True, "status": "armed"}

        # Invalid cwd, spawn failure, and providers without a terminal observer
        # still settle the provisional Job honestly, but remain silent because
        # the initiating run_command result already contains the failure.
        terminal = ExecutionRunTerminalEvent(
            run_id=run_id,
            owner=tracked.run_owner,
            status=normalized_status,
            exit_code=exit_code,
            reason=str(reason or ""),
            finished_at=0.0,
        )
        settled = self._settle(tracked, terminal)
        with self._lock:
            self._runs.pop(run_id, None)
        if not settled.get("ok"):
            return settled
        return {"ok": True, "status": "silent"}

    def observe_terminal(self, event: ExecutionRunTerminalEvent) -> None:
        with self._lock:
            tracked = self._runs.get(event.run_id)
        if tracked is None or tracked.run_owner != event.owner:
            return
        settled = self._settle(tracked, event)
        if tracked.armed and settled.get("ok"):
            completed = self.store.get(tracked.job_id, owner=tracked.job_owner)
            if completed is not None and completed.completion_status == "pending":
                self._publish(completed)
        if tracked.armed or tracked.start_observed:
            with self._lock:
                self._runs.pop(event.run_id, None)

    def recover(self) -> int:
        """Fail orphaned processes honestly; their in-memory handles are gone."""

        recovered = 0
        for job_id in self.store.pending_job_ids(capability_source=HOST_EXECUTION_JOB_SOURCE):
            claimed = self.store.claim(
                job_id,
                worker_id="execution-recovery",
                lease_seconds=30.0,
            )
            if not claimed.get("ok"):
                continue
            settled = self.store.fail(
                job_id,
                claim_token=claimed.get("claim_token"),
                error="host_restart_process_unavailable",
                retryable=False,
            )
            if settled.get("ok"):
                recovered += 1
        return recovered

    def _settle(self, tracked: _TrackedRun, event: ExecutionRunTerminalEvent) -> dict[str, Any]:
        # A fast command may be observed both by the provider callback and the
        # initiating tool. Persist once; do not turn a stale write into success.
        with self._lock:
            if tracked.settlement is not None:
                return tracked.settlement
            if tracked.terminal is None:
                tracked.terminal = event
            event = tracked.terminal
            try:
                if tracked.lease.lost:
                    settled = {"ok": False, "status": "stale", "reason": tracked.lease.reason}
                elif event.status == EXEC_STATUS_COMPLETED:
                    settled = self.store.succeed(tracked.job_id, claim_token=tracked.claim_token,
                                                 result_summary=_completion_summary(event))
                elif event.status == EXEC_STATUS_CANCELLED:
                    settled = self.store.confirm_cancelled(tracked.job_id, claim_token=tracked.claim_token)
                else:
                    settled = self.store.fail(tracked.job_id, claim_token=tracked.claim_token,
                        error=_completion_summary(event), retryable=False)
                tracked.settlement = settled
            finally:
                # A Store exception is not a settled task. Keep the observed
                # terminal and its guard for close() to retry the ledger write;
                # RunStore emits a terminal event once, not until DB recovery.
                if tracked.settlement is not None:
                    tracked.lease.close()
                self._condition.notify_all()
        if not settled.get("ok"):
            logger.warning("execution job settlement rejected: %s (%s)", tracked.job_id, settled.get("reason"))
        return settled

    def _publish(self, job: HostJob) -> None:
        if self.completion_publisher is None:
            return
        try:
            self.completion_publisher(job)
        except Exception:
            # The Job stays pending and the shared completion dispatcher will
            # retry it during recovery; process settlement must not be undone.
            logger.exception("execution job completion scheduling failed: %s", job.job_id)


def _completion_summary(event: ExecutionRunTerminalEvent) -> str:
    parts = [
        "命令已结束",
        f"run_id={event.run_id}",
        f"status={event.status}",
    ]
    if event.exit_code is not None:
        parts.append(f"exit_code={event.exit_code}")
    if event.reason:
        parts.append(f"reason={event.reason}")
    return "；".join(parts) + "。需要查看最终输出时调用 read_task_output。"
