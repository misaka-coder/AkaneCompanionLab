"""Namespace-owned, reopenable maintenance facts; not another task/cost ledger."""
from __future__ import annotations

from copy import deepcopy
import time
import uuid

from ...conversation.private.scope import memory_scope


class MemcoreCompactionObservationMixin:
    def _observation_update_locked(self, row, **changes):
        if any(row.get(key) != value for key, value in changes.items()):
            self._compaction_observation_revision += 1
            row.update(changes, revision=self._compaction_observation_revision)

    def _begin_compaction_observation_locked(self, system):
        ns = system.namespace
        key = (ns.user_id, ns.conversation_id, ns.domain_id or "")
        row = self._compaction_observations.get(key)
        if (row is not None and self._compaction_namespace_key(system) in self._compaction_maintenance
                and self._observation_current_locked(key, row)):
            # The due executor is another run of the SAME maintenance episode,
            # not a new operation. Retain its actual admission total/reason.
            self._refresh_observation_attempts_locked(row)
            row["_prior_attempts"], row["_budget"], row["_finished"] = row["actual_attempts"], None, False
            self._observation_update_locked(row, state="queued", next_attempt_at=None)
            return row["operation_id"]
        # Retain only current facts for the original namespace. No request body,
        # credential, endpoint, copied global metrics, or persisted queue.
        row = {"available": True, "state": "requesting_summary", "revision": 0,
               "operation_id": uuid.uuid4().hex, "last_reason": "",
               "actual_attempts": 0, "attempts_basis": "sdk_admissions",
               "next_attempt_at": None, "history_preserved": True, "committed": False,
               "_epoch": self._namespace_epochs.get(key),
               "_route": self._maintenance_route_stamp(system), "_budget": None, "_prior_attempts": 0,
               "_finished": False}
        self._compaction_observations[key] = row
        self._observation_update_locked(row, state="queued")
        return row["operation_id"]

    def _observation_current_locked(self, key, row):
        system = self._systems.get(key)
        return (not self._closing and not self._closed and not self._shutdown_event.is_set()
                and key not in self._deleting_namespaces and system is not None
                and self._compaction_observations.get(key) is row
                and self._namespace_epochs.get(key) is row["_epoch"]
                and self._maintenance_route_stamp(system) == row["_route"])

    def _refresh_observation_attempts_locked(self, row):
        budget = row["_budget"]
        attempts = row["_prior_attempts"] + (budget.snapshot()["actual_requests"] if budget is not None else 0)
        self._observation_update_locked(row, actual_attempts=attempts)

    def _compaction_phase_observer(self, key, epoch, budget):
        """Bind one adapter request to its original operation, epoch and route."""
        with self._lock:
            row = self._compaction_observations.get(key)
            if self._namespace_epochs.get(key) is not epoch or key in self._deleting_namespaces:
                return None
            system = self._systems.get(key)
            if system is None:
                return None
            if row is None or row["_finished"]:
                self._begin_compaction_observation_locked(system)
                row = self._compaction_observations[key]
            if not self._observation_current_locked(key, row):
                return None
            self._refresh_observation_attempts_locked(row)
            row["_prior_attempts"] = row["actual_attempts"]
            row["_budget"] = budget
            self._observation_update_locked(row, state="requesting_summary", next_attempt_at=None)

        def observe(state, *, last_reason=None, next_attempt_at=None):
            with self._lock:
                if not self._observation_current_locked(key, row) or row["_budget"] is not budget:
                    return
                self._refresh_observation_attempts_locked(row)
                changes = {"state": state, "next_attempt_at": next_attempt_at}
                if last_reason is not None:
                    changes["last_reason"] = last_reason
                self._observation_update_locked(row, **changes)
        return observe

    def _finish_compaction_observation_locked(self, system, operation_id, stats):
        ns = system.namespace
        key = (ns.user_id, ns.conversation_id, ns.domain_id or "")
        row = self._compaction_observations.get(key)
        if row is None or row["operation_id"] != operation_id or not self._observation_current_locked(key, row):
            return
        self._refresh_observation_attempts_locked(row)
        row["_prior_attempts"], row["_budget"] = row["actual_attempts"], None
        row["_finished"] = True
        # Only an atomic publication counts, not provider JSON or waiting.
        committed = stats.get("status") == "compacted"
        status = stats.get("status", "failed")
        state = "compacted" if committed else ("idle" if status == "not_due" else "needs_attention")
        if status == "cancelled":
            state = "cancelled"
        reason = stats.get("summary_failure_code")
        if reason:
            from memcore.llm.base import safe_llm_failure_code
            reason = safe_llm_failure_code(reason)
        else:
            reason = row["last_reason"] or ("" if state in {"idle", "compacted"} else "summary_not_committed")
        local_reason = stats.get("reason")
        if local_reason in {"maintenance_episode_exhausted", "maintenance_not_due", "maintenance_generation_changed"}:
            reason = local_reason
            if local_reason == "maintenance_episode_exhausted":
                state = "needs_attention"
        elif status == "blocked_by_open_turn":
            reason = "blocked_by_open_turn"
        elif local_reason == "history_prefix_no_savings":
            state, reason = "needs_attention", local_reason
        self._observation_update_locked(row, state=state, committed=committed,
            history_preserved=not committed, last_reason="" if committed else reason, next_attempt_at=None)

    def _waiting_compaction_observation_locked(self, system, pending, status=None):
        ns = system.namespace
        key = (ns.user_id, ns.conversation_id, ns.domain_id or "")
        row = self._compaction_observations.get(key)
        if row is not None and self._observation_current_locked(key, row):
            status = status or row["last_reason"]
            self._observation_update_locked(row,
                state=("waiting_service" if status != "blocked_by_open_turn" else "waiting_for_turn")
                    if self._compaction_due_port is not None else "needs_attention",
                next_attempt_at=(time.time() + max(0., pending.due - time.monotonic()))
                    if self._compaction_due_port is not None else None)

    def _exhaust_compaction_observation_locked(self, system):
        ns = system.namespace
        row = self._compaction_observations.get((ns.user_id, ns.conversation_id, ns.domain_id or ""))
        if row is not None:
            self._observation_update_locked(row, state="needs_attention",
                last_reason="maintenance_episode_exhausted", next_attempt_at=None)

    @memory_scope
    def compaction_recovery_snapshot(self, *, profile_user_id, session_id, character_pack_id=""):
        """Read-only business query: no system loading, retries, history reads or costs copying.

        Reopening a window obtains the same current facts from the manager. This
        is process-local observation, not a promise to resume after Host restart.
        """
        key = (str(profile_user_id).strip(), str(session_id).strip(), str(character_pack_id or "").strip())
        with self._lock:
            row = self._compaction_observations.get(key)
            if row is None:
                available = bool(self.available and not self._closing and not self._closed
                                 and not self._shutdown_event.is_set())
                return {"available": available, "state": "idle" if available else "unavailable",
                    "revision": self._compaction_observation_revision, "operation_id": "",
                    "last_reason": "" if available else "memory_unavailable", "actual_attempts": 0,
                    "attempts_basis": "sdk_admissions", "next_attempt_at": None,
                    "history_preserved": True, "committed": False}
            self._refresh_observation_attempts_locked(row)
            if not self._observation_current_locked(key, row):
                row["_prior_attempts"], row["_budget"] = row["actual_attempts"], None
                self._observation_update_locked(row, state="cancelled", last_reason="maintenance_scope_retired",
                    next_attempt_at=None, committed=False, history_preserved=True)
            return deepcopy({name: value for name, value in row.items() if not name.startswith("_")})
