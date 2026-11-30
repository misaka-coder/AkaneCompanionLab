"""E real MemCore executor/SQLite/captured request + original Host due port."""
import asyncio
from dataclasses import replace
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from companion_v01.jobs.due import HostLoopDuePort
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.cooldown import RouteCooldownCoordinator, RouteScope, pending_route_failure
from tests import test_memcore_chat_prefix as fixtures
from tests.test_model_retry_budget import Clock, sdk, summary_stream_response


class MemcoreDueMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    scope = fixtures.PrefixManagerTests.scope
    context = fixtures.PrefixManagerTests.context

    async def asyncSetUp(self):
        if "forget" in self._testMethodName:
            self.scope = {"profile_user_id": "subagent_due_fixture", "session_id": "subagent_due_fixture", "character_pack_id": ""}
        fixtures.PrefixManagerTests.setUp(self)
        self.clock = Clock()
        self.coordinator = RouteCooldownCoordinator(clock=self.clock, wall_clock=time.time, jitter=lambda: 0.)
        self.llm.route_coordinator = self.coordinator
        self.llm._route_scope = RouteScope()
        self.llm.memcore_summary = None
        self.llm.settings = replace(self.llm.settings, llm_auto_compact_token_limit=0)
        self.requests = []
        self.status = 503
        self.response_headers = {}
        def respond(request):
            self.requests.append(request)
            if self.status != 200:
                return httpx.Response(self.status, headers=self.response_headers,
                    json={"error": {"code": "server_error"}}, request=request)
            return summary_stream_response('{"diary_summary":"Verified due maintenance retained source authority."}')
        client = sdk(self, respond)
        self.registration = self.coordinator.register(client, scope=self.llm._route_scope,
            base_url="http://127.0.0.1:1/v1", protocol="openai", credential="fixture")
        self.llm.chat = ModelBundle(client, "test-model")
        del self.llm._create_completion
        self.port = HostLoopDuePort()
        self.port.bind_loop(asyncio.get_running_loop())
        self.addCleanup(self.port.close)
        self.manager.bind_due_port(self.port)
        self.retry_patch = patch("companion_v01.memcore_integration.adapters._wait_before_retry", return_value=True)
        self.retry_patch.start()
        self.addCleanup(self.retry_patch.stop)
        fixtures.seed_closed_history(self)
        fixtures.measure_history_fixture(self)
        self.key = self.manager._compaction_namespace_key(self.system)

    def summaries(self):
        return self.system.store.get_visible_episodic_summaries(namespace=self.system.namespace, limit=20)

    async def until(self, condition, timeout=6):
        end = time.monotonic() + timeout
        while not condition():
            if time.monotonic() >= end:
                self.fail("actual executor/due callback did not reach condition")
            await asyncio.sleep(.01)

    async def first_failure(self):
        receipt = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["status"], "scheduled", receipt)
        await self.until(lambda: self.key in self.manager._compaction_maintenance
                         and self.key not in self.manager._background_compactions)
        self.assertEqual(len(self.requests), 3)
        self.assertIsNotNone(pending_route_failure(self.llm.chat))
        return self.manager._compaction_maintenance[self.key]

    def make_due(self, pending):
        # Advance only the injected service clock. Reschedule the already-real
        # pending work at a short real Host-loop deadline, without a new input,
        # direct summary call or fabricated success outcome.
        self.clock.advance(301)
        with self.manager._lock:
            pending.due = time.monotonic() + .03
            self.manager._compaction_retry_after[self.key].due = pending.due
            self.manager._arm_maintenance_locked(self.key, pending)

    async def test_real_pending_failure_frees_executor_and_due_rechecks_without_new_turn(self):
        pending = await self.first_failure()
        waiting = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(waiting["state"], "waiting_service", waiting)
        self.assertEqual(waiting["actual_attempts"], len(self.requests))
        self.assertTrue(waiting["last_reason"])
        self.assertGreater(waiting["next_attempt_at"], time.time())
        self.assertTrue(waiting["history_preserved"])
        self.assertFalse(waiting["committed"])
        self.assertEqual(self.manager.compaction_recovery_snapshot(**self.scope), waiting)
        self.assertEqual(self.summaries(), [])
        # An unrelated task can use the original pool while maintenance waits.
        marker = self.system.runtime.submit_compaction(lambda: "pool-free")
        self.assertEqual(await asyncio.wrap_future(marker), "pool-free")
        self.status = 200
        self.make_due(pending)
        await self.until(lambda: len(self.requests) == 4 and self.key not in self.manager._background_compactions)
        summaries = self.summaries()
        self.assertEqual(len(summaries), 1)
        self.assertIn("Verified due maintenance", str(summaries))
        self.assertNotIn(self.key, self.manager._compaction_maintenance)
        recovered = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(recovered["state"], "compacted", recovered)
        self.assertTrue(recovered["committed"])
        self.assertGreater(recovered["revision"], waiting["revision"])
        self.assertEqual(recovered["operation_id"], waiting["operation_id"])
        self.assertEqual(recovered["actual_attempts"], 4)
        await asyncio.sleep(.06)
        self.assertEqual(len(self.requests), 4, "expiry added a health check instead of using actual pending work")

    async def _provider_advice_failure(self, seconds, *, synchronous=False):
        self.status = 429
        self.response_headers = {"Retry-After": str(seconds)}
        if synchronous:
            result = await asyncio.to_thread(self.manager.compact_due_sync, provider_profile="openai_chat", **self.scope)
            self.assertEqual(result["stats"]["status"], "failed", result)
        else:
            result = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
            self.assertEqual(result["status"], "scheduled", result)
            await self.until(lambda: len(self.requests) == 1 and self.key not in self.manager._background_compactions)
        self.assertEqual(len(self.requests), 1)
        self.assertIsNone(pending_route_failure(self.llm.chat), "one rejection has not opened the shared route")
        self.assertGreater(self.manager._compaction_retry_after[self.key].due - time.monotonic(), seconds - 5)
        for trigger in (self.manager.compact_due_background, self.manager.compact_due_sync):
            receipt = await asyncio.to_thread(trigger, provider_profile="openai_chat", **self.scope)
            self.assertEqual(receipt["status"], "deferred", receipt)
            self.assertGreaterEqual(receipt["retry_after_seconds"], seconds - 5)
        self.assertEqual(len(self.requests), 1, "another trigger bypassed the provider deadline")

    async def test_provider_retry_after_survives_due_handoff_and_new_triggers(self):
        await self._provider_advice_failure(900)
        pending = self.manager._compaction_maintenance[self.key]
        self.assertEqual(pending.due, self.manager._compaction_retry_after[self.key].due)
        mono, wall = time.monotonic(), time.time()
        self.port.cancel_due(pending.handle)
        # Advance only the maintenance owner's clock; the host callback and
        # original executor still perform their real admission and core work.
        with patch("companion_v01.memcore_integration.compaction.maintenance.time",
                   SimpleNamespace(monotonic=lambda: mono + 61, time=lambda: wall + 61)):
            self.manager._maintenance_due(self.key, pending)
        self.assertNotIn(self.key, self.manager._background_compactions)
        self.assertEqual(len(self.requests), 1)
        self.port.cancel_due(pending.handle)
        self.status = 200
        with patch("companion_v01.memcore_integration.compaction.maintenance.time",
                   SimpleNamespace(monotonic=lambda: mono + 901, time=lambda: wall + 901)):
            self.manager._maintenance_due(self.key, pending)
            await self.until(lambda: len(self.requests) == 2 and self.key not in self.manager._background_compactions)
        snapshot = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertTrue(snapshot["committed"], snapshot)
        self.assertEqual(snapshot["actual_attempts"], 2)

    async def test_provider_delay_beyond_episode_is_not_clipped_by_new_triggers(self):
        await self._provider_advice_failure(3600)
        self.assertNotIn(self.key, self.manager._compaction_maintenance)
        snapshot = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(snapshot["state"], "needs_attention", snapshot)
        self.assertIsNone(snapshot["next_attempt_at"])
        self.assertTrue(snapshot["history_preserved"])

    async def test_synchronous_failure_retains_provider_deadline_for_next_trigger(self):
        await self._provider_advice_failure(900, synchronous=True)
        self.assertNotIn(self.key, self.manager._compaction_maintenance)

    async def _select_new_model_and_compact(self, *, synchronous):
        self.manager.set_compaction_chat_model_override(**self.scope, chat_model_override="after-cooldown-model")
        fixtures.measure_history_fixture(self, bundle=ModelBundle(self.llm.chat.client, "after-cooldown-model"))
        self.status = 200
        trigger = self.manager.compact_due_sync if synchronous else self.manager.compact_due_background
        receipt = await asyncio.to_thread(trigger, provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["status"], "completed" if synchronous else "scheduled", receipt)
        await self.until(lambda: len(self.requests) == 2 and self.key not in self.manager._background_compactions)
        self.assertEqual(json.loads(self.requests[-1].content)["model"], "after-cooldown-model")
        self.assertTrue(self.manager.compaction_recovery_snapshot(**self.scope)["committed"])
        self.assertNotIn(self.key, self.manager._compaction_retry_after)

    async def test_sync_provider_deadline_does_not_block_new_model(self):
        await self._provider_advice_failure(900, synchronous=True)
        # Selecting the same route must not erase its server deadline.
        self.manager.set_compaction_chat_model_override(**self.scope, chat_model_override="")
        receipt = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["status"], "deferred", receipt)
        await self._select_new_model_and_compact(synchronous=True)

    async def test_exhausted_background_episode_does_not_block_new_model(self):
        await self._provider_advice_failure(3600)
        self.assertNotIn(self.key, self.manager._compaction_maintenance)
        await self._select_new_model_and_compact(synchronous=False)

    async def test_late_sync_failure_cannot_cool_down_new_model(self):
        self.status = 429
        self.response_headers = {"Retry-After": "900"}
        respond = self.registration.client._client._transport.handler
        def change_selection_during_request(request):
            self.manager.set_compaction_chat_model_override(**self.scope, chat_model_override="after-cooldown-model")
            return respond(request)
        self.registration.client._client._transport.handler = change_selection_during_request
        receipt = await asyncio.to_thread(self.manager.compact_due_sync, provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["stats"]["status"], "failed", receipt)
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn(self.key, self.manager._compaction_retry_after)
        self.registration.client._client._transport.handler = respond
        await self._select_new_model_and_compact(synchronous=True)

    async def test_disabling_local_cooldown_does_not_drop_provider_deadline(self):
        with patch("config.MEMCORE_COMPACTION_FAILURE_COOLDOWN_SECONDS", 0):
            await self._provider_advice_failure(900)
        self.assertIn(self.key, self.manager._compaction_maintenance)

    async def test_due_worker_rechecks_config_after_waiting_in_original_executor(self):
        pending = await self.first_failure()
        entered, release = threading.Event(), threading.Event()
        def block():
            entered.set()
            release.wait(5)
        blocker = self.system.runtime.submit_compaction(block)
        self.addCleanup(release.set)
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.make_due(pending)
        await self.until(lambda: self.key in self.manager._background_compactions)
        self.manager.set_compaction_chat_model_override(**self.scope, chat_model_override="changed-model")
        release.set()
        await asyncio.wrap_future(blocker)
        await self.until(lambda: self.key not in self.manager._background_compactions)
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn(self.key, self.manager._compaction_maintenance)

    async def test_shutdown_cancels_pending_handle_and_stale_callback_cannot_revive(self):
        pending = await self.first_failure()
        waiting = self.manager.compaction_recovery_snapshot(**self.scope)
        old_handle = pending.handle
        self.manager.request_shutdown()
        self.assertTrue(old_handle.cancelled)
        self.clock.advance(10000)
        self.manager._maintenance_due(self.key, pending)
        await asyncio.sleep(.03)
        self.assertEqual(len(self.requests), 3)
        self.assertFalse(self.manager._compaction_maintenance)
        cancelled = self.manager.compaction_recovery_snapshot(**self.scope)
        self.assertEqual(cancelled["state"], "cancelled", cancelled)
        self.assertGreater(cancelled["revision"], waiting["revision"])
        self.assertIsNone(cancelled["next_attempt_at"])

    async def test_queued_worker_rechecks_episode_after_lane_wait(self):
        pending = await self.first_failure()
        entered, release = threading.Event(), threading.Event()
        def block():
            entered.set()
            release.wait(5)
        blocker = self.system.runtime.submit_compaction(block)
        self.addCleanup(release.set)
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.make_due(pending)
        await self.until(lambda: self.key in self.manager._background_compactions)
        future = self.manager._background_compactions[self.key]
        pending.started_at -= 1801
        release.set()
        await asyncio.wrap_future(blocker)
        result = await asyncio.wrap_future(future)
        self.assertEqual(result["reason"], "maintenance_episode_exhausted")
        self.assertEqual(len(self.requests), 3)
        self.assertNotIn(self.key, self.manager._compaction_maintenance)

    async def test_auth_failure_does_not_arm_automatic_maintenance(self):
        self.status = 401
        receipt = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
        self.assertEqual(receipt["status"], "scheduled")
        await self.until(lambda: self.key not in self.manager._background_compactions)
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn(self.key, self.manager._compaction_maintenance)

    async def test_forget_cancels_actual_queued_worker_and_old_callback_cannot_recreate(self):
        pending = await self.first_failure()
        entered, release = threading.Event(), threading.Event()
        def block():
            entered.set()
            release.wait(5)
        blocker = self.system.runtime.submit_compaction(block)
        self.addCleanup(release.set)
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.make_due(pending)
        await self.until(lambda: self.key in self.manager._background_compactions)
        old_system = self.system
        agent = self.scope["session_id"]
        receipt = self.manager.forget_subagent(agent)
        self.assertTrue(receipt["ok"], receipt)
        self.assertNotIn((agent, agent, ""), self.manager._systems)
        release.set()
        await asyncio.wrap_future(blocker)
        with self.assertRaisesRegex(RuntimeError, "subagent_memory_deleted"):
            self.manager._get_system(**self.scope)
        self.manager._maintenance_due(self.key, pending)
        await asyncio.sleep(.04)
        self.assertNotIn((agent, agent, ""), self.manager._systems)
        self.assertFalse(self.manager._compaction_maintenance)
        self.assertEqual(len(self.requests), 3)

    async def test_close_reopen_same_namespace_keeps_old_due_callback_out_of_new_owner(self):
        from companion_v01.memcore_integration.runtime import MemcoreManager
        pending = await self.first_failure()
        old_manager = self.manager
        old_system = self.system
        entered, release = threading.Event(), threading.Event()
        def block():
            entered.set()
            release.wait(5)
        blocker = self.system.runtime.submit_compaction(block)
        self.addCleanup(release.set)
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        self.make_due(pending)
        await self.until(lambda: self.key in old_manager._background_compactions)
        future = old_manager._background_compactions[self.key]
        old_manager.request_shutdown()
        release.set()
        await asyncio.wrap_future(blocker)
        try:
            await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            pass  # The original shutdown may cancel work before the executor starts it.
        self.assertTrue(old_manager.close())
        fresh = MemcoreManager(backend="memcore", storage_path=old_manager.storage_path,
            visible_scope="conversation", enable_flavor=True, shadow_compare=False,
            llm=self.llm, embedding_provider=None, retrieval_mode="navigation")
        self.addCleanup(fresh.close)
        fresh.bind_due_port(self.port)
        new_system = fresh._get_system(**self.scope)
        self.assertIsNot(old_system, new_system)
        old_manager._maintenance_due(self.key, pending)
        await asyncio.sleep(.04)
        self.assertEqual(len(self.requests), 3)
        self.assertFalse(fresh._compaction_maintenance)


if __name__ == "__main__":
    unittest.main()
