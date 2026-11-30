"""Real desktop inbox/turn ownership regression for live Agent-message collection."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.completions.collection import collect_agent_messages
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.conversation.agent_messages import AgentMessageRequest
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.intents import HostTurnResult
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.routes.think import build_think_router
from tests import test_agent_messages as message_fixture


class DesktopAgentMessageDedupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fixture = message_fixture.AgentMessageServiceTests()
        self.addCleanup(self.fixture.doCleanups)
        self.service = self.fixture.build()
        self.engine = self.fixture.engine
        self.agent = self.fixture.create_child(channel="desktop_pet")
        self.scope = message_fixture._scope(channel="desktop_pet", actor_stable_id="desktop:master")
        self.history, self.calls, self.frames, self.events, self.pending = [], [], [], [], []
        self.engine.memcore_manager = SimpleNamespace(append_standalone_event=self._append)
        self.engine._render_external_event_memory_content = lambda event: str(event)
        self.engine.process_turn_stream = self._stream
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.inbox = SessionInboxStore(Path(tmp) / "inbox.db")
        self.queue = DurableSessionWorkQueue(self.inbox, schedule_task=self._defer)
        self.addCleanup(self._close_deferred)
        self.coordinator = TurnCoordinator()
        self.handlers = {}
        self.available = True
        build_think_router(
            engine=self.engine, public_guard=SimpleNamespace(), runtime_metrics=SimpleNamespace(),
            log_event=lambda *args, **kwargs: None, session_work_queue=self.queue,
            turn_coordinator=self.coordinator,
            plugin_agent_event_handler_registrar=lambda key, handler: self.handlers.setdefault(key, handler),
            desktop_agent_frame_delivery=self._deliver_frame,
            desktop_agent_event_delivery=self._deliver_event,
            desktop_agent_event_available=lambda: self.available,
        )

    def _append(self, event, **kwargs):
        self.history.append(event)
        return {"ok": True}

    def _stream(self, payload):
        self.calls.append(payload)
        yield {"type": "final", "payload": {"speech": "Processed once."}}

    async def _deliver_frame(self, frame):
        self.frames.append(frame)
        return {"ok": True, "status": "queued"}

    async def _deliver_event(self, event):
        self.events.append(event)
        return {"ok": True, "status": "queued"}

    def _defer(self, coroutine):
        self.pending.append(coroutine)
        return SimpleNamespace(done=lambda: False)

    def _close_deferred(self):
        for coroutine in self.pending:
            coroutine.close()

    def send(self, message_id="desktop-message"):
        intents = []

        def admit(intent):
            intents.append(intent)
            return HostTurnResult(True, "queued", item_id="held-for-desktop")

        with patch.object(self.service, "submit_host_turn", side_effect=admit):
            result = self.service.send(AgentMessageRequest(
                message_id=message_id, sender="subagent", sender_id=self.agent,
                recipient="parent_model", body="Explicit child message.", scope=self.scope))
        self.assertTrue(result["ok"], result)
        return intents[0]

    def collect(self, *, actor="desktop:master", current_id=""):
        turn = SimpleNamespace(
            agent_session=None,
            identity=SimpleNamespace(profile_user_id=self.scope.profile_user_id,
                session_id=self.scope.session_id, character_pack_id=self.scope.character_pack_id,
                actor_stable_id=actor),
            request=SimpleNamespace(plugin_external_event={"data": {"message_id": current_id}},
                client_context=SimpleNamespace(effective_mode=SimpleNamespace(value="desktop_pet"))),
            memory=SimpleNamespace(turn_id="active-parent"),
        )
        return collect_agent_messages(self.engine, turn, SimpleNamespace(tool_followups=[]))

    async def enqueue(self, intent, **reference_overrides):
        reference = {"channel": "desktop_pet", "kind": "direct",
            "recipient": "desktop:" + self.scope.session_id, "session": self.scope.session_id,
            "profile": self.scope.profile_user_id, "character": self.scope.character_pack_id}
        reference.update(reference_overrides)
        return await self.handlers["desktop_pet"](intent, reference)

    async def drain(self):
        while self.pending:
            await asyncio.wait_for(self.pending.pop(0), 5)

    def rows(self):
        with self.inbox._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT status,last_error FROM session_inbox_items").fetchall()]

    def assert_committed_without_model(self):
        self.assertEqual(self.calls, [])
        self.assertEqual(self.frames, [])
        self.assertEqual([row["status"] for row in self.rows()], ["committed"])
        self.assertEqual(self.rows()[0]["last_error"], "")

    async def test_live_collected_message_retires_without_model_or_delivery(self):
        intent = self.send()
        self.assertTrue((await self.enqueue(intent)).ok)
        self.assertTrue(self.collect())
        self.assertFalse(self.collect())
        await self.drain()
        self.assert_committed_without_model()
        self.assertEqual(len(self.history), 1)
        self.assertEqual(self.events, [])

    async def test_recorded_message_retires_even_when_desktop_is_offline(self):
        intent = self.send()
        self.assertTrue((await self.enqueue(intent)).ok)
        self.assertTrue(self.collect())
        self.available = False
        await self.drain()
        self.assert_committed_without_model()

    async def test_collection_while_waiting_for_real_turn_ownership_is_rechecked(self):
        intent = self.send()
        self.assertTrue((await self.enqueue(intent)).ok)
        waiting = asyncio.Event()
        original_hold = self.coordinator.hold

        @asynccontextmanager
        async def observed_hold(*args, **kwargs):
            waiting.set()
            async with original_hold(*args, **kwargs) as token:
                yield token

        async with original_hold(self.scope.profile_user_id, self.scope.session_id,
                actor_id="desktop:master", channel="desktop_pet", memory_domain=self.scope.character_pack_id):
            with patch.object(self.coordinator, "hold", observed_hold):
                worker = asyncio.create_task(self.pending.pop(0))
                try:
                    await asyncio.wait_for(waiting.wait(), 5)
                    self.assertFalse(worker.done())
                    self.assertTrue(self.collect())
                except BaseException:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                    raise
        await asyncio.wait_for(worker, 5)
        self.assert_committed_without_model()

    async def test_uncollected_late_message_still_enters_model_once(self):
        intent = self.send()
        self.assertTrue((await self.enqueue(intent)).ok)
        await self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.frames), 1)
        self.assertEqual(self.history, [])
        self.assertEqual(self.rows()[0]["status"], "committed")

    async def test_different_actor_cannot_live_collect_and_does_not_lose_queued_message(self):
        intent = self.send()
        self.assertFalse(self.collect(actor="desktop:other"))
        self.assertTrue((await self.enqueue(intent)).ok)
        await self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.history, [])

    async def test_current_queue_message_is_not_live_collected(self):
        intent = self.send()
        self.assertFalse(self.collect(current_id="desktop-message"))
        self.assertTrue((await self.enqueue(intent)).ok)
        await self.drain()
        self.assertEqual(len(self.calls), 1)

    async def test_other_event_or_source_cannot_be_retired_by_matching_message_id(self):
        intent = self.send()
        self.assertTrue(self.collect())
        for index, changes in enumerate((
                {"event_type": "other.notice"}, {"source": "host.other"})):
            event = replace(intent, **changes, idempotency_key=f"different-event-{index}")
            self.assertTrue((await self.enqueue(event)).ok)
            await self.drain()
        self.assertEqual(len(self.calls), 2)

    async def test_recorded_message_does_not_bypass_reference_validation(self):
        intent = self.send()
        self.assertTrue(self.collect())
        result = await self.enqueue(intent, recipient="desktop:wrong-session")
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "event_context_unresolved")
        self.assertEqual(self.rows(), [])

    async def test_recorded_message_does_not_bypass_inbox_identity_validation(self):
        intent = self.send()
        self.assertTrue(self.collect())
        self.assertTrue((await self.enqueue(intent)).ok)
        with self.inbox._connect() as db:
            db.execute("UPDATE session_inbox_items SET profile_user_id = ?", ("other-owner",))
        await self.drain()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.rows()[0]["status"], "failed")
        self.assertEqual(self.rows()[0]["last_error"], "ValueError")


if __name__ == "__main__":
    unittest.main()
