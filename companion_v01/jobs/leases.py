"""Keep an executing worker's existing claim alive; never acquire or replay work.

[关系说明] docs/execution_lifecycle.md#取消与租约
"""
from __future__ import annotations

import logging
import threading
import weakref

from companion_v01.jobs.contracts import HostJob, JOB_TERMINAL_STATUSES
from companion_v01.jobs.store.service import HostJobStore


logger = logging.getLogger("akane.host_job_leases")


class JobClaimLease:
    """One renewable claim, bounded by the real execution owner's lifetime.

    Cancellation/revocation is not process termination: keep renewing while a
    runner drains, including ``control_state=stopping``. A failed renewal never
    claims again and must not cause a side-effecting invocation to be replayed.
    The Store clock remains the only lease/expiry authority.
    """

    def __init__(self, store: HostJobStore, job: HostJob, claim_token: str, *,
                 lease_seconds: float, interval_seconds: float = 30.0) -> None:
        if not claim_token or not 0 < interval_seconds < lease_seconds:
            raise ValueError("host_job_lease_configuration_invalid")
        self.store = store
        self.job = job
        self.claim_token = claim_token
        self.lease_seconds = lease_seconds
        self.interval_seconds = interval_seconds
        self.reason = ""
        self._stop = threading.Event()
        self._lost = threading.Event()
        self._thread: threading.Thread | None = None
        # Do not keep an abandoned in-memory runtime alive just to renew it.
        weakref.finalize(self, self._stop.set)

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def start(self) -> JobClaimLease:
        if self._thread is not None or self._stop.is_set():
            raise RuntimeError("host_job_lease_already_started_or_closed")
        self._thread = threading.Thread(target=_renew_loop,
            args=(weakref.ref(self), self._stop, self.interval_seconds),
            name="host-job-lease", daemon=True)
        self._thread.start()
        return self

    def renew(self) -> bool:
        """One heartbeat; exposed for deterministic fake-clock verification."""
        if self._stop.is_set():
            return False
        try:
            if self.store.renew_claim(self.job.job_id, claim_token=self.claim_token,
                                      lease_seconds=self.lease_seconds):
                self.reason = ""
                return True
        except Exception as exc:
            # An unavailable observation is not proof of a stolen/expired claim.
            # Retry on the next heartbeat; only Store CAS rejection fences work.
            # The worker must still try to persist its actual result, with the
            # Store's original token/expiry checks as the settlement authority.
            self.reason = "host_job_lease_renewal_failed"
            logger.warning("job lease renewal failed: %s (%s)", self.job.job_id, type(exc).__name__)
            return False
        try:
            current = self.store.get(self.job.job_id, owner=self.job.owner)
            if (current is not None and current.status in JOB_TERMINAL_STATUSES
                    and current.recovery_state != "unknown"):
                self._stop.set()
                return False
        except Exception as exc:
            # renew_claim already rejected this exact token; a failed follow-up
            # read cannot restore ownership or justify replaying the operation.
            logger.warning("job lease state unreadable: %s (%s)", self.job.job_id, type(exc).__name__)
        self.reason = "host_job_claim_not_owned"
        self._lost.set()
        self._stop.set()
        logger.warning("job lease lost: %s (%s)", self.job.job_id, self.reason)
        return False

    def raise_if_lost(self) -> None:
        if self.lost:
            raise RuntimeError(self.reason)

    def close(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.ident is not None and thread is not threading.current_thread():
            # Store I/O is bounded by its SQLite timeout. Do not acknowledge
            # shutdown while an in-flight heartbeat is still using that Store.
            thread.join()


def _renew_loop(reference, stopped: threading.Event, interval: float) -> None:
    # Holding only a weak reference while waiting lets test/runtime owners be
    # collected. An orphaned execution must expire, not renew forever.
    while not stopped.wait(interval):
        lease = reference()
        if lease is None:
            return
        lease.renew()
        del lease
