"""Due retries belong to this namespace owner, using the Host's existing port."""
from __future__ import annotations

from dataclasses import dataclass
import time

from ...model_runtime.retry import is_transient_failure
from .observations import MemcoreCompactionObservationMixin


@dataclass(eq=False)
class _CompactionCooldown:
    due: float
    route_stamp: tuple


@dataclass(eq=False)
class _Maintenance:
    system: object
    profile: str
    route_stamp: tuple
    started_at: float
    due: float
    handle: object = None


class MemcoreMaintenanceMixin(MemcoreCompactionObservationMixin):
    def bind_due_port(self, port):
        with self._lock:
            self._compaction_due_port = port
            for key, pending in self._compaction_maintenance.items():
                self._arm_maintenance_locked(key, pending)

    def _maintenance_route_stamp(self, system):
        namespace = system.namespace
        key = (namespace.user_id, namespace.conversation_id, namespace.domain_id or "")
        runtime = self._session_llms.get(key, self.llm)
        return (getattr(runtime, "_route_scope", None), self._compaction_chat_model_override(key))

    def _compaction_retry_deadline_locked(self, system):
        key = self._compaction_namespace_key(system)
        route_stamp = self._maintenance_route_stamp(system)
        pending = self._compaction_maintenance.get(key)
        if pending is not None and pending.route_stamp != route_stamp:
            self._cancel_maintenance_locked(key)
        cooldown = self._compaction_retry_after.get(key)
        if cooldown is None:
            return 0.0
        if cooldown.route_stamp != route_stamp:
            self._compaction_retry_after.pop(key, None)
            return 0.0
        return cooldown.due

    def _record_compaction_retry_locked(self, system, route_stamp, *, local_delay=0.0):
        namespace = system.namespace
        owner_key = (namespace.user_id, namespace.conversation_id, namespace.domain_id or "")
        if (self._closing or self._closed or owner_key in self._deleting_namespaces
                or self._systems.get(owner_key) is not system
                or self._maintenance_route_stamp(system) != route_stamp):
            return
        failure = self._compaction_failures.get(owner_key)
        retry_at = None
        if failure is not None:
            if failure.kind == "service_cooldown":
                retry_at = failure.next_attempt_at
            elif (is_transient_failure(failure) and failure.retry_after_s is not None
                    and failure.received_at is not None):
                retry_at = failure.received_at + failure.retry_after_s
        delay = max(local_delay, max(0.0, retry_at - time.time()) if retry_at is not None else 0.0)
        if delay > 0:
            # Provider advice survives logical-request exhaustion, even when it
            # exceeds the automatic maintenance episode. It belongs to this
            # route; a later model/config choice gets its own admission check.
            key = self._compaction_namespace_key(system)
            due = max(self._compaction_retry_deadline_locked(system), time.monotonic() + delay)
            self._compaction_retry_after[key] = _CompactionCooldown(due, route_stamp)

    def _maintenance_current_locked(self, key, pending):
        namespace = pending.system.namespace
        owner_key = (namespace.user_id, namespace.conversation_id, namespace.domain_id or "")
        return (not self._closing and not self._closed and owner_key not in self._deleting_namespaces
            and self._systems.get(owner_key) is pending.system
            and self._compaction_maintenance.get(key) is pending
            and self._maintenance_route_stamp(pending.system) == pending.route_stamp)

    def _cancel_maintenance_locked(self, key):
        pending = self._compaction_maintenance.pop(key, None)
        port = self._compaction_due_port
        if pending is not None and pending.handle is not None and port is not None:
            port.cancel_due(pending.handle)

    def _cancel_all_maintenance_locked(self):
        # The port is optional for standalone/legacy managers. No private timer
        # is created when a Host loop has not been bound.
        for key in list(getattr(self, "_compaction_maintenance", {})):
            self._cancel_maintenance_locked(key)

    def _arm_maintenance_locked(self, key, pending):
        self._waiting_compaction_observation_locked(pending.system, pending)
        port = self._compaction_due_port
        if port is None:
            return
        if pending.handle is not None:
            port.cancel_due(pending.handle)
        pending.handle = port.schedule_due(key="memcore:" + self._compaction_owner_ref + ":" + self._compaction_namespace_hash(pending.system),
            due_at=time.time() + max(.05, pending.due - time.monotonic()),
            callback=lambda: self._maintenance_due(key, pending))

    def _maintenance_due(self, key, pending):
        with self._lock:
            if not self._maintenance_current_locked(key, pending):
                if self._compaction_maintenance.get(key) is pending:
                    self._cancel_maintenance_locked(key)
                return
            now = time.monotonic()
            if now - pending.started_at >= 1800:
                self._exhaust_compaction_observation_locked(pending.system)
                self._cancel_maintenance_locked(key)
                return
            active = self._background_compactions.get(key)
            if active is not None and not active.done():
                return  # The actual Future's completion owns its next decision.
            due = self._compaction_retry_deadline_locked(pending.system) or pending.due
            if due > now:
                pending.due = due
                self._arm_maintenance_locked(key, pending)
                return
            self._compaction_retry_after.pop(key, None)
            self._submit_compaction_locked(compaction_key=key, system=pending.system,
                provider_profile=pending.profile)

    def _start_compaction_future(self, key, system, profile):
        owner_key = (system.namespace.user_id, system.namespace.conversation_id, system.namespace.domain_id or "")
        self._compaction_failures.pop(owner_key, None)
        pending = self._compaction_maintenance.get(key)
        if pending is not None:
            return system.runtime.submit_compaction(self._run_due_maintenance, key, pending)
        return system.compact_due_background(provider_profile=profile)

    def _run_due_maintenance(self, key, pending):
        # This is executed in the SAME MemCoreRuntime executor, not in the loop
        # callback. Revalidate after any pool/lane delay, immediately before the
        # real core run_due (which rechecks thresholds and open-turn authority).
        with self._lock:
            if not self._maintenance_current_locked(key, pending):
                return {"status": "cancelled", "reason": "maintenance_generation_changed"}
            if time.monotonic() - pending.started_at >= 1800:
                return {"status": "cancelled", "reason": "maintenance_episode_exhausted"}
            if self._compaction_retry_deadline_locked(pending.system) > time.monotonic():
                return {"status": "cancelled", "reason": "maintenance_not_due"}
        return pending.system.compact_due_sync(provider_profile=pending.profile)

    def _queue_maintenance_locked(self, key, system, profile, status):
        owner_key = (system.namespace.user_id, system.namespace.conversation_id, system.namespace.domain_id or "")
        failure = self._compaction_failures.pop(owner_key, None)
        prior = self._compaction_maintenance.get(key)
        started = prior.started_at if prior is not None else time.monotonic()
        self._cancel_maintenance_locked(key)
        if (self._closing or self._closed or owner_key in self._deleting_namespaces
                or self._systems.get(owner_key) is not system or status == "cancelled"):
            return
        eligible = status == "blocked_by_open_turn" or is_transient_failure(failure) or (
            failure is not None and failure.kind == "service_cooldown")
        if not eligible or time.monotonic() - started >= 1800:
            return
        due = self._compaction_retry_deadline_locked(system) or time.monotonic()
        if due > started + 1800:
            return
        pending = _Maintenance(system, profile, self._maintenance_route_stamp(system), started, due)
        self._compaction_maintenance[key] = pending
        self._arm_maintenance_locked(key, pending)

    def _observe_compaction_failure(self, key, epoch, failure):
        with self._lock:
            if self._namespace_epochs.get(key) is epoch and key not in self._deleting_namespaces:
                self._compaction_failures[key] = failure
