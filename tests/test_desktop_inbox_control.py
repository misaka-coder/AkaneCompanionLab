from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest

from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue


class DesktopInboxControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 100.0
        self.store = SessionInboxStore(Path(self.temp.name) / "inbox.db", clock=lambda: self.now)
        self.scope = dict(profile_user_id="master", session_id="physical-session", character_pack_id="cecilia")

    def enqueue(self, *, profile="master", session="physical-session", character="cecilia",
                source="desktop_workbench", key="memory-alias\0shared", available_at=None):
        result = self.store.enqueue(session_key=key, profile_user_id=profile, session_id=session,
            kind="turn", source=source, payload={"turn_payload": {
                "real_user_id": profile, "user_id": session, "character_pack_id": character}},
            available_at=available_at)
        self.assertTrue(result["ok"])
        return self.store.get(result["item_id"])

    def cancel(self, item, **scope):
        return self.store.cancel_queued_desktop_input(item.item_id, **(scope or self.scope),
            expected_status=item.status, expected_attempts=item.attempts, expected_revision=item.revision)

    def test_pending_scope_is_physical_and_source_character_exact(self):
        first = self.enqueue()
        original_desktop = self.enqueue(source="desktop_pet")
        hidden = [self.enqueue(profile="other"), self.enqueue(session="other"),
                  self.enqueue(character="other"), self.enqueue(source="qq")]
        self.assertEqual([item.item_id for item in self.store.list_desktop_inputs(**self.scope)],
                         [first.item_id, original_desktop.item_id])
        for item in hidden:
            self.assertIsNone(self.store.get_desktop_input(item.item_id, **self.scope))
            self.assertEqual(self.cancel(item)["status"], "not_found")
            self.assertEqual(self.store.get(item.item_id).status, "queued")
        narrowed = self.store.list_desktop_inputs(**self.scope, sources=("desktop_workbench",))
        self.assertEqual([item.item_id for item in narrowed], [first.item_id])

    def test_invalid_scope_or_source_cannot_broaden_query(self):
        for field, value in (("profile_user_id", ""), ("session_id", "bad\0scope"),
                             ("character_pack_id", None)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.store.list_desktop_inputs(**{**self.scope, field: value})
        for sources in ((), ("qq",), "desktop_workbench", ("desktop_pet", "qq")):
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                self.store.list_desktop_inputs(**self.scope, sources=sources)

    def test_cancel_is_single_item_and_terminal_fact_survives_reopen(self):
        first, successor = self.enqueue(), self.enqueue()
        cancelled = self.cancel(first)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["item"].last_error, "user_stop")
        self.assertEqual(self.store.get(successor.item_id).status, "queued")
        self.assertEqual(self.cancel(first)["status"], "stale")
        reopened = SessionInboxStore(self.store.database_path)
        self.assertEqual(reopened.get_desktop_input(first.item_id, **self.scope).status, "cancelled")
        self.assertEqual([item.item_id for item in reopened.list_desktop_inputs(**self.scope)], [successor.item_id])

    def test_cooldown_expiry_is_not_release_and_query_does_not_increment_attempts(self):
        first = self.enqueue()
        claim = self.store.claim_next(first.session_key, worker_id="worker")
        self.store.settle_claims(claim["items"], status="queued", error="service_cooldown", retry_delay_seconds=10)
        before = self.store.get(first.item_id)
        self.now = 111.0
        read = self.store.list_desktop_inputs(**self.scope)[0]
        self.assertEqual((read.status, read.last_error, read.processing_started_at), ("queued", "service_cooldown", 0))
        self.assertEqual(read.attempts, 1)
        self.assertEqual(read.revision, before.revision)
        self.assertTrue(self.cancel(read)["ok"])

    def test_claim_winning_after_snapshot_rejects_cancel_without_touching_successor(self):
        first, successor = self.enqueue(), self.enqueue()
        claim = self.store.claim_next(first.session_key, worker_id="worker")
        self.assertEqual(self.cancel(first)["status"], "stale")
        self.assertEqual(self.store.get(first.item_id).status, "claimed")
        self.assertEqual(self.store.get(successor.item_id).status, "queued")
        self.assertTrue(self.store.commit(first.item_id, claim_token=claim["claim_token"])["ok"])

    def test_claim_and_exact_cancel_are_transactionally_exclusive(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            for _ in range(12):
                item = self.enqueue(key=f"race\0{_}")
                barrier = threading.Barrier(2)

                def claim():
                    barrier.wait()
                    return self.store.claim_next(item.session_key, worker_id="worker")

                def cancel():
                    barrier.wait()
                    return self.cancel(item)

                claimed, stopped = pool.submit(claim), pool.submit(cancel)
                claim_result, stop_result = claimed.result(timeout=10), stopped.result(timeout=10)
                self.assertNotEqual(claim_result["ok"], stop_result["ok"])
                current = self.store.get(item.item_id)
                self.assertEqual(current.status, "claimed" if claim_result["ok"] else "cancelled")
                self.assertEqual(current.attempts, 1 if claim_result["ok"] else 0)

    def test_revision_tracks_existing_fields_even_with_fixed_clock(self):
        item = self.enqueue()
        with self.store._connect() as connection:
            connection.execute("UPDATE session_inbox_items SET last_error='service_cooldown' WHERE item_id=?", (item.item_id,))
        changed = self.store.get(item.item_id)
        self.assertEqual(changed.updated_at, item.updated_at)
        self.assertNotEqual(changed.revision, item.revision)
        self.assertEqual(self.cancel(item)["status"], "stale")
        self.assertEqual(self.cancel(replace(changed, attempts=9))["status"], "stale")
        self.assertTrue(self.cancel(changed)["ok"])

    def test_invalid_expectations_do_not_mutate(self):
        item = self.enqueue()
        for expected in ({"expected_status": "claimed"}, {"expected_attempts": True},
                         {"expected_attempts": -1}, {"expected_revision": ""}):
            result = self.store.cancel_queued_desktop_input(item.item_id, **self.scope, **{
                "expected_status": item.status, "expected_attempts": item.attempts,
                "expected_revision": item.revision, **expected})
            self.assertEqual(result["status"], "invalid")
            self.assertEqual(self.store.get(item.item_id).status, "queued")

    def test_single_item_cancel_preserves_frozen_batch_and_processing_fence(self):
        first, second = self.enqueue(), self.enqueue()
        batch = self.store.claim_next(first.session_key, worker_id="worker", batch_key=lambda item: "same")
        self.assertEqual(len(batch["items"]), 2)
        self.store.settle_claims(batch["items"], status="queued", error="service_cooldown")
        for item in (first, second):
            self.assertEqual(self.cancel(self.store.get(item.item_id))["status"], "blocked")
            self.assertEqual(self.store.get(item.item_id).status, "queued")
        unbatched = self.enqueue(key="another\0session")
        with self.store._connect() as connection:
            connection.execute("UPDATE session_inbox_items SET processing_started_at=100 WHERE item_id=?", (unbatched.item_id,))
        self.assertEqual(self.cancel(self.store.get(unbatched.item_id))["status"], "blocked")

    def test_active_mapping_is_private_exact_claim_and_retires_without_successor_fallback(self):
        queue = DurableSessionWorkQueue(self.store)
        first, second = self.enqueue(), self.enqueue()
        old = self.store.claim_next(first.session_key, worker_id="worker")["item"]
        self.assertEqual(queue.active_turn_token(old), "")  # Claimed preflight gap.
        with queue.active_turn([old], "private-old-token"):
            self.assertEqual(queue.active_turn_token(old), "private-old-token")
            self.assertEqual(queue.active_turn_token(replace(old, claim_token="wrong")), "")
            self.store.settle_claims([old], status="queued", error="service_cooldown")
            retry = self.store.claim_next(first.session_key, worker_id="worker")["item"]
            self.assertEqual(queue.active_turn_token(retry), "")
            with queue.active_turn([retry], "private-retry-token"):
                self.assertEqual(queue.active_turn_token(retry), "private-retry-token")
                self.store.commit(first.item_id, claim_token=retry.claim_token)
            successor = self.store.claim_next(second.session_key, worker_id="worker")["item"]
            with queue.active_turn([successor], "private-successor-token"):
                self.assertEqual(queue.active_turn_token(old), "private-old-token")
                self.assertEqual(queue.active_turn_token(self.store.get(first.item_id)), "")
                self.assertEqual(queue.active_turn_token(successor), "private-successor-token")
        self.assertEqual(queue.active_turn_token(old), "")
        self.assertEqual(queue._active_turn_tokens, {})

    def test_active_mapping_cleanup_on_failure_and_duplicate_rejected(self):
        queue = DurableSessionWorkQueue(self.store)
        item = self.enqueue()
        with self.assertRaises(ValueError):
            with queue.active_turn([item], "token"):
                pass
        claimed = self.store.claim_next(item.session_key, worker_id="worker")["item"]
        with self.assertRaises(RuntimeError):
            with queue.active_turn([claimed], "token"):
                with self.assertRaises(ValueError):
                    with queue.active_turn([claimed], "other-token"):
                        pass
                raise RuntimeError("handler failed")
        self.assertEqual(queue.active_turn_token(claimed), "")


class DesktopInboxQueueControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelling_last_deferred_input_wakes_and_retires_real_worker(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SessionInboxStore(Path(temp) / "inbox.db")
            queue = DurableSessionWorkQueue(store)
            scope = dict(profile_user_id="master", session_id="physical-session", character_pack_id="cecilia")
            result = await queue.enqueue(session_key="memory\0alias", profile_user_id="master",
                session_id="physical-session", kind="turn", source="desktop_workbench",
                payload={"turn_payload": {"character_pack_id": "cecilia"}},
                available_at=store._clock() + 3600)
            item = await queue.get_desktop_input(result["item_id"], **scope)
            worker = queue._workers[item.session_key]
            try:
                await asyncio.sleep(.05)
                self.assertFalse(worker.done())
                self.assertTrue((await queue.cancel_queued_desktop_input(item.item_id, **scope,
                    expected_status=item.status, expected_attempts=item.attempts,
                    expected_revision=item.revision))["ok"])
                await asyncio.wait_for(asyncio.shield(worker), timeout=1)
                self.assertFalse(queue.has_work(item.session_key))
                self.assertNotIn(item.session_key, queue._workers)
            finally:
                if not worker.done():
                    worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def test_async_facade_uses_original_store_and_wakes_successor(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SessionInboxStore(Path(temp) / "inbox.db")
            scope = dict(profile_user_id="master", session_id="physical-session", character_pack_id="cecilia")
            queue = DurableSessionWorkQueue(store)
            seen = []

            async def handler(key, items):
                seen.extend(item.item_id for item in items)

            queue.register_handler("desktop_workbench", handler)
            fields = dict(session_key="memory\0alias", profile_user_id="master", session_id="physical-session",
                kind="turn", source="desktop_workbench", payload={"turn_payload": {"character_pack_id": "cecilia"}})
            first = await queue.enqueue(**fields, schedule=False)
            second = await queue.enqueue(**fields, schedule=False)
            item = await queue.get_desktop_input(first["item_id"], **scope)
            result = await queue.cancel_queued_desktop_input(item.item_id, **scope,
                expected_status=item.status, expected_attempts=item.attempts, expected_revision=item.revision)
            self.assertTrue(result["ok"])
            for _ in range(100):
                if store.get(second["item_id"]).status == "committed":
                    break
                await asyncio.sleep(.01)
            self.assertEqual(seen, [second["item_id"]])
            self.assertEqual(store.get(second["item_id"]).status, "committed")
            worker = queue._workers.get(item.session_key)
            if worker is not None:
                await asyncio.wait_for(asyncio.shield(worker), timeout=1)
            self.assertEqual(await queue.list_desktop_inputs(**scope), [])
            self.assertEqual((await queue.get_desktop_input(item.item_id, **scope)).status, "cancelled")
            self.assertFalse(queue._store_tasks)
