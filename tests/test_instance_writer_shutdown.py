from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi import FastAPI

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.async_task_supervisor import AsyncTaskSupervisor
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.host.registry import BotRegistry
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.routes.backend_restart import build_backend_restart_router
from tests.test_bot_runtime import _runtime


class _Closable:
    def __init__(self) -> None:
        self.closed = False

    def close(self, **_kwargs):
        self.closed = True
        return True


class InstanceWriterShutdownTests(unittest.TestCase):
    def test_background_timeout_keeps_memory_writable_until_a_successful_retry(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._close_lock = threading.RLock()
        engine._closed = False
        engine._close_status = None
        engine.background_tasks = BackgroundTaskRunner()
        engine.memcore_manager = _Closable()
        engine.memcore_manager.request_shutdown = Mock()
        engine.embedding_provider = _Closable()
        entered, release = threading.Event(), threading.Event()
        observed = []

        def writer() -> None:
            entered.set()
            release.wait(timeout=3.0)
            observed.append(engine.memcore_manager.closed)
            observed.append(engine.memcore_manager.request_shutdown.called)

        engine.background_tasks.submit(lane="attachment", name="writer", fn=writer)
        close_background = engine.background_tasks.close
        try:
            self.assertTrue(entered.wait(timeout=1.0))
            with patch.object(engine.background_tasks, "close", side_effect=lambda **_: close_background(timeout=0.01)):
                first = engine.close()
            self.assertEqual(first["failures"], ["background_tasks_timeout"])
            self.assertTrue(first["retryable"])
            self.assertFalse(engine.memcore_manager.closed)
            self.assertFalse(engine.embedding_provider.closed)
            release.set()
            self.assertEqual(engine.close()["status"], "stopped")
            self.assertEqual(observed, [False, False])
            self.assertTrue(engine.memcore_manager.closed)
            self.assertTrue(engine.embedding_provider.closed)
            self.assertEqual(engine.close_status()["status"], "stopped")
        finally:
            release.set()
            engine.background_tasks.close()

    def test_concurrent_close_reports_pending_without_repeating_teardown(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._close_lock = threading.RLock()
        engine._closed = False
        engine._close_status = None
        entered, release = threading.Event(), threading.Event()
        engine.background_tasks = Mock()

        def close_background(**_) -> bool:
            entered.set()
            return release.wait(timeout=3.0)

        engine.background_tasks.close.side_effect = close_background
        closer = threading.Thread(target=engine.close)
        try:
            closer.start()
            self.assertTrue(entered.wait(timeout=1.0))
            pending = engine.close()
            self.assertEqual(pending["reason"], "writer_shutdown_in_progress")
            self.assertTrue(pending["retryable"])
            self.assertEqual(engine.close_status(), pending)
            self.assertEqual(engine.background_tasks.close.call_count, 1)
        finally:
            release.set()
            closer.join(timeout=3.0)
        self.assertEqual(engine.close()["status"], "stopped")
        self.assertEqual(engine.background_tasks.close.call_count, 1)

    def test_engine_close_drains_memory_before_releasing_shared_embeddings(self) -> None:
        calls = []

        class OrderedClose(_Closable):
            def __init__(self, name):
                super().__init__()
                self.name = name

            def close(self, **kwargs):
                calls.append(self.name)
                return super().close(**kwargs)

        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._close_lock = threading.RLock()
        engine._closed = False
        engine._close_status = None
        engine.background_tasks = OrderedClose("background")
        engine.vision_service = OrderedClose("vision")
        engine.memcore_manager = OrderedClose("memory")
        engine.embedding_provider = OrderedClose("embedding")

        result = engine.close()

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(calls, ["background", "vision", "memory", "embedding"])
        self.assertTrue(engine.embedding_provider.closed)
        self.assertEqual(engine.close(), result)
        self.assertEqual(calls, ["background", "vision", "memory", "embedding"])

    def test_retryable_close_errors_do_not_strand_downstream_resources(self) -> None:
        for stage, reason in (
            ("background_tasks", "background_tasks_close_failed"),
            ("vision_service", "vision_service_close_failed"),
            ("memcore_manager", "memcore_close_failed"),
            ("embedding_provider", "embedding_close_failed"),
        ):
            with self.subTest(stage=stage):
                engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
                engine._close_lock = threading.RLock()
                engine._closed = False
                engine._close_status = None
                engine.memcore_manager = _Closable()
                engine.embedding_provider = _Closable()
                failing = Mock()
                failing.close.side_effect = [RuntimeError("transient close failure"), True]
                setattr(engine, stage, failing)
                first = engine.close()
                self.assertEqual(first["failures"], [reason])
                self.assertTrue(first["retryable"])
                if stage in {"background_tasks", "vision_service"}:
                    self.assertFalse(engine.memcore_manager.closed)
                self.assertEqual(engine.close()["status"], "stopped")
                self.assertEqual(failing.close.call_count, 2)
                self.assertEqual(engine.close()["status"], "stopped")
                self.assertEqual(failing.close.call_count, 2)

    def test_failed_client_is_retained_for_retry_without_reclosing_successes(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._close_lock = threading.RLock()
        engine._closed = False
        engine._close_status = None
        good, flaky = Mock(), Mock()
        flaky.close.side_effect = [RuntimeError("temporary close error"), None]
        engine._subagent_route_clients = {"good": good, "flaky": flaky}
        first = engine.close()
        self.assertEqual(first["failures"], ["subagent_client_close_failed"])
        self.assertTrue(first["retryable"])
        self.assertEqual(engine._subagent_route_clients, {"flaky": flaky})
        self.assertEqual(engine.close()["status"], "stopped")
        self.assertEqual(engine._subagent_route_clients, {})
        self.assertEqual(good.close.call_count, 1)
        self.assertEqual(flaky.close.call_count, 2)

    def test_unverified_browser_drain_remains_failed_instead_of_false_success(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._close_lock = threading.RLock()
        engine._closed = False
        engine._close_status = None
        browser = Mock()
        browser.close.side_effect = [False, True]
        engine.tool_handlers = {"browser_page": browser}
        engine.memcore_manager = _Closable()
        first = engine.close()
        self.assertEqual(first["failures"], ["browser_page_close_failed"])
        self.assertFalse(first["retryable"])
        self.assertEqual(engine.close(), first)
        self.assertFalse(engine.memcore_manager.closed)
        self.assertEqual(browser.close.call_count, 1)


class RestartWriterDrainIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_engine_runtime_and_registry_finish_the_same_restart_request(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine._close_lock = threading.RLock()
        engine._closed = False
        engine._close_status = None
        engine.turn_coordinator = TurnCoordinator()
        engine.background_tasks = BackgroundTaskRunner()
        engine.memcore_manager = _Closable()
        entered, release = threading.Event(), threading.Event()
        memory_closed_during_write = []

        def writer() -> None:
            entered.set()
            release.wait(timeout=3.0)
            memory_closed_during_write.append(engine.memcore_manager.closed)

        engine.background_tasks.submit(lane="attachment", name="late-write", fn=writer)
        runtime, plugins, _, followups = _runtime()
        runtime.engine = engine
        registry = BotRegistry()
        registry.add(runtime)
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        close_background = engine.background_tasks.close

        def bounded_close(**_) -> bool:
            stopped = close_background(timeout=0.01)
            if not stopped:
                release.set()
            return stopped

        try:
            self.assertTrue(entered.wait(timeout=1.0))
            with patch.object(engine.background_tasks, "close", side_effect=bounded_close) as close:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                    response = (await client.post("/control-center/backend-restart/prepare")).json()
                self.assertTrue(response["ok"])
                self.assertEqual(response["status"], "ready")
                self.assertEqual(close.call_count, 2)
            self.assertEqual(memory_closed_during_write, [False])
            self.assertTrue(engine.memcore_manager.closed)
            self.assertEqual(plugins.stop_count, 1)
            self.assertEqual(followups.close_count, 1)
        finally:
            release.set()
            engine.background_tasks.close()


class AsyncTaskSupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_cancels_and_joins_followup_tasks(self) -> None:
        supervisor = AsyncTaskSupervisor(name="test-followups")
        started = asyncio.Event()

        async def followup() -> None:
            started.set()
            await asyncio.Event().wait()

        task = supervisor.create_task(followup())
        await started.wait()
        result = await supervisor.close(timeout=1.0)

        self.assertEqual(result["status"], "stopped")
        self.assertTrue(task.cancelled())


if __name__ == "__main__":
    unittest.main()
