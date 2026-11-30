"""Plugin-scoped notification availability and delivery deduplication."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any, Callable

from akane_plugin import NotificationIntent, NotificationResult

MAX_NOTIFICATION_IDEMPOTENCY_KEY_CHARS = 128
MAX_NOTIFICATION_DELIVERY_HISTORY = 4096


class _NotificationDeliveryLedger:
    """Process-lifetime, plugin-scoped deduplication for notification delivery."""

    def __init__(self, *, max_delivered: int = MAX_NOTIFICATION_DELIVERY_HISTORY) -> None:
        self._max_delivered = max(1, int(max_delivered))
        self._lock = asyncio.Lock()
        self._delivered: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._inflight: dict[tuple[str, str], asyncio.Future[NotificationResult]] = {}

    async def reserve(
        self,
        plugin_id: str,
        idempotency_key: str,
    ) -> tuple[str, asyncio.Future[NotificationResult] | None]:
        scoped_key = (plugin_id, idempotency_key)
        async with self._lock:
            if scoped_key in self._delivered:
                self._delivered.move_to_end(scoped_key)
                return "delivered", None
            existing = self._inflight.get(scoped_key)
            if existing is not None:
                return "inflight", existing
            future = asyncio.get_running_loop().create_future()
            self._inflight[scoped_key] = future
            return "owner", future

    async def finish(
        self,
        plugin_id: str,
        idempotency_key: str,
        result: NotificationResult,
    ) -> None:
        scoped_key = (plugin_id, idempotency_key)
        async with self._lock:
            future = self._inflight.pop(scoped_key, None)
            if result.ok:
                self._delivered[scoped_key] = None
                self._delivered.move_to_end(scoped_key)
                while len(self._delivered) > self._max_delivered:
                    self._delivered.popitem(last=False)
            if future is not None and not future.done():
                future.set_result(result)


class _PluginScopedNotificationPort:
    """Namespace one host notification port to a single activated plugin."""

    def __init__(
        self,
        *,
        plugin_id: str,
        delegate: Any,
        ledger: _NotificationDeliveryLedger,
        availability_provider: Callable[[], bool],
    ) -> None:
        self._plugin_id = plugin_id
        self._delegate = delegate
        self._ledger = ledger
        self._availability_provider = availability_provider

    async def send(self, intent: NotificationIntent) -> NotificationResult:
        try:
            available = bool(self._availability_provider())
        except Exception:
            available = False
        if not available:
            return NotificationResult(ok=False, status="host_unavailable", reason="host_unavailable")
        if not isinstance(intent, NotificationIntent):
            return NotificationResult(ok=False, status="rejected", reason="invalid_notification_intent")
        idempotency_key = str(intent.idempotency_key or "").strip()
        if not idempotency_key or len(idempotency_key) > MAX_NOTIFICATION_IDEMPOTENCY_KEY_CHARS:
            return NotificationResult(ok=False, status="rejected", reason="invalid_idempotency_key")

        reservation, future = await self._ledger.reserve(self._plugin_id, idempotency_key)
        if reservation == "delivered":
            return NotificationResult(ok=True, status="already_delivered")
        if reservation == "inflight" and future is not None:
            prior_result = await asyncio.shield(future)
            if prior_result.ok:
                return NotificationResult(ok=True, status="already_delivered")
            return prior_result

        try:
            result = await self._delegate.send(intent)
            if not isinstance(result, NotificationResult):
                result = NotificationResult(ok=False, status="error", reason="invalid_notification_result")
        except asyncio.CancelledError:
            cancelled_result = NotificationResult(ok=False, status="error", reason="delivery_cancelled")
            await asyncio.shield(self._ledger.finish(self._plugin_id, idempotency_key, cancelled_result))
            raise
        except Exception:
            result = NotificationResult(ok=False, status="error", reason="delivery_exception")

        await asyncio.shield(self._ledger.finish(self._plugin_id, idempotency_key, result))
        return result


class NullNotificationPort:
    """Unavailable notification adapter when no channel is bound."""

    async def send(self, intent: NotificationIntent) -> NotificationResult:
        return NotificationResult(
            ok=False,
            status="not_configured",
            reason="no_notification_port_bound",
        )


__all__ = ["MAX_NOTIFICATION_IDEMPOTENCY_KEY_CHARS", "NullNotificationPort"]
