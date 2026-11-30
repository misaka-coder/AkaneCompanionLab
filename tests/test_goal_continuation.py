"""Deterministic lifecycle tests over the actual coordinator, inbox and queue."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import tempfile
from types import SimpleNamespace
import unittest

from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.agent.turns.media import PendingTurnCooldown
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.conversation.inbox.service import SessionInboxStore
from companion_v01.conversation.intents import HostTurnResult
from companion_v01.conversation.queues.contracts import SessionWorkError
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.goals.continuation import GoalContinuationService
from companion_v01.goals.desktop import GoalDesktopAdapter
from companion_v01.goals.service import GoalService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.goals import ManageGoalToolHandler


class GoalContinuationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(self.temp.name)
        self.goals = GoalService(store=self.store)
        self.coordinator = TurnCoordinator()
        self.inbox = SessionInboxStore(self.store.db_path)
        self.queue = DurableSessionWorkQueue(self.inbox)
        self.coordinates = dict(profile_user_id="owner", session_id="desktop", character_pack_id="cecilia")
        self.key = "owner\0desktop"
        self.intents = []
        self.runtime = GoalContinuationService(goal_service=self.goals)
        self.runtime.bind_runtime(coordinator=self.coordinator, queue=self.queue,
            turn_requests=SimpleNamespace(submit=self.submit))
        self.handler = ManageGoalToolHandler(service=self.goals, continuation=self.runtime)

    async def asyncTearDown(self):
        await self.queue.close(timeout=3)
        self.temp.cleanup()

    async def submit(self, intent):
        self.intents.append(intent)
        return HostTurnResult(True, "accepted")

    def context(self, token="", consumer="model"):
        return ToolExecutionContext(**self.coordinates, now_ts=10, visual_payload={}, client_mode="desktop_pet",
            request_context={"actor_stable_id": "desktop:owner", "_turn_control_id": token,
                             "_memory_desktop_ref": "test-ref"}, result_consumer=consumer)

    async def create_in_turn(self):
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            context = self.context(token)
            result = self.handler.execute(call={"type": "manage_goal", "action": "create", "objective": "test"}, context=context)
            self.runtime.note_outcome({"_turn_control_id": token}, {"speech": "first"})
        return self.goals.get_current(**self.coordinates), result

    async def test_successful_final_issues_one_nonce_and_unchanged_revision_can_continue(self):
        goal, _ = await self.create_in_turn()
        self.assertEqual(len(self.intents), 1)
        await self.runtime.on_queue_idle(self.key)
        self.assertEqual(len(self.intents), 1)
        payload = {"actor_stable_id": "desktop:owner"}
        self.assertTrue(self.runtime.restore_authority(payload, self.intents[0].data["continuation"]))
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            payload["_turn_control_id"] = token
            self.assertTrue(self.runtime.before_model(payload))
            self.runtime.note_outcome(payload, {"speech": "still working"})
        self.assertEqual(len(self.intents), 2)
        self.assertEqual(self.goals.get_current(**self.coordinates)["revision"], goal["revision"])

    async def test_idle_stop_revokes_without_changing_persisted_active_goal(self):
        await self.create_in_turn()
        envelope = self.intents[0].data["continuation"]
        payload = {"actor_stable_id": "desktop:owner"}
        self.assertTrue(self.runtime.restore_authority(payload, envelope))
        self.coordinator.request_stop(profile_user_id="owner", session_id="desktop", actor_id="desktop:owner")
        self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])
        self.assertIsNone(self.runtime.validate_envelope(envelope))
        self.assertEqual(self.goals.get_current(**self.coordinates)["status"], "active")
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            payload["_turn_control_id"] = token
            self.assertFalse(self.runtime.before_model(payload))

    async def test_other_actor_idle_stop_does_not_revoke_owner_grant(self):
        await self.create_in_turn()
        self.coordinator.request_stop(profile_user_id="owner", session_id="desktop", actor_id="desktop:other")
        self.assertTrue(self.runtime.execution_state(**self.coordinates)["armed"])
        payload = {"actor_stable_id": "desktop:owner"}
        self.assertTrue(self.runtime.restore_authority(payload, self.intents[0].data["continuation"]))
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            payload["_turn_control_id"] = token
            self.assertTrue(self.runtime.before_model(payload))
            self.runtime.note_outcome(payload, {"speech": "owner still authorized"})
        self.assertEqual(len(self.intents), 2)

    async def test_restart_and_reused_envelopes_cannot_enter_model(self):
        await self.create_in_turn()
        envelope = self.intents[0].data["continuation"]
        restarted = GoalContinuationService(goal_service=self.goals)
        self.assertIsNone(restarted.validate_envelope(envelope))
        self.assertFalse(restarted.execution_state(**self.coordinates)["armed"])
        payload = {"actor_stable_id": "desktop:owner"}
        self.runtime.restore_authority(payload, envelope)
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            payload["_turn_control_id"] = token
            self.assertTrue(self.runtime.before_model(payload))
            self.assertFalse(self.runtime.before_model(payload))
            self.runtime.disarm(reason="test_end", **self.coordinates)

    async def test_human_pending_wins_before_model_and_grant_remains_pending(self):
        await self.create_in_turn()
        payload = {"actor_stable_id": "desktop:owner"}
        self.runtime.restore_authority(payload, self.intents[0].data["continuation"])
        for event_id in ("automatic", "human"):
            await self.queue.enqueue(session_key=self.key, profile_user_id="owner", session_id="desktop", kind="turn",
                payload={}, source="fixture", source_event_id=event_id, schedule=False)
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            payload["_turn_control_id"] = token
            self.assertFalse(self.runtime.before_model(payload))
        self.assertTrue(self.runtime.execution_state(**self.coordinates)["armed"])
        self.assertEqual(len(self.intents), 1)

    async def test_model_failure_disarms_and_dispatch_failure_does_not_rewrite_final(self):
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            goal = self.goals.create("test", **self.coordinates)["goal"]
            self.runtime.arm(context=self.context(token), goal=goal)
            self.runtime.note_outcome({"_turn_control_id": token}, {"_transient_final_failure": True})
        self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])
        self.assertEqual(self.intents, [])
        async def broken(intent):
            raise OSError("test")
        self.runtime.turn_requests = SimpleNamespace(submit=broken)
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            self.runtime.arm(context=self.context(token), goal=goal)
            self.runtime.note_outcome({"_turn_control_id": token}, {"speech": "completed"})
        self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])

    async def test_after_turn_observer_cannot_replace_original_error(self):
        async def broken(**kwargs):
            raise OSError("observer")
        self.coordinator.bind_after_turn_listener(broken)
        with self.assertRaisesRegex(ValueError, "original"):
            async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner"):
                raise ValueError("original")
        self.assertFalse(self.coordinator.is_busy("owner", "desktop"))

    async def test_retryable_cooldown_keeps_original_grant_until_retry_and_idle(self):
        goal, _ = await self.create_in_turn()
        envelope = self.intents[0].data["continuation"]
        grant = self.runtime.validate_envelope(envelope)
        deferred, retried, release, idle = (asyncio.Event() for _ in range(4))
        observations, attempts = [], []

        def on_error(key, items, error):
            observations.append((self.inbox.get(items[0].item_id).status, error))
            deferred.set()

        async def on_idle(key):
            idle.set()

        async def process(key, items):
            attempts.append(items[0].item_id)
            if len(attempts) == 1:
                raise PendingTurnCooldown("service_cooldown", retry_delay_seconds=.01)
            retried.set()
            await release.wait()
            payload = {"actor_stable_id": "desktop:owner"}
            self.assertTrue(self.runtime.restore_authority(payload, envelope))
            async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
                payload["_turn_control_id"] = token
                self.assertTrue(self.runtime.before_model(payload))
                self.runtime.note_outcome(payload, {"speech": "retry succeeded"})

        self.queue.register_handler("fixture", process, on_error=on_error)
        self.queue.bind_idle_listener(on_idle)
        await self.queue.enqueue(session_key=self.key, profile_user_id="owner", session_id="desktop", kind="turn",
            payload={}, source="fixture", source_event_id="cooldown")
        try:
            await asyncio.wait_for(deferred.wait(), 3)
            await asyncio.wait_for(retried.wait(), 3)
            self.assertEqual(observations[0][0], "queued")
            self.assertIsInstance(observations[0][1], PendingTurnCooldown)
            self.assertTrue(self.runtime.execution_state(**self.coordinates)["armed"])
            self.assertIs(self.runtime.validate_envelope(envelope), grant)
            self.assertEqual(len(self.intents), 1)
            self.assertFalse(idle.is_set())
        finally:
            release.set()
        await asyncio.wait_for(idle.wait(), 3)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(self.inbox.get(attempts[0]).status, "committed")
        self.assertTrue(self.runtime.execution_state(**self.coordinates)["armed"])
        self.assertEqual(len(self.intents), 2)
        self.assertIsNone(self.runtime.validate_envelope(envelope))
        self.assertEqual(self.goals.get_current(**self.coordinates)["revision"], goal["revision"])

    async def test_terminal_queue_errors_still_revoke_goal_execution(self):
        await self.create_in_turn()
        goal = self.goals.get_current(**self.coordinates)
        for index, error in enumerate((SessionWorkError("delivery_failed"), RuntimeError("lease lost"))):
            with self.subTest(error=type(error).__name__):
                self.runtime.arm(context=self.context(consumer="desktop_goal"), goal=goal)
                idle = asyncio.Event()
                observed = []

                async def process(key, items):
                    raise error

                def on_error(key, items, exc):
                    observed.append((self.inbox.get(items[0].item_id).status, exc))

                async def on_idle(key):
                    idle.set()

                self.queue.register_handler("fixture", process, on_error=on_error)
                self.queue.bind_idle_listener(on_idle)
                await self.queue.enqueue(session_key=self.key, profile_user_id="owner", session_id="desktop", kind="turn",
                    payload={}, source="fixture", source_event_id=f"terminal:{index}")
                await asyncio.wait_for(idle.wait(), 3)
                self.assertEqual(observed, [("failed", error)])
                state = self.runtime.execution_state(**self.coordinates)
                self.assertFalse(state["armed"])
                self.assertEqual(state["reason"], "turn_or_delivery_failed")
                self.assertEqual(len(self.intents), 1)
                self.assertEqual(self.goals.get_current(**self.coordinates), goal)

    async def test_queue_idle_observed_only_after_claim_commit_and_worker_release(self):
        observations = []
        async def on_idle(key):
            observations.append((self.queue.has_work(key), self.inbox.pending_count(key)))
        self.queue.bind_idle_listener(on_idle)
        async def process(key, items):
            self.assertTrue(self.queue.has_work(key))
            self.assertEqual(observations, [])
        self.queue.register_handler("fixture", process)
        await self.queue.enqueue(session_key=self.key, profile_user_id="owner", session_id="desktop", kind="turn",
            payload={}, source="fixture", source_event_id="one")
        for _ in range(100):
            if observations:
                break
            await asyncio.sleep(.01)
        self.assertEqual(observations, [(False, 0)])

    def desktop_adapter(self):
        workbench = SimpleNamespace(sessions=SimpleNamespace(require=lambda scope, agent_id: None),
                                    material_identity=lambda scope: (scope.profile, scope.session))
        engine = SimpleNamespace(goal_service=self.goals, goal_continuation=self.runtime,
                                 turn_coordinator=self.coordinator)
        return GoalDesktopAdapter(engine=engine, workbench=workbench), WorkbenchScope("owner", "desktop", "cecilia", "test-ref")

    async def test_ui_new_create_and_resume_do_not_claim_or_stop_unrelated_running_turn(self):
        adapter, scope = self.desktop_adapter()
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            created = adapter.mutate(scope, action="create", objective="A new unrelated UI goal")
            self.assertTrue(created["ok"], created)
            goal = created["goal"]
            self.assertEqual(self.runtime.goal_turn_token(goal["goal_id"], **self.coordinates), "")
            paused = adapter.mutate(scope, action="pause", goal_id=goal["goal_id"], expected_revision=1)
            self.assertTrue(paused["ok"], paused)
            self.assertFalse(self.coordinator.stop_requested(token))
            resumed = adapter.mutate(scope, action="resume", goal_id=goal["goal_id"], expected_revision=2)
            self.assertTrue(resumed["execution"]["armed"], resumed)
            self.assertEqual(self.runtime.goal_turn_token(goal["goal_id"], **self.coordinates), "")
            paused = adapter.mutate(scope, action="pause", goal_id=goal["goal_id"], expected_revision=3)
            self.assertTrue(paused["ok"], paused)
            self.assertFalse(self.coordinator.stop_requested(token))
            self.assertTrue(self.coordinator.activation_allowed(token))

    async def test_ui_pause_stops_only_the_native_associated_goal_token(self):
        adapter, scope = self.desktop_adapter()
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            self.handler.execute(call={"type": "manage_goal", "action": "create", "objective": "native goal"}, context=self.context(token))
            goal = self.goals.get_current(**self.coordinates)
            self.assertEqual(self.runtime.goal_turn_token(goal["goal_id"], **self.coordinates), token)
            paused = adapter.mutate(scope, action="pause", goal_id=goal["goal_id"], expected_revision=1)
            self.assertTrue(paused["ok"], paused)
            self.assertTrue(self.coordinator.stop_requested(token))
            self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])

    async def test_foreground_claim_settlement_wakes_idle_hook(self):
        await self.queue.enqueue(session_key=self.key, profile_user_id="owner", session_id="desktop", kind="turn",
            payload={}, source="fixture", source_event_id="foreground", schedule=False)
        claim = self.inbox.claim_next(self.key, worker_id="test")
        goal = self.goals.create("test", **self.coordinates)["goal"]
        self.runtime.arm(context=self.context(consumer="desktop_goal"), goal=goal)
        await self.runtime.request_progress(**self.coordinates)
        self.assertEqual(self.intents, [])
        await self.queue.commit_claim(claim["item"].item_id, claim_token=claim["claim_token"])
        self.assertEqual(len(self.intents), 1)


if __name__ == "__main__":
    unittest.main()
