"""Original desktop inbox/HTTP owner: only an unprocessed input may defer."""
import time
from types import SimpleNamespace as NS
import unittest

from companion_v01.channels.protocol import ClientMode
from companion_v01.model_runtime.cooldown import RouteCooldownCoordinator, RouteScope
from companion_v01.model_runtime.failures import ModelFailure
from companion_v01.conversation.queues.contracts import RetryableSessionWorkError
from tests import test_workbench_sessions as fixtures
from tests import test_memcore_chat_prefix as model_fixtures
from tests.test_model_retry_budget import Clock


class QueueCooldownAdmissionTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    post = fixtures.WorkbenchSessionTests.post
    get = fixtures.WorkbenchSessionTests.get
    wait_for = fixtures.WorkbenchSessionTests.wait_for

    def wire_gate(self):
        self.clock = Clock()
        self.coordinator = RouteCooldownCoordinator(clock=self.clock, wall_clock=time.time)
        llm = model_fixtures.runtime()
        llm.route_coordinator = self.coordinator
        llm._route_scope = RouteScope()
        self.registration = self.coordinator.register(llm.chat.client, scope=llm._route_scope,
            base_url="http://fixture.invalid/v1", protocol="openai", credential="fixture")
        self.engine.llm = llm
        # Channel model/stream remains controlled; selection and gate execute
        # real model_runtime/media logic, not a stubbed Retryable exception.
        self.engine._resolve_client_protocol_context = lambda payload: NS(effective_mode=ClientMode.DESKTOP_PET)
        self.engine._extract_native_user_images = lambda payload: list(payload.get("native_user_images") or [])
        self.engine._extract_desktop_screen_frame_images = lambda payload: []
        self.engine._build_native_user_image_prompt_context = lambda images: "actual images"
        self.engine._merge_extra_user_context = lambda first, second: "\n".join(x for x in (first, second) if x)
        self.engine._resolve_turn_execution_target = llm.resolve_turn_execution_target
        self.offset = 0.
        self.inbox._clock = lambda: time.time() + self.offset
        return llm

    async def test_preprocessing_cooldown_defers_same_inbox_then_admits_once_at_expiry(self):
        llm = self.wire_gate()
        for _ in range(3):
            self.coordinator.acquire(self.registration, llm.chat.model).settle(ModelFailure("http_status", 503))
        receipt = (await self.post("/messages", message="Original human input", request_id="cooldown-original")).json()
        item = await self.wait_for(lambda: (row if (row := self.inbox.get(receipt["run_id"])).last_error == "service_cooldown" else None))
        self.assertEqual(item.status, "queued")
        self.assertEqual(item.processing_started_at, 0)
        self.assertFalse(self.engine.inputs)
        self.assertFalse(self.engine.started.is_set())
        self.assertFalse(self.store.agent_view_run_event(**self.scope.view_coordinates(), run_id=receipt["run_id"]))
        self.clock.advance(31)
        self.offset = 31.
        self.queue._wake_events[item.session_key].set()
        await self.wait_for(self.engine.started.is_set)
        self.assertGreater(self.inbox.get(item.item_id).processing_started_at, 0)
        self.assertEqual(len(self.engine.inputs), 1)
        self.engine.release.set()
        await self.wait_for(lambda: self.inbox.get(item.item_id).status == "committed")
        self.assertEqual(len(self.engine.inputs), 1)

    async def test_started_role_exception_never_requeues_original_human_input(self):
        self.wire_gate()
        def started_then_failed(payload):
            self.engine.inputs.append(dict(payload))
            self.engine.started.set()
            if False:
                yield None
            raise RetryableSessionWorkError("service_cooldown", retry_delay_seconds=.01)
        self.engine.process_turn_stream = started_then_failed
        receipt = (await self.post("/messages", message="Only once", request_id="started-original")).json()
        item = await self.wait_for(lambda: (row if (row := self.inbox.get(receipt["run_id"])).status == "failed" else None))
        self.assertGreater(item.processing_started_at, 0)
        self.assertEqual(item.last_error, "session_turn_outcome_unknown")
        self.assertEqual(len(self.engine.inputs), 1)
        self.assertEqual(item.attempts, 1)


if __name__ == "__main__":
    unittest.main()
