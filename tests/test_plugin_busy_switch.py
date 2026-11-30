"""Busy publication: real use, callback gate, current contracts and management."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock
import unittest

from capcore import InvocationContext
from companion_v01.instances.profiles import PluginSelection
from companion_v01.plugins.generations.runtime import ActivePluginGeneration
from companion_v01.plugins.generations.snapshot import PluginGenerationSnapshot
from companion_v01.plugins.runtime import PluginGenerationRuntime
from tests.test_plugin_active_generation import FakeGeneration
from tests.test_plugin_generation_runtime import _Builder
from tests import test_plugin_callback_boundaries as callback_fixture
from tests.test_plugin_callback_boundaries import _request, CONTEXT, PLUGIN_ID


class BusyPublicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_busy_candidate_is_disposed_without_changing_current_selection(self):
        entered, release = asyncio.Event(), asyncio.Event()
        old = FakeGeneration("example.busy", "example.busy.run", "old", started=entered, release=release)
        discarded = FakeGeneration(old.plugin_id, "example.busy.run", "discarded")
        new = FakeGeneration(old.plugin_id, "example.busy.run", "new")
        selections = (PluginSelection(old.plugin_id, True),)
        runtime = PluginGenerationRuntime(selections, candidate_builder=_Builder([old, discarded, new]))
        await runtime.start()
        call = asyncio.create_task(runtime.invoke("example.busy.run", {}, context=InvocationContext()))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            busy = await runtime.restart()
            self.assertEqual(busy["status"], "busy")
            self.assertFalse(busy["published"])
            self.assertEqual(busy["cleanup_status"], "completed")
            self.assertEqual((old.stop_count, discarded.stop_count), (0, 1))
            self.assertEqual(runtime.selections, selections)
            self.assertEqual(runtime.status_snapshot()["generation"], 1)
            release.set()
            self.assertEqual((await call).content, {"generation": "old"})
            self.assertTrue((await runtime.restart())["published"])
            self.assertEqual(old.stop_count, 1)
        finally:
            release.set()
            await asyncio.gather(call, return_exceptions=True)
            await runtime.stop()

    async def test_callback_reservation_is_released_if_later_worker_is_busy(self):
        first = FakeGeneration("example.a", "example.a.run", "old")
        second = FakeGeneration("example.b", "example.b.run", "old")
        reserved = []
        first.reserve_update = lambda: reserved.append(True) or True
        first.release_update = lambda: reserved.pop()
        second.reserve_update = lambda: False
        selections = tuple(PluginSelection(p.plugin_id, True) for p in (first, second))
        runtime = ActivePluginGeneration()
        await runtime.publish(PluginGenerationSnapshot(selections, (first, second)))
        candidate = PluginGenerationSnapshot(selections, (
            FakeGeneration(first.plugin_id, "example.a.run", "new"),
            FakeGeneration(second.plugin_id, "example.b.run", "new")))
        try:
            blocked = await runtime.publish(candidate)
            self.assertEqual(blocked["status"], "busy")
            self.assertEqual(blocked["busy_plugins"], [second.plugin_id])
            self.assertEqual(reserved, [])
            self.assertEqual((await runtime.invoke("example.a.run", {}, context=InvocationContext())).content,
                             {"generation": "old"})
        finally:
            await runtime.discard_candidate(candidate)
            await runtime.stop()

    async def test_call_arriving_during_switch_runs_only_current_worker(self):
        import threading
        attempted = threading.Event()
        calls = []
        old = FakeGeneration("example.race", "example.race.run", "old")
        runtime = ActivePluginGeneration()
        selections = (PluginSelection(old.plugin_id, True),)
        await runtime.publish(PluginGenerationSnapshot(selections, (old,)))
        def invoke_from_thread():
            attempted.set()
            calls.append(asyncio.run(runtime.invoke("example.race.run", {}, context=InvocationContext())))
        worker = threading.Thread(target=invoke_from_thread)
        class Preparing(FakeGeneration):
            def begin_service_invocation(self):
                worker.start()
                if not attempted.wait(2):
                    raise RuntimeError("test_thread_not_started")
            async def end_service_invocation(self):
                pass
        new = Preparing(old.plugin_id, "example.race.run", "new")
        try:
            switched = await runtime.publish(PluginGenerationSnapshot(selections, (new,)))
            await asyncio.to_thread(worker.join, 3)
            self.assertFalse(worker.is_alive())
            self.assertTrue(switched["ok"])
            self.assertEqual([result.content for result in calls], [{"generation": "new"}])
            self.assertEqual(old.stop_count, 1)
        finally:
            await asyncio.to_thread(worker.join, 3)
            await runtime.stop()

    async def test_old_arguments_are_rejected_before_current_worker_execution(self):
        old = FakeGeneration("example.contract", "example.contract.run", "old")
        new = FakeGeneration(old.plugin_id, "example.contract.run", "new")
        descriptor = new.capability_descriptors["example.contract.run"]
        new.capability_descriptors = MappingProxyType({descriptor.id: replace(descriptor,
            input_schema={"type": "object", "properties": {"required_now": {"type": "string"}},
                          "required": ["required_now"], "additionalProperties": False})})
        new.invoke = AsyncMock(wraps=new.invoke)
        selections = (PluginSelection(old.plugin_id, True),)
        runtime = ActivePluginGeneration()
        await runtime.publish(PluginGenerationSnapshot(selections, (old,)))
        stale = runtime.capture_capability_bindings()[descriptor.id]
        try:
            self.assertTrue((await runtime.publish(PluginGenerationSnapshot(selections, (new,))))["ok"])
            rejected = await stale.invoke(descriptor.id, {}, InvocationContext())
            self.assertEqual(rejected.reason, "plugin_contract_changed")
            new.invoke.assert_not_awaited()
            accepted = await runtime.invoke(descriptor.id, {"required_now": "value"}, context=InvocationContext())
            self.assertEqual(accepted.content, {"generation": "new"})
        finally:
            await runtime.stop()


class BusyCallbackTests(unittest.IsolatedAsyncioTestCase):
    router = callback_fixture.CallbackBoundaryTests.router

    async def test_reserved_update_rejects_callback_and_rollback_restores_entry(self):
        output = []
        router = self.router(output)
        provider = SimpleNamespace(invoke=AsyncMock())
        router.bind_capability_provider(provider)
        router.begin_invocation("request", plugin_id=PLUGIN_ID, context=CONTEXT,
                                permissions=("capability.invoke",))
        self.assertTrue(router.reserve_update())
        router.dispatch(_request())
        self.assertEqual(output[-1]["reason"], "plugin_update_in_progress")
        provider.invoke.assert_not_awaited()
        self.assertFalse(router._capability_callbacks)
        router.release_update()
        router.dispatch(_request(callback_id="b" * 32))
        async with asyncio.timeout(2):
            while not provider.invoke.await_count or router._futures:
                await asyncio.sleep(0.01)
        self.assertTrue(router.reserve_update())
        router.release_update()
        await router.finish_invocation("request")

    async def test_cancelled_future_does_not_hide_running_notification(self):
        entered, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        router = self.router()
        async def send(intent):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelling.set()
                await release.wait()
            from akane_plugin import NotificationResult
            return NotificationResult(ok=False, status="unknown", reason="test_unknown")
        router.bind_notification_port(SimpleNamespace(send=send))
        callback_id = "c" * 32
        router._schedule(callback_id, router._deliver_notification(callback_id, None),
                         loop=asyncio.get_running_loop(), unavailable_reason="test")
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertFalse(router.reserve_update())
            router.cancel(_request(callback_id=callback_id))
            await asyncio.wait_for(cancelling.wait(), 2)
            self.assertFalse(router.reserve_update())
            release.set()
            async with asyncio.timeout(2):
                while router._host_calls:
                    await asyncio.sleep(0.01)
            self.assertTrue(router.reserve_update())
            router.release_update()
        finally:
            release.set()
