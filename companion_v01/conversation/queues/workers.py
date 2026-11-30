"""Run each session envelope with the original wake events, leases and settlement."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from companion_v01.conversation.inbox.contracts import SessionInboxItem

from .contracts import RetryableSessionWorkError, SessionWorkError


logger = logging.getLogger("companion_v01.durable_session_queue")


class QueueWorkersMixin:
    """Run each session envelope with the original wake events, leases and settlement."""

    def _ensure_worker(self, key: str) -> None:
        if not key or self._closing:
            return
        self._wake_events.setdefault(key, asyncio.Event()).set()
        current = self._workers.get(key)
        if current is not None and not bool(getattr(current, "done", lambda: False)()):
            return
        self._workers[key] = self._schedule_task(self._drain(key))

    async def _drain(self, key: str) -> None:
        recheck_idle = False
        wake = self._wake_events.setdefault(key, asyncio.Event())
        try:
            while not self._closing:
                # Clear before the DB read so an enqueue racing that read is
                # still observed when this worker reaches its deferred wait.
                wake.clear()
                claim = await self._store_call(
                    self._store.claim_next,
                    key,
                    worker_id=self._worker_id,
                    lease_seconds=self._lease_seconds,
                    batch_key=self._batch_key,
                    can_yield_retry=self._can_yield_retry,
                    max_batch_items=self._max_batch_items,
                    max_batch_bytes=self._max_batch_bytes,
                )
                if not claim.get("ok"):
                    if claim.get("status") == "deferred":
                        # Ordinary deferred input remains an ordering barrier.
                        # New admission may make source-authorized retry work
                        # yield; recheck immediately rather than sleeping through it.
                        try:
                            await asyncio.wait_for(wake.wait(), timeout=max(0.01, float(claim["retry_after"])))
                        except asyncio.TimeoutError:
                            pass
                        continue
                    recheck_idle = claim.get("status") == "idle"
                    return
                item = claim.get("item")
                if not isinstance(item, SessionInboxItem):
                    return
                items = list(claim.get("items") or [item])
                if self._closing:
                    await self._store_call(self._store.settle_claims, items,
                                           status="queued", error="session_queue_stopping")
                    return
                try:
                    handler = self._source_handlers.get(item.source) or self._fallback_handler
                    if handler is None:
                        raise LookupError("session_work_handler_unavailable")
                    await self._handle_with_lease(handler, key, items)
                except asyncio.CancelledError:
                    await asyncio.shield(
                        self._store_call(
                            self._store.settle_claims,
                            items,
                            status="queued",
                            error="worker_cancelled",
                        )
                    )
                    raise
                except RetryableSessionWorkError as exc:
                    await self._store_call(
                        self._store.settle_claims,
                        items,
                        status="queued",
                        error=exc.reason,
                        retry_delay_seconds=exc.retry_delay_seconds,
                    )
                    self._report_error(key, items, exc)
                    continue
                except Exception as exc:
                    await self._store_call(
                        self._store.settle_claims,
                        items,
                        status="failed",
                        error=exc.reason if isinstance(exc, SessionWorkError) else exc.__class__.__name__,
                    )
                    self._report_error(key, items, exc)
                    continue
                settled = await self._store_call(
                    self._store.settle_claims,
                    items,
                    status="committed",
                )
                if not settled.get("ok"):
                    self._report_error(key, items, RuntimeError("session_claim_settlement_failed"))
                    return
        finally:
            self._workers.pop(key, None)
            self._wake_events.pop(key, None)
            # enqueue() can race the final empty DB check while this worker
            # still looks busy. Retire and recheck without an await in between.
            if not self._closing and recheck_idle and self._store.pending_count(key):
                self._ensure_worker(key)
            elif recheck_idle:
                await self._notify_idle(key)

    async def _renew_claim_lease(self, items: list[SessionInboxItem]) -> None:
        while True:
            await asyncio.sleep(self._lease_seconds / 3)
            result = await self._store_call(self._store.renew_claims, items, lease_seconds=self._lease_seconds)
            if not result.get("ok"):
                raise RuntimeError("session_claim_lease_lost")

    @asynccontextmanager
    async def keep_claim_alive(self, items: list[SessionInboxItem]):
        """Renew foreground claims, including time spent waiting for the turn lock."""
        owner = asyncio.current_task()
        renewal_error = None

        async def renew() -> None:
            nonlocal renewal_error
            try:
                await self._renew_claim_lease(items)
            except Exception as exc:
                renewal_error = exc
                owner.cancel()

        heartbeat = asyncio.create_task(renew())
        try:
            yield
        except asyncio.CancelledError:
            if renewal_error is not None:
                owner.uncancel()
                raise renewal_error
            raise
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _handle_with_lease(self, handler, key: str, items: list[SessionInboxItem]) -> None:
        work = asyncio.create_task(handler(key, items))
        heartbeat = asyncio.create_task(self._renew_claim_lease(items))
        try:
            done, _ = await asyncio.wait((work, heartbeat), return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat
            await work
        finally:
            for task in (work, heartbeat):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, heartbeat, return_exceptions=True)

    def _report_error(self, key: str, items: list[SessionInboxItem], exc: BaseException) -> None:
        for listener in tuple(self._error_listeners):
            try:
                listener(key, items, exc)
            except Exception:
                logger.exception("session work lifecycle observer failed")
        handler = self._source_error_handlers.get(items[0].source) or self._on_error
        if handler is not None:
            try:
                handler(key, items, exc)
            except Exception:
                logger.exception("session work error observer failed")
        else:
            logger.error("session work failed: %s", type(exc).__name__)
