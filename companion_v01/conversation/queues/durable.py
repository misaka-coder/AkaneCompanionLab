"""Own the durable queue state, source registration, admission and database operations."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from typing import Any, Awaitable, Callable

from companion_v01.conversation.inbox.contracts import SessionInboxItem
from companion_v01.conversation.inbox.service import SessionInboxStore

from .lifecycle import QueueLifecycleMixin
from .steering import QueueSteeringMixin
from .workers import QueueWorkersMixin


_SQLITE_LOCK_RETRY_DELAYS = (0.1, 0.25, 0.5)


def _is_sqlite_lock_error(error: sqlite3.OperationalError) -> bool:
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
        return True
    message = str(error).lower()
    return "database is locked" in message or "database is busy" in message


class DurableSessionWorkQueue(QueueWorkersMixin, QueueSteeringMixin, QueueLifecycleMixin):
    """Drain one durable envelope per session; sources opt into compatible batches."""

    def __init__(
        self,
        store: SessionInboxStore,
        handler: Callable[[str, list[SessionInboxItem]], Awaitable[None]] | None = None,
        *,
        schedule_task: Callable[[Awaitable[None]], Any] | None = None,
        on_error: Callable[[str, list[SessionInboxItem], BaseException], None] | None = None,
        worker_id: str = "",
        lease_seconds: float = 300.0,
        max_batch_items: int = 32,
        max_batch_bytes: int = 65_536,
    ) -> None:
        self._store = store
        self._fallback_handler = handler
        self._source_handlers: dict[
            str,
            Callable[[str, list[SessionInboxItem]], Awaitable[None]],
        ] = {}
        self._source_error_handlers: dict[
            str,
            Callable[[str, list[SessionInboxItem], BaseException], None],
        ] = {}
        self._batch_keys: dict[str, Callable[[SessionInboxItem], str]] = {}
        self._retry_yield_policies: dict[str, Callable[[SessionInboxItem], bool]] = {}
        self._schedule_task = schedule_task or asyncio.create_task
        self._on_error = on_error
        self._worker_id = str(worker_id or "").strip() or f"inbox_worker_{uuid.uuid4().hex}"
        self._lease_seconds = max(1.0, float(lease_seconds))
        self._max_batch_items = max(1, int(max_batch_items))
        self._max_batch_bytes = max(1, int(max_batch_bytes))
        self._workers: dict[str, Any] = {}
        self._wake_events: dict[str, asyncio.Event] = {}
        self._closing = False
        self._store_tasks: set[asyncio.Task[Any]] = set()
        self._steer_leases: dict[tuple[str, str], tuple[str, asyncio.Event, asyncio.Task]] = {}
        self._idle_listeners = []
        self._error_listeners = []
        # Only an ephemeral claim -> coordinator-token binding. Inbox rows remain
        # the sole authority for status, attempts, processing and terminal facts.
        self._active_turn_tokens: dict[tuple[str, int, str], str] = {}
        self._active_turn_lock = threading.RLock()

    @contextmanager
    def active_turn(self, items: list[SessionInboxItem], token: str):
        """Bind exactly these claimed inputs for the lifetime of their real turn."""
        if (not isinstance(token, str) or not token or not items
                or any(item.status != "claimed" or not item.claim_token for item in items)):
            raise ValueError("session_active_turn_claim_required")
        keys = [(item.item_id, item.attempts, item.claim_token) for item in items]
        with self._active_turn_lock:
            if any(key in self._active_turn_tokens for key in keys):
                raise ValueError("session_active_turn_already_bound")
            self._active_turn_tokens.update((key, token) for key in keys)
        try:
            yield
        finally:
            with self._active_turn_lock:
                for key in keys:
                    if self._active_turn_tokens.get(key) == token:
                        del self._active_turn_tokens[key]

    def active_turn_token(self, item: SessionInboxItem) -> str:
        """Missing preflight/retired claims never fall back to the latest turn."""
        if item.status != "claimed" or not item.claim_token:
            return ""
        with self._active_turn_lock:
            return self._active_turn_tokens.get((item.item_id, item.attempts, item.claim_token), "")

    async def list_desktop_inputs(self, *, profile_user_id, session_id, character_pack_id,
                                  sources=("desktop_workbench", "desktop_pet")):
        return await self._store_call(self._store.list_desktop_inputs,
            profile_user_id=profile_user_id, session_id=session_id,
            character_pack_id=character_pack_id, sources=sources)

    async def get_desktop_input(self, item_id, *, profile_user_id, session_id, character_pack_id,
                                sources=("desktop_workbench", "desktop_pet")):
        return await self._store_call(self._store.get_desktop_input, item_id,
            profile_user_id=profile_user_id, session_id=session_id,
            character_pack_id=character_pack_id, sources=sources)

    async def cancel_queued_desktop_input(self, item_id, *, profile_user_id, session_id,
                                         character_pack_id, expected_status, expected_attempts,
                                         expected_revision, sources=("desktop_workbench", "desktop_pet")):
        result = await self._store_call(self._store.cancel_queued_desktop_input, item_id,
            profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id,
            expected_status=expected_status, expected_attempts=expected_attempts,
            expected_revision=expected_revision, sources=sources)
        if result.get("ok"):
            # Even the last cancelled deferred row must wake its sleeping
            # worker so it can really retire, not wait out the old deadline.
            wake = self._wake_events.get(result["item"].session_key)
            if wake is not None:
                wake.set()
        await self._wake_after_settlement(item_id, result)
        return result

    def bind_error_listener(self, listener):
        """Observe retryable deferrals and terminal errors; inspect the error type."""
        if listener not in self._error_listeners:
            self._error_listeners.append(listener)

    async def cancel_queued_workbench_inputs(self, *, profile_user_id, session_id, character_pack_id):
        return await self._store_call(self._store.cancel_queued_workbench_inputs,
            profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id)

    def bind_idle_listener(self, listener):
        if listener not in self._idle_listeners:
            self._idle_listeners.append(listener)

    async def _notify_idle(self, key):
        if not self._closing and not self.has_work(key):
            for listener in tuple(self._idle_listeners):
                await listener(key)

    async def _store_call(self, function, *args, **kwargs):
        # Cancelling an asyncio waiter does not stop its database thread. Keep
        # ownership until the thread has really finished, even during shutdown.
        for attempt in range(len(_SQLITE_LOCK_RETRY_DELAYS) + 1):
            task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
            self._store_tasks.add(task)
            task.add_done_callback(self._store_done)
            try:
                return await asyncio.shield(task)
            except sqlite3.OperationalError as exc:
                if not _is_sqlite_lock_error(exc) or attempt >= len(_SQLITE_LOCK_RETRY_DELAYS):
                    raise
                await asyncio.sleep(_SQLITE_LOCK_RETRY_DELAYS[attempt])

    def _store_done(self, task: asyncio.Task[Any]) -> None:
        self._store_tasks.discard(task)
        if not task.cancelled():
            task.exception()  # Also observe failures after a caller is cancelled.

    def register_handler(
        self,
        source: Any,
        handler: Callable[[str, list[SessionInboxItem]], Awaitable[None]],
        *,
        on_error: Callable[[str, list[SessionInboxItem], BaseException], None] | None = None,
        batch_key: Callable[[SessionInboxItem], str] | None = None,
        can_yield_retry: Callable[[SessionInboxItem], bool] | None = None,
    ) -> None:
        normalized = str(source or "").strip()
        if not normalized or not callable(handler):
            raise ValueError("session_work_source_and_handler_required")
        self._source_handlers[normalized] = handler
        if batch_key is None:
            self._batch_keys.pop(normalized, None)
        else:
            self._batch_keys[normalized] = batch_key
        if can_yield_retry is None:
            self._retry_yield_policies.pop(normalized, None)
        else:
            self._retry_yield_policies[normalized] = can_yield_retry
        if on_error is None:
            self._source_error_handlers.pop(normalized, None)
        else:
            self._source_error_handlers[normalized] = on_error

    async def requeue_claim(
        self,
        item_id: Any,
        *,
        claim_token: Any,
        error: Any,
    ) -> dict[str, Any]:
        result = await self._store_call(
            self._store.fail,
            item_id,
            claim_token=claim_token,
            error=error,
            retryable=True,
        )
        await self._wake_after_settlement(item_id, result)
        return result

    async def commit_claim(self, item_id: Any, *, claim_token: Any) -> dict[str, Any]:
        result = await self._store_call(
            self._store.commit,
            item_id,
            claim_token=claim_token,
        )
        await self._wake_after_settlement(item_id, result)
        return result

    async def _wake_after_settlement(self, item_id: Any, result: dict[str, Any]) -> None:
        if result.get("ok"):
            item = await self._store_call(self._store.get, item_id)
            if not self._closing and item is not None and await self._store_call(self._store.pending_count, item.session_key):
                self._ensure_worker(item.session_key)
            elif item is not None:
                await self._notify_idle(item.session_key)

    def _batch_key(self, item: SessionInboxItem) -> str:
        policy = self._batch_keys.get(item.source)
        return policy(item) if policy is not None else ""

    def _can_yield_retry(self, item: SessionInboxItem) -> bool:
        policy = self._retry_yield_policies.get(item.source)
        return bool(policy and policy(item))

    async def begin_processing(self, items: list[SessionInboxItem]) -> None:
        result = await self._store_call(self._store.begin_processing, items)
        if not result.get("ok"):
            raise RuntimeError(str(result.get("reason") or "session_processing_fence_failed"))

    async def enqueue(self, *, schedule: bool = True, **fields: Any) -> dict[str, Any]:
        if self._closing:
            return {"ok": False, "status": "stopping", "reason": "session_queue_stopping"}
        # Admission owns both persistence and the wakeup. Cancelling only the
        # caller must not strand a successful write before its worker is woken.
        # Track the whole handoff in the same shutdown fence as its DB thread.
        task = asyncio.create_task(self._enqueue_and_schedule(schedule=schedule, fields=fields))
        self._store_tasks.add(task)
        task.add_done_callback(self._store_done)
        return await asyncio.shield(task)

    async def _enqueue_and_schedule(self, *, schedule: bool, fields: dict[str, Any]) -> dict[str, Any]:
        result = await self._store_call(self._store.enqueue, **fields)
        if schedule and result.get("ok") and result.get("status") in {"queued", "duplicate"}:
            item = result.get("item")
            if result.get("status") == "queued" or getattr(item, "status", "") == "queued":
                self._ensure_worker(str(fields.get("session_key") or "").strip())
        return result

    async def claim_for_active_turn(self, session_key: Any, item_id: Any) -> dict[str, Any]:
        """Reserve a just-persisted steer without waiting behind ordinary turns."""

        if self._closing:
            return {"ok": False, "status": "stopping", "reason": "session_queue_stopping"}
        claim = await self._store_call(
            self._store.claim_next,
            session_key,
            worker_id=self._worker_id,
            lease_seconds=self._lease_seconds,
            expected_item_id=item_id,
        )
        if self._closing and claim.get("ok"):
            await self._store_call(self._store.settle_claims, list(claim.get("items") or [claim["item"]]),
                                   status="queued", error="session_queue_stopping")
            return {"ok": False, "status": "stopping", "reason": "session_queue_stopping"}
        return claim

    async def schedule_session(self, session_key: Any) -> None:
        self._ensure_worker(str(session_key or "").strip())

    def has_work(self, session_key: Any) -> bool:
        key = str(session_key or "").strip()
        if not key:
            return False
        worker = self._workers.get(key)
        if worker is not None and not bool(getattr(worker, "done", lambda: False)()):
            return True
        return self._store.pending_count(key) > 0

    def pending_count(self, session_key: Any) -> int:
        return self._store.pending_count(session_key)
