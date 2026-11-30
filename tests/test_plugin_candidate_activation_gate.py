"""Real builder/publication chain with inert, observable worker endpoints."""
import asyncio
import tempfile
import threading
import unittest
from pathlib import Path

from capcore import InvocationContext
from companion_v01.instances.profiles import PluginSelection
from companion_v01.plugins.generations.candidate import PluginGenerationCandidateBuilder
from companion_v01.plugins.installation.contracts import PluginGenerationSource
from companion_v01.plugins.process.contracts import PluginGenerationError
from companion_v01.plugins.runtime import PluginGenerationRuntime
from tests.test_plugin_active_generation import FakeGeneration
from tests.test_plugin_generation_candidate import _Resolver


class Worker(FakeGeneration):
    def __init__(self, *, plugin_id, site_dir, value, log, **kwargs):
        super().__init__(plugin_id, plugin_id + ".run", value, running=False)
        self.site_dir = site_dir
        self.log = log
        self.activations = 0
        self.reserved = False
        self.activation_entered = None
        self.activation_release = None
        self.activation_failure = False
        self.contributions = {}

    def bind_events_provider(self, provider):
        self.events_provider = provider

    def prepare(self):
        self.running = True
        self.log.append((self.value, "prepare"))
        return {"ok": True, "status": "prepared"}

    def activate(self):
        self.activations += 1
        self.log.append((self.value, "health"))
        if self.activation_entered:
            self.activation_entered.set()
            if not self.activation_release.wait(5):
                raise AssertionError("activation gate test timed out")
        if self.activation_failure:
            raise PluginGenerationError("test_health_failed")
        self.log.append((self.value, "start-background"))
        return {"ok": True, "status": "active"}

    def reserve_update(self):
        if self.reserved:
            return False
        self.reserved = True
        return True

    def release_update(self):
        self.reserved = False

    def public_status_snapshot(self):
        result = super().public_status_snapshot()
        result["contribution_snapshot"].update(self.contributions)
        return result


class CandidateActivationGateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.created = []
        self.log = []
        self.configure = lambda worker: None
        self.ids = ("example.gated",)
        self.runtime = None

    def make_runtime(self):
        def factory(**kwargs):
            worker = Worker(**kwargs, value=str(len(self.created)), log=self.log)
            self.configure(worker)
            self.created.append(worker)
            return worker
        builder = PluginGenerationCandidateBuilder(
            source_resolver=_Resolver({key: PluginGenerationSource(key, self.root) for key in self.ids}),
            project_root=self.root, work_root=self.root / "workers", process_factory=factory)
        self.runtime = PluginGenerationRuntime(tuple(PluginSelection(key, True) for key in self.ids),
                                               candidate_builder=builder)
        return self.runtime

    async def asyncTearDown(self):
        for worker in self.created:
            if worker.activation_release:
                worker.activation_release.set()
            if worker.release:
                worker.release.set()
        if self.runtime:
            await self.runtime.stop()

    async def test_busy_prepares_but_never_health_checks_or_starts_background(self):
        runtime = self.make_runtime()
        self.assertTrue((await runtime.start())["published"])
        old = self.created[0]
        old.started, old.release = asyncio.Event(), asyncio.Event()
        call = asyncio.create_task(runtime.invoke(self.ids[0] + ".run", {}, context=InvocationContext()))
        try:
            await asyncio.wait_for(old.started.wait(), 2)
            result = await runtime.restart()
            rejected = self.created[1]
            self.assertEqual(result["status"], "busy")
            self.assertEqual(result["cleanup_status"], "completed")
            self.assertEqual(rejected.activations, 0)
            self.assertEqual(rejected.stop_count, 1)
            self.assertEqual(old.activations, 1)
            self.assertEqual(old.stop_count, 0)
            self.assertNotIn((rejected.value, "start-background"), self.log)
        finally:
            old.release.set()
            await call
        self.assertTrue((await runtime.restart())["published"])
        self.assertEqual(self.created[2].activations, 1)
        result = await runtime.invoke(self.ids[0] + ".run", {}, context=InvocationContext())
        self.assertEqual(result.content, {"generation": "2"})

    async def test_callback_busy_rejects_before_activation(self):
        runtime = self.make_runtime()
        await runtime.start()
        self.created[0].reserved = True
        result = await runtime.restart()
        self.assertFalse(result["published"])
        self.assertEqual(self.created[1].activations, 0)
        self.created[0].reserved = False

    async def test_failed_health_rolls_back_old_grant_and_reservation(self):
        runtime = self.make_runtime()
        await runtime.start()
        binding = runtime._active.capture_capability_bindings()[self.ids[0] + ".run"]
        self.configure = lambda worker: setattr(worker, "activation_failure", True)
        result = await runtime.restart()
        self.assertFalse(result["published"])
        self.assertEqual(result["reason"], "test_health_failed")
        self.assertEqual(result["plugin_id"], self.ids[0])
        self.assertEqual(result["cleanup_status"], "completed")
        self.assertEqual(runtime.status_snapshot()["generation"], 1)
        self.assertFalse(self.created[0].reserved)
        self.assertEqual(self.created[1].stop_count, 1)
        self.assertTrue(binding.is_live(self.ids[0] + ".run"))
        self.assertEqual((await binding.invoke(self.ids[0] + ".run", {}, InvocationContext())).content,
                         {"generation": "0"})

    async def test_activation_window_rejects_calls_without_revoking_completed_output(self):
        runtime = self.make_runtime()
        await runtime.start()
        binding = runtime._active.capture_capability_bindings()[self.ids[0] + ".run"]
        entered, release = threading.Event(), threading.Event()
        def configure(worker):
            worker.activation_entered, worker.activation_release = entered, release
        self.configure = configure
        updating = asyncio.create_task(runtime.restart())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            self.assertEqual(runtime._active.state, "updating")
            self.assertEqual(runtime.state, "updating")
            self.assertEqual(runtime.status_snapshot()["status"], "updating")
            self.assertEqual(runtime.status_snapshot()["reason"], "plugin_update_in_progress")
            self.assertTrue(binding.delivery_allowed())
            result = await binding.invoke(self.ids[0] + ".run", {}, InvocationContext())
            self.assertEqual(result.reason, "plugin_update_in_progress")
            result = await runtime.invoke(self.ids[0] + ".run", {}, context=InvocationContext())
            self.assertEqual(result.reason, "plugin_update_in_progress")
        finally:
            release.set()
            result = await updating
        self.assertTrue(result["published"])

    async def test_dependency_order_survives_sorted_snapshot_index(self):
        self.ids = ("example.a-consumer", "example.z-provider")
        def configure(worker):
            if worker.plugin_id.endswith("provider"):
                worker.contributions = {"services": [{"service_id": "test.service", "version": 1}]}
            else:
                worker.contributions = {"requires_services": [{"service_id": "test.service", "version": 1}]}
        self.configure = configure
        self.assertTrue((await self.make_runtime().start())["published"])
        self.assertEqual([value for value, phase in self.log if phase == "start-background"], ["1", "0"])

    async def test_partial_activation_failure_stops_every_candidate_and_keeps_old_set(self):
        self.ids = ("example.a", "example.b")
        runtime = self.make_runtime()
        self.assertTrue((await runtime.start())["published"])
        self.configure = lambda worker: setattr(worker, "activation_failure", worker.plugin_id == "example.b")
        result = await runtime.restart()
        self.assertFalse(result["published"])
        self.assertEqual(result["reason"], "test_health_failed")
        self.assertEqual([worker.stop_count for worker in self.created], [0, 0, 1, 1])
        self.assertIn(("2", "start-background"), self.log)
        self.assertNotIn(("3", "start-background"), self.log)
        self.assertEqual(runtime.status_snapshot()["generation"], 1)

    async def test_failed_activation_reports_failed_cleanup_not_false_success(self):
        runtime = self.make_runtime()
        self.assertTrue((await runtime.start())["published"])
        def configure(worker):
            worker.activation_failure = True
            worker.stop_result = {"ok": False, "reason": "test_stop_failed"}
        self.configure = configure
        result = await runtime.restart()
        self.assertFalse(result["published"])
        self.assertEqual(result["reason"], "test_health_failed")
        self.assertEqual(result["cleanup_status"], "failed")
        self.assertTrue(result["cleanup_failures"])

    async def test_cancel_during_activation_finishes_publication_before_returning_cancelled(self):
        runtime = self.make_runtime()
        self.assertTrue((await runtime.start())["published"])
        entered, release = threading.Event(), threading.Event()
        def configure(worker):
            worker.activation_entered, worker.activation_release = entered, release
        self.configure = configure
        updating = asyncio.create_task(runtime.restart())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 3))
            updating.cancel()
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await updating
        self.assertEqual(runtime._active.state, "active")
        self.assertEqual(runtime.status_snapshot()["generation"], 2)
        self.assertEqual(self.created[0].stop_count, 1)
        self.assertEqual(self.created[1].stop_count, 0)


class TemporaryWorkerActivationGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_busy_rejection_leaves_health_and_job_markers_unchanged(self):
        from tests.test_plugin_service_dependencies import ROOT, Resolver, write_plugin

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_plugin(root, "example.gated-provider", service="statistics")
            builder = PluginGenerationCandidateBuilder(source_resolver=Resolver((source,)),
                project_root=ROOT, work_root=root / "workers")
            runtime = PluginGenerationRuntime((PluginSelection(source.plugin_id, True),), candidate_builder=builder)
            try:
                self.assertTrue((await runtime.start())["published"])
                marker = root / source.plugin_id
                self.assertEqual((marker / "health").read_text(), "checked\n")
                self.assertEqual((marker / "jobs").read_text(), "started\n")
                with runtime.service_scope():
                    result = await runtime.restart()
                self.assertEqual(result["status"], "busy")
                self.assertEqual(result["cleanup_status"], "completed")
                self.assertEqual((marker / "health").read_text(), "checked\n")
                self.assertEqual((marker / "jobs").read_text(), "started\n")
                self.assertTrue((await runtime.restart())["published"])
                self.assertEqual((marker / "health").read_text(), "checked\nchecked\n")
                self.assertEqual((marker / "jobs").read_text(), "started\nstarted\n")
            finally:
                await runtime.stop()
