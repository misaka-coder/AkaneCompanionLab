"""Read/control the original Jobs and inbox owners, never a display-side scheduler."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3

from .sessions import WorkbenchScope
from companion_v01.agent.generation.retry import RETRY_WAIT_SOURCE_ID


_DESKTOP_SOURCES = ("desktop_workbench", "desktop_pet")


class WorkbenchRecovery:
    def __init__(self, workbench):
        self.workbench = workbench
        self.engine = workbench.engine
        self.engine.host_subagent_jobs.bind_recovery_observer(self.observe_agent)

    @staticmethod
    def coordinates(scope):
        return dict(profile_user_id=scope.profile, session_id=scope.session,
                    character_pack_id=scope.character, sources=_DESKTOP_SOURCES)

    def observe_agent(self, job, snapshot):
        """Persist only a real owner transition; late claims remain historical."""
        if job.channel != "desktop_pet":
            return
        agent_id = str(job.payload.get("child_session_id") or "")
        if not agent_id:
            return
        scope = WorkbenchScope(job.owner.profile_user_id, job.owner.session_id,
                               job.character_pack_id, "")
        current = self.engine.host_subagent_jobs.session(agent_id, owner=scope.owner,
            character_pack_id=scope.character, channel="desktop_pet")
        if (not current.get("ok") or current.get("job_id") != snapshot["run_id"]
                or current.get("execution_epoch") != snapshot["execution_epoch"]
                or current.get("state_revision") != snapshot["state_revision"]):
            return
        key = f"recovery:v1:{snapshot['execution_epoch']}:{snapshot['state_revision']}"
        self.workbench.record(scope, agent_id, snapshot["run_id"], key, "model_recovery", snapshot)

    def role_state(self, scope):
        inbox = self.engine.session_inbox_store
        items = inbox.list_desktop_inputs(**self.coordinates(scope))
        # An exact live claim wins over queued successors. A claimed preflight
        # without a token is still work, but cannot be stopped as another turn.
        active = next((item for item in items if self.workbench.queue.active_turn_token(item)), None)
        item = active or (items[0] if items else None)
        if item is None:
            return {"ok": True, "agent_id": "", "status": "idle", "job_id": "", "run_id": "",
                    "execution_epoch": 0, "state_revision": "", "recovery": {}, "stoppable": False,
                    "origin": "", "pending_inputs": []}
        token = self.workbench.queue.active_turn_token(item)
        cooldown = item.status == "queued" and item.last_error == "service_cooldown" and not item.processing_started_at
        stoppable = bool(token) or (item.status == "queued" and not item.processing_started_at and not item.batch_id)
        return {"ok": True, "agent_id": "", "status": "running" if token else item.status,
                "job_id": item.item_id, "run_id": item.item_id, "execution_epoch": item.attempts,
                # Original inbox state fingerprint, not an Agent recovery counter.
                "state_revision": item.revision, "origin": "workbench" if item.source == "desktop_workbench" else "desktop_pet",
                "stoppable": stoppable,
                "recovery": {"stage": "queued" if item.status == "queued" else "running" if token else "claimed",
                    "reason": "service_cooldown" if cooldown else "",
                    "last_failure": {"kind": "service_cooldown"} if cooldown else {},
                    "actual_attempts": None, "next_retry_at": item.available_at if cooldown else None,
                    "stoppable": stoppable, "continuable": False,
                    "continue_block_reason": "original_queue_owned"},
                "pending_inputs": [{"run_id": pending.item_id, "status": pending.status,
                    "execution_epoch": pending.attempts, "state_revision": pending.revision}
                    for pending in items if pending.item_id != item.item_id]}

    def maintenance(self, scope, agent_id):
        manager = getattr(self.engine, "memcore_manager", None)
        if manager is None:
            return {"available": False, "state": "unavailable", "reason": "memory_unavailable"}
        profile, session = (agent_id, agent_id) if agent_id else self.workbench.material_identity(scope)
        return manager.compaction_recovery_snapshot(profile_user_id=profile, session_id=session,
            character_pack_id="" if agent_id else scope.character)

    def short_retry(self, scope, agent_id, state):
        """Read a current run's original observation, never infer retry from elapsed time."""
        if state.get("status") != "running" or not state.get("run_id"):
            return
        # Arrival sequence is not wait identity. Fold original durable evidence
        # so delayed closes/starts cannot clear/reopen another wait. No new
        # lifecycle ledger; reopening a view performs the same reduction.
        latest_order, identities, started, ended = -1, set(), None, False
        before = None
        # Original port caps each page at 200. Bound snapshot work at 20 pages
        # (4000 rows/20 queries); incomplete evidence must never prove a wait.
        for _ in range(20):
            try:
                page = self.workbench.store.agent_view_events(**scope.view_coordinates(agent_id),
                    before=before, latest=True, limit=200)
            except (sqlite3.Error, json.JSONDecodeError):
                # Only this optional observation read degrades. Owner reads and
                # control errors remain visible; no synthetic wait end is stored.
                logging.getLogger(__name__).warning("short retry observation read unavailable")
                return
            if not page.get("ok"):
                return
            for row in page["events"]:
                event = row["data"]
                if (row["run_id"] != state["run_id"] or row["type"] != "model_retry"
                        or event.get("execution_epoch") != state.get("execution_epoch")):
                    continue
                if event.get("wait_source_id") != RETRY_WAIT_SOURCE_ID:
                    return  # Restart/legacy evidence cannot prove a live wait.
                order = event.get("wait_order")
                identity = (event.get("logical_request_id"), event.get("wait_id"))
                if (type(order) is not int or order < 0 or not all(isinstance(v, str) and v for v in identity)
                        or event.get("stage") not in {"retrying", "retry_wait_ended"}):
                    return  # Unorderable legacy evidence cannot prove a current wait.
                if order < latest_order:
                    continue
                if order > latest_order:
                    latest_order, identities, started, ended = order, set(), None, False
                identities.add(identity)
                if event["stage"] == "retry_wait_ended":
                    ended = True
                else:
                    started = event
            if not page["has_more"]:
                break
            before = page["events"][0]["sequence"]
        else:
            return
        if len(identities) != 1 or ended or started is None:
            return
        state["recovery"] = {key: started[key] for key in (
            "stage", "reason", "last_failure", "actual_attempts", "attempts_basis", "next_retry_at")}
        state["recovery"].update(stoppable=True, continuable=False, continue_block_reason="short_retry_owned")

    def require_job(self, scope, agent_id, run_id):
        self.workbench.sessions.require(scope, agent_id)
        job = self.workbench.store.get(run_id, owner=scope.owner)
        if (job is None or job.channel != "desktop_pet" or job.character_pack_id != scope.character
                or job.payload.get("child_session_id") != agent_id):
            raise ValueError("host_job_not_found")
        return job

    @staticmethod
    def require_ticket(epoch, revision, *, agent):
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise ValueError("workbench_execution_epoch_required")
        if agent:
            if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
                raise ValueError("workbench_state_revision_required")
        elif not isinstance(revision, str) or not revision or len(revision) > 128:
            raise ValueError("workbench_state_revision_required")

    async def stop(self, scope, *, agent_id, run_id, expected_execution_epoch=None, expected_revision=None):
        await asyncio.to_thread(self.workbench.sessions.require, scope, agent_id)
        if not run_id:
            await asyncio.to_thread(self.workbench.goals.disarm, scope, agent_id, reason="user_stop")
            return {"ok": True, "status": "disarmed"}
        self.require_ticket(expected_execution_epoch, expected_revision, agent=bool(agent_id))
        if agent_id:
            await asyncio.to_thread(self.require_job, scope, agent_id, run_id)
            result = await asyncio.to_thread(self.engine.host_subagent_jobs.control, run_id, owner=scope.owner, action="stop",
                expected_execution_epoch=expected_execution_epoch, expected_revision=expected_revision)
        else:
            inbox = self.engine.session_inbox_store
            item = await asyncio.to_thread(inbox.get_desktop_input, run_id, **self.coordinates(scope))
            if item is None:
                return {"ok": False, "status": "stale", "reason": "task_not_running"}
            if item.attempts != expected_execution_epoch or item.revision != expected_revision:
                return {"ok": False, "status": "stale", "reason": "session_inbox_state_conflict"}
            if item.status == "queued":
                result = await self.workbench.queue.cancel_queued_desktop_input(run_id, **self.coordinates(scope), expected_status="queued",
                    expected_attempts=expected_execution_epoch, expected_revision=expected_revision)
                result = {key: value for key, value in result.items() if key != "item"}
            else:
                token = self.workbench.queue.active_turn_token(item)
                stopped = bool(token) and self.engine.turn_coordinator.request_stop_token(token)
                result = {"ok": stopped, "status": "stopping" if stopped else "stale",
                          "reason": "" if stopped else "task_not_running"}
        if result.get("ok"):
            await asyncio.to_thread(self.workbench.goals.disarm, scope, agent_id, reason="user_stop")
        return result

    def continue_run(self, scope, *, agent_id, run_id, expected_execution_epoch, expected_revision, request_id):
        if not agent_id:
            return {"ok": False, "reason": "original_queue_owned"}
        self.require_ticket(expected_execution_epoch, expected_revision, agent=True)
        if not isinstance(request_id, str) or not request_id or len(request_id) > 160 or "\0" in request_id:
            raise ValueError("workbench_request_id_required")
        self.require_job(scope, agent_id, run_id)
        return self.engine.host_subagent_jobs.continue_recovery(run_id, owner=scope.owner,
            expected_execution_epoch=expected_execution_epoch, expected_revision=expected_revision, request_id=request_id)
