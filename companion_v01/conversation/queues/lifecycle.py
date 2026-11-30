"""Fence new work and observe the real worker, database-thread and claim lifecycle."""
from __future__ import annotations

import asyncio
from typing import Any


class QueueLifecycleMixin:
    """Fence new work and observe the real worker, database-thread and claim lifecycle."""

    def request_shutdown(self) -> None:
        """Fence admission and wake deferred workers without cancelling handlers."""
        self._closing = True
        for event in self._wake_events.values():
            event.set()

    def is_idle_for_restart(self) -> bool:
        """Include work before/after its conversational hold, and pending DB threads."""
        return not self._steer_leases and not any(not worker.done() for worker in self._workers.values()) and not any(
            not task.done() for task in self._store_tasks)

    async def close(self, *, timeout: float = 10.0) -> dict[str, Any]:
        self.request_shutdown()
        deadline = asyncio.get_running_loop().time() + max(0.0, float(timeout))
        while True:
            workers = [worker for worker in self._workers.values() if not worker.done()]
            operations = [task for task in self._store_tasks if not task.done()]
            operations.extend(task for _token, _event, task in self._steer_leases.values() if not task.done())
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            if workers or operations:
                if remaining:
                    await asyncio.wait(set(workers + operations), timeout=remaining)
                workers = [worker for worker in self._workers.values() if not worker.done()]
                operations = [task for task in self._store_tasks if not task.done()]
                operations.extend(task for _token, _event, task in self._steer_leases.values() if not task.done())
                if workers or operations:
                    return {"status": "degraded", "reason": "session_queue_drain_timeout",
                            "workers": len(workers), "store_operations": len(operations)}
            # A steer can be owned by a direct request, outside _workers.
            count_task = asyncio.create_task(self._store_call(self._store.owned_claim_count, self._worker_id))
            done, _ = await asyncio.wait((count_task,), timeout=max(0.01, remaining))
            if not done:
                count_task.cancel()
                await asyncio.gather(count_task, return_exceptions=True)
                return {"status": "degraded", "reason": "session_queue_store_timeout"}
            claims = count_task.result()
            if not claims and not self._store_tasks:
                return {"status": "stopped", "reason": "", "workers": 0, "store_operations": 0, "owned_claims": 0}
            if asyncio.get_running_loop().time() >= deadline:
                return {"status": "degraded", "reason": "session_queue_claims_pending", "owned_claims": claims}
            await asyncio.sleep(min(0.05, max(0.0, deadline - asyncio.get_running_loop().time())))
            if asyncio.get_running_loop().time() >= deadline:
                return {"status": "degraded", "reason": "session_queue_claims_pending", "owned_claims": claims}

    async def recover(self) -> int:
        if self._closing:
            return 0
        await self._store_call(self._store.recover_abandoned_claims)
        keys = await self._store_call(self._store.pending_session_keys)
        for key in keys:
            self._ensure_worker(key)
        return len(keys)
