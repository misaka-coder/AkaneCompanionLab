"""Own additional inbox leases handed to one exact active turn, not its caller."""
from __future__ import annotations

import asyncio
import logging

from companion_v01.conversation.inbox.contracts import SessionInboxItem


logger = logging.getLogger("companion_v01.durable_session_queue")


class QueueSteeringMixin:
    def offer_steer(self, coordinator, *, item: SessionInboxItem, **fields):
        """Transfer a claimed input to the mailbox and its turn-scoped lease owner."""
        if (item.status != "claimed" or not item.claim_token
                or item.profile_user_id != fields["profile_user_id"]
                or item.session_id != fields["session_id"]):
            raise ValueError("session_steer_claim_required")
        key = (item.item_id, item.claim_token)
        if key in self._steer_leases:
            raise ValueError("session_steer_already_owned")
        if self._closing:
            return {"ok": False, "status": "stopping", "reason": "session_queue_stopping"}
        coordinator.bind_after_turn_listener(self._release_steer_leases)
        result = coordinator.offer_steer(**fields, receipt_item_id=item.item_id,
                                         receipt_claim_token=item.claim_token)
        if result.get("ok"):
            # No await between mailbox admission and registering ownership. The
            # model thread may already settle the receipt; the keeper reads it.
            retired = asyncio.Event()
            task = asyncio.create_task(self._keep_steer_alive(coordinator, result["turn_token"], item, retired))
            self._steer_leases[key] = (result["turn_token"], retired, task)
            task.add_done_callback(lambda finished: self._steer_done(key, finished))
        return result

    def _steer_done(self, key, task):
        self._steer_leases.pop(key, None)
        if not task.cancelled() and task.exception() is not None:
            logger.error("steer lease lifecycle failed", exc_info=task.exception())

    async def _release_steer_leases(self, *, turn_token, **_fields):
        tasks = []
        for token, retired, task in tuple(self._steer_leases.values()):
            if token == turn_token:
                retired.set()
                tasks.append(task)
        if tasks:
            # Cancelling the releasing request must not cancel the DB cleanup.
            await asyncio.shield(asyncio.gather(*tasks))

    async def _keep_steer_alive(self, coordinator, token, item, retired):
        try:
            while True:
                current = await self._store_call(self._store.get, item.item_id)
                if current is None or current.status != "claimed" or current.claim_token != item.claim_token:
                    return
                if retired.is_set():
                    # Existing input-release listeners may already have settled
                    # pending mail. Also cover drained-but-interrupted input:
                    # begin_processing makes its outcome unknown, never replayed.
                    result = await self._store_call(self._store.settle_claims, [item],
                                                   status="queued", error="next_model_turn")
                    await self._wake_after_settlement(item.item_id, result)
                    return
                result = await self._store_call(self._store.renew_claims, [item], lease_seconds=self._lease_seconds)
                if not result.get("ok"):
                    # Commit/requeue may race renewal. Re-read the exact claim,
                    # never acquire or extend a replacement attempt's lease.
                    current = await self._store_call(self._store.get, item.item_id)
                    if current is None or current.status != "claimed" or current.claim_token != item.claim_token:
                        return
                    raise RuntimeError("session_claim_lease_lost")
                try:
                    await asyncio.wait_for(retired.wait(), timeout=self._lease_seconds / 3)
                except asyncio.TimeoutError:
                    pass
        except Exception as exc:
            # Fail this claim before another safe boundary can consume it, and
            # stop only the owning turn. Never cancel a successor or retry input
            # whose model-side effects may already have begun.
            coordinator.request_stop_token(token)
            result = await self._store_call(self._store.settle_claims, [item],
                                           status="failed", error="session_claim_lease_lost")
            self._report_error(item.session_key, [item], exc)
            await self._wake_after_settlement(item.item_id, result)
            raise
