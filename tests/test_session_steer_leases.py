"""Real inbox/coordinator/memory handoff regressions; no external model or service."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.controls.input_recording import TurnSteeringMemoryMixin
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.requests import HostTurnRequests
from companion_v01.store import MemoryStore
from tests.test_session_inbox import _Clock


class _Consumer(TurnSteeringMemoryMixin):
    def __init__(self, path, inbox):
        self.store = MemoryStore(path.parent / "memory")
        self.session_inbox_store = inbox
        self.appended = []
        self.append_ok = True
        self.append_error = None

    def _append_memcore_turn_user_input(self, **fields):
        # This replaces only the MemCore append sink, not receipt ownership,
        # memory persistence or the pre-consumption processing fence.
        if self.append_error:
            raise self.append_error
        self.appended.append(fields["user_record"])
        return {"ok": self.append_ok}


class SessionSteerLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "inbox.db"
        self.clock = _Clock()
        self.store = SessionInboxStore(self.path, clock=self.clock)
        self.coordinator = TurnCoordinator()
        self.handled = []

        async def handler(_key, items):
            self.handled.extend(item.item_id for item in items)

        self.queue = DurableSessionWorkQueue(self.store, handler, lease_seconds=1)
        self.requests = HostTurnRequests(lambda *_args, **_kwargs: None)
        self.requests.bind_runtime(self.queue, self.coordinator)
        self.consumer = _Consumer(self.path, self.store)
        self.addAsyncCleanup(self.queue.close, timeout=2)

    async def reserve(self, name="steer", session="s"):
        receipt = await self.queue.enqueue(session_key=f"p\0{session}", profile_user_id="p",
            session_id=session, kind="turn", payload={"message": name}, source="qq",
            source_event_id=name, schedule=False)
        return (await self.queue.claim_for_active_turn(f"p\0{session}", receipt["item_id"]))["item"]

    def offer(self, item, actor="owner"):
        return self.queue.offer_steer(self.coordinator, item=item, profile_user_id="p",
            session_id="s", actor_id=actor, content="extra input", source_id="steer_" + item.item_id)

    def consume(self, steers):
        raw = []
        applied, failed = self.consumer._record_turn_steering_inputs(steers=steers, turn_id="turn",
            recent_raw_for_turn=raw, profile_user_id="p", session_id="s", character_pack_id="c")
        settled = self.consumer._settle_turn_steering_receipts(steers=steers,
            applied_source_ids=applied, failed_source_ids=failed)
        return raw, applied, failed, settled

    async def test_waiting_steer_survives_multiple_leases_and_commits_once(self):
        async with self.coordinator.hold("p", "s", actor_id="owner") as token:
            original = await self.reserve("original")
            await self.queue.begin_processing([original])
            async with self.queue.keep_claim_alive([original]):
                item = await self.reserve()
                self.assertTrue(self.offer(item)["ok"])
                first_lease = item.lease_until
                # Advance the durable clock only after a real async heartbeat.
                for _ in range(4):
                    previous = self.store.get(item.item_id).lease_until
                    self.clock.value += 0.4
                    async with asyncio.timeout(2):
                        while self.store.get(item.item_id).lease_until <= previous:
                            await asyncio.sleep(0.02)
                    self.store.claim_next("other-session", worker_id="other", lease_seconds=1)
                    self.assertEqual(self.store.get(item.item_id).status, "claimed")
                self.assertGreater(self.clock.value, first_lease)
                raw, applied, failed, settled = self.consume(self.coordinator.drain(token)["steers"])
                self.assertEqual((len(raw), len(applied), len(failed)), (1, 1, 0))
                self.assertEqual(settled["committed"], 1)
                self.assertEqual(len(self.consumer.appended), 1)
                self.assertEqual(self.store.get(item.item_id).status, "committed")
            await self.queue.commit_claim(original.item_id, claim_token=original.claim_token)
        self.assertEqual(self.queue._steer_leases, {})
        self.assertEqual(self.handled, [])

    async def test_expired_reclaimed_steer_cannot_reach_memory_or_model(self):
        async with self.coordinator.hold("p", "s", actor_id="owner") as token:
            item = await self.reserve()
            # Simulate a lost/unprotected old owner before the safe boundary.
            self.coordinator.offer_steer(profile_user_id="p", session_id="s", actor_id="owner",
                content="stale", source_id="stale", receipt_item_id=item.item_id,
                receipt_claim_token=item.claim_token)
            self.clock.value += 2
            replacement = self.store.claim_next("p\0s", worker_id="replacement")["item"]
            raw, applied, failed, settled = self.consume(self.coordinator.drain(token)["steers"])
            self.assertEqual((raw, applied, failed), ([], [], ["stale"]))
            self.assertEqual(self.consumer.appended, [])
            self.assertEqual(settled["committed"], 0)
            self.assertEqual(self.store.get(item.item_id).claim_token, replacement.claim_token)
            self.store.commit(replacement.item_id, claim_token=replacement.claim_token)

    async def test_rejected_offer_has_no_keeper_and_requeues_normally(self):
        async with self.coordinator.hold("p", "s", actor_id="owner"):
            item = await self.reserve()
            self.assertEqual(self.offer(item, actor="other")["status"], "busy_other_actor")
            self.assertEqual(self.queue._steer_leases, {})
            await self.queue.requeue_claim(item.item_id, claim_token=item.claim_token, error="not_accepted")
        self.assertEqual((await self.queue.close(timeout=2))["status"], "stopped")

    async def test_desktop_route_hands_lease_to_real_turn_after_http_returns(self):
        from types import SimpleNamespace
        from fastapi import FastAPI
        from httpx import AsyncClient, ASGITransport
        from companion_v01.routes.think import build_think_router
        from tests.test_backend_route_modules import FakeGuard, FakeRuntimeMetrics

        app = FastAPI()
        app.include_router(build_think_router(engine=SimpleNamespace(), public_guard=FakeGuard(),
            runtime_metrics=FakeRuntimeMetrics(), log_event=lambda *_args, **_kwargs: None,
            turn_coordinator=self.coordinator, session_work_queue=self.queue))
        async with self.coordinator.hold("p", "s", actor_id="desktop:owner", channel="desktop_pet") as token:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                response = await client.post("/think/steer", json={"user_id": "s", "real_user_id": "p",
                    "actor_stable_id": "desktop:owner", "source_message_id": "http-steer",
                    "message": "extra input"})
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["status"], "accepted")
            self.assertEqual(len(self.queue._steer_leases), 1)
            steers = self.coordinator.drain(token)["steers"]
            item = self.store.get(steers[0].receipt_item_id)
            with self.assertRaisesRegex(ValueError, "session_steer_already_owned"):
                self.offer(item, actor="desktop:owner")
            raw, applied, failed, settled = self.consume(steers)
            self.assertEqual((len(raw), len(applied), len(failed), settled["committed"]), (1, 1, 0, 1))
        self.assertEqual(self.queue._steer_leases, {})

    async def test_shutdown_waits_for_live_owner_and_cancel_releases_pending(self):
        admitted = asyncio.Event()
        item = await self.reserve()

        async def turn():
            async with self.coordinator.hold("p", "s", actor_id="owner"):
                self.assertTrue(self.offer(item)["ok"])
                admitted.set()
                await asyncio.Event().wait()

        owner = asyncio.create_task(turn())
        await admitted.wait()
        self.assertFalse(self.queue.is_idle_for_restart())
        self.assertEqual((await self.queue.close(timeout=0.02))["status"], "degraded")
        owner.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await owner
        self.assertEqual(self.store.get(item.item_id).status, "queued")
        self.assertEqual(self.queue._steer_leases, {})
        self.assertEqual((await self.queue.close(timeout=2))["status"], "stopped")

    async def test_drained_started_input_is_unknown_not_replayed_after_exception(self):
        item = await self.reserve()
        self.consumer.append_error = RuntimeError("append interrupted")
        with self.assertRaisesRegex(RuntimeError, "append interrupted"):
            async with self.coordinator.hold("p", "s", actor_id="owner") as token:
                self.offer(item)
                self.consume(self.coordinator.drain(token)["steers"])
        stored = self.store.get(item.item_id)
        self.assertEqual((stored.status, stored.last_error), ("failed", "session_turn_outcome_unknown"))
        self.assertEqual(self.queue._steer_leases, {})
        self.assertEqual(self.handled, [])

    async def test_append_rejection_settles_failed_and_keeper_retires(self):
        item = await self.reserve()
        self.consumer.append_ok = False
        async with self.coordinator.hold("p", "s", actor_id="owner") as token:
            self.offer(item)
            _raw, applied, failed, settled = self.consume(self.coordinator.drain(token)["steers"])
            self.assertEqual(applied, [])
            self.assertEqual(len(failed), 1)
            self.assertEqual(settled["failed"], 1)
        self.assertEqual(self.store.get(item.item_id).status, "failed")
        self.assertEqual(self.queue._steer_leases, {})

    async def test_renewal_failure_fences_consumption_and_stops_only_owner(self):
        item = await self.reserve()
        errors = asyncio.Event()
        self.queue.bind_error_listener(lambda *_args: errors.set())
        async with self.coordinator.hold("p", "s", actor_id="owner") as token:
            with patch.object(self.store, "renew_claims", side_effect=RuntimeError("database unavailable")):
                self.offer(item)
                await asyncio.wait_for(errors.wait(), 2)
                self.assertTrue(self.coordinator.stop_requested(token))
                raw, applied, _failed, _settled = self.consume(self.coordinator.drain(token)["steers"])
                self.assertEqual((raw, applied), ([], []))
        self.assertEqual(self.store.get(item.item_id).last_error, "session_claim_lease_lost")
        async with self.coordinator.hold("p", "s", actor_id="owner") as successor:
            self.assertFalse(self.coordinator.stop_requested(successor))
        self.assertEqual(self.queue._steer_leases, {})
