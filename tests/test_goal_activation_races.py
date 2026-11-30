"""Activation fences: old model results must not override newer human control.

Use the real coordinator, temporary goal authority and frozen tool contexts. The
queue port deliberately stays busy: these tests isolate activation, not dispatch.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.goals.continuation import GoalContinuationService
from companion_v01.goals.service import GoalService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext


class _BusyQueue:
    def bind_idle_listener(self, listener):
        self.listener = listener

    def bind_error_listener(self, listener):
        self.error_listener = listener

    def has_work(self, session_key):
        return True


class GoalActivationRaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.goals = GoalService(store=MemoryStore(Path(temporary.name)))
        self.coordinator = TurnCoordinator()
        self.continuation = GoalContinuationService(goal_service=self.goals)
        self.continuation.bind_runtime(coordinator=self.coordinator,
            queue=_BusyQueue(), turn_requests=object())
        self.coordinates = dict(profile_user_id="owner", session_id="desktop",
                                character_pack_id="cecilia")
        self.actor = "desktop:owner"
        self.goal = self.goals.create("Finish the authorized work", **self.coordinates)["goal"]

    def context(self, token):
        return ToolExecutionContext(profile_user_id="owner", session_id="desktop",
            character_pack_id="cecilia", now_ts=1, visual_payload={}, client_mode="desktop_pet",
            request_context={"actor_stable_id": self.actor,
                "actor_profile_user_id": "owner", "authorization_profile_user_id": "owner",
                "_memory_desktop_ref": "issued-conversation-reference", "_turn_control_id": token},
            cancel_requested=lambda: self.coordinator.stop_requested(token))

    def state(self):
        return self.continuation.execution_state(**self.coordinates)

    def update(self, goal, changes):
        receipt = self.goals.update(goal["goal_id"], goal["revision"], changes, **self.coordinates)
        self.assertTrue(receipt["ok"], receipt)
        return receipt["goal"]

    async def test_paused_run_late_result_cannot_rearm_even_after_run_resume(self):
        async with self.coordinator.hold("owner", "desktop", actor_id=self.actor) as token:
            context = self.context(token)
            self.assertTrue(self.continuation.arm(context=context, goal=self.goal)["armed"])
            # SQL committed before the human pause, but its handler has not armed yet.
            late_goal = self.update(self.goal, {"progress": "Already committed result"})
            self.assertTrue(self.coordinator.control_token(token, "pause")["ok"])
            self.assertFalse(self.state()["armed"])
            self.assertTrue(self.coordinator.control_token(token, "resume")["ok"])
            self.continuation.arm(context=context, goal=late_goal)
            self.assertFalse(self.state()["armed"],
                "Resuming the old run must not restore its revoked automatic-execution grant")

    async def test_retired_context_cannot_borrow_successor_token_or_actor(self):
        async with self.coordinator.hold("owner", "desktop", actor_id=self.actor) as old_token:
            old_context = self.context(old_token)
            self.assertTrue(self.continuation.arm(context=old_context, goal=self.goal)["armed"])
            late_goal = self.update(self.goal, {"progress": "Late result from stopped run"})
            self.assertTrue(self.coordinator.request_stop_token(old_token))
        self.assertFalse(self.state()["armed"])
        async with self.coordinator.hold("owner", "desktop", actor_id="desktop:other") as new_token:
            self.assertNotEqual(old_token, new_token)
            self.continuation.arm(context=old_context, goal=late_goal)
            self.assertFalse(self.state()["armed"],
                "The old tool context must not inherit a successor's active token or authority")

    async def test_rejected_old_result_cannot_disarm_new_explicit_ui_resume(self):
        async with self.coordinator.hold("owner", "desktop", actor_id=self.actor) as token:
            old_context = self.context(token)
            self.assertTrue(self.continuation.arm(context=old_context, goal=self.goal)["armed"])
            late_goal = self.update(self.goal, {"progress": "Old result waiting to return"})
            self.assertTrue(self.coordinator.control_token(token, "pause")["ok"])
            paused_goal = self.update(late_goal, {"status": "paused"})
            resumed_goal = self.update(paused_goal, {"status": "active"})
            request = {key: value for key, value in old_context.request_context.items()
                       if key != "_turn_control_id"}
            ui_context = replace(old_context, result_consumer="desktop_goal",
                                 request_context=request, cancel_requested=None)
            self.assertTrue(self.continuation.arm(context=ui_context, goal=resumed_goal)["armed"])
            before = self.state()
            self.continuation.arm(context=old_context, goal=late_goal)
            self.assertEqual(self.state(), before,
                "Rejecting a stale model activation must leave the newer explicit UI selection intact")


if __name__ == "__main__":
    unittest.main()
