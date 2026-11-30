"""Original goal authority across durable model-recovery waiting, not success."""
from __future__ import annotations

import copy
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.agent.controls.coordinator import TurnCoordinator
from companion_v01.goals.continuation import GoalContinuationService
from companion_v01.goals.service import GoalService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext


class GoalModelRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.goals = GoalService(store=MemoryStore(temporary.name))
        self.coordinator = TurnCoordinator()
        self.agent_id = "subagent_recovery"
        self.actor = "desktop:owner"
        self.coordinates = dict(profile_user_id=self.agent_id, session_id=self.agent_id, character_pack_id="")
        self.scope = AgentSessionScope(agent_id=self.agent_id, label="Recovery test",
            parent_profile_user_id="owner", parent_session_id="desktop", parent_character_pack_id="cecilia",
            conversation_ref="original-ref", run_id="original-run")
        self.messages = []
        self.engine = SimpleNamespace(agent_messages=SimpleNamespace(send=self.send),
            host_subagent_jobs=SimpleNamespace(_lock=threading.RLock(), store=SimpleNamespace(
                subagent_record=lambda *a, **k: dict(deleted=False, deleting=False,
                    job=SimpleNamespace(job_id="original-agent-job")),
                subagent_run_head=lambda *a: None)))
        self.runtime = GoalContinuationService(goal_service=self.goals)
        self.runtime.bind_runtime(coordinator=self.coordinator, engine=self.engine)

    def send(self, request):
        self.messages.append(request)
        return {"ok": True}

    def context(self, token):
        return ToolExecutionContext(**self.coordinates, now_ts=1, visual_payload={},
            client_mode="desktop_pet", agent_session=self.scope,
            request_context={"actor_stable_id": self.actor, "_turn_control_id": token})

    def capture(self):
        return self.runtime.capture_recovery_authority(agent_id=self.agent_id)

    def validate(self, reference):
        return self.runtime.validate_recovery_authority(agent_id=self.agent_id, reference=reference)

    async def settle(self, output, action=None):
        goal = self.goals.get_current(**self.coordinates)
        if goal is None:
            goal = self.goals.create("Finish original work", **self.coordinates)["goal"]
        async with self.coordinator.hold(self.agent_id, self.agent_id, actor_id=self.actor) as token:
            self.assertTrue(self.runtime.arm(context=self.context(token), goal=goal)["armed"])
            reference = self.capture()
            if action:
                action(token)
            self.runtime.note_outcome({"_turn_control_id": token}, output)
        return reference

    @staticmethod
    def waiting():
        return {"_transient_final_failure": True,
                "_recovery_stage_receipt": {"ok": True, "stage_revision": 1}}

    async def test_waiting_keeps_exact_grant_clears_issue_state_and_does_not_enqueue(self):
        goal = self.goals.create("Finish original work", **self.coordinates)["goal"]
        issue_patch = patch.object(self.runtime, "_issue", wraps=self.runtime._issue)
        issue = issue_patch.start()
        self.addCleanup(issue_patch.stop)
        async with self.coordinator.hold(self.agent_id, self.agent_id, actor_id=self.actor) as token:
            self.runtime.arm(context=self.context(token), goal=goal)
            grant = self.runtime._grants[(self.agent_id, self.agent_id, "")]
            # Waiting must clear even an already pending/issued continuation.
            grant.pending, grant.nonce = True, "old-issued-nonce"
            reference = self.capture()
            self.runtime.note_outcome({"_turn_control_id": token}, self.waiting())
        self.assertIs(self.runtime._grants[(self.agent_id, self.agent_id, "")], grant)
        self.assertEqual((grant.pending, grant.nonce), (False, ""))
        self.assertTrue(self.validate(reference))
        self.assertEqual(issue.call_count, 0, "waiting hold release must never issue")
        self.runtime.after_agent_job(agent_id=self.agent_id, succeeded=True, run_id="original-run")
        self.assertEqual(issue.call_count, 1)
        self.assertEqual(self.messages, [], "waiting is not a successful goal turn or another Job")
        self.assertEqual(self.goals.get_current(**self.coordinates)["revision"], 1)
        self.assertNotIn("nonce", reference)
        self.assertEqual(set(reference), {"goal_id", "revision", "generation", "actor", "coordinates"})

    async def test_revision_change_invalidates_without_rearming(self):
        reference = await self.settle(self.waiting())
        self.goals.update(reference["goal_id"], 1, {"progress": "human changed goal"}, **self.coordinates)
        self.assertFalse(self.validate(reference))
        self.assertEqual(self.messages, [])

    async def test_pause_block_and_terminal_states_invalidate(self):
        reference = await self.settle(self.waiting())
        for revision, status in enumerate(("paused", "active", "blocked", "active", "complete"), 1):
            receipt = self.goals.update(reference["goal_id"], revision, {"status": status}, **self.coordinates)
            self.assertTrue(receipt["ok"], receipt)
            self.assertFalse(self.validate(reference))
        self.assertEqual(self.messages, [])

    async def test_stop_and_resume_run_do_not_resurrect_revoked_grant(self):
        def pause_resume(token):
            self.assertTrue(self.coordinator.control_token(token, "pause")["ok"])
            self.assertTrue(self.coordinator.control_token(token, "resume")["ok"])
        reference = await self.settle(self.waiting(), pause_resume)
        self.assertFalse(self.validate(reference))
        self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])
        self.assertEqual(self.messages, [])

    async def test_idle_stop_disarm_and_restart_invalidate(self):
        reference = await self.settle(self.waiting())
        restarted = GoalContinuationService(goal_service=self.goals)
        self.assertFalse(restarted.validate_recovery_authority(agent_id=self.agent_id, reference=reference))
        self.coordinator.request_stop(**{k: self.coordinates[k] for k in ("profile_user_id", "session_id")},
                                      actor_id=self.actor)
        self.assertFalse(self.validate(reference))
        newer = await self.settle(self.waiting())
        self.assertNotEqual(newer["generation"], reference["generation"])
        self.assertFalse(self.validate(reference))
        self.runtime.disarm(reason="explicit stop", **self.coordinates)
        self.assertFalse(self.validate(newer))

    async def test_absent_goal_and_present_unarmed_goal_are_distinct(self):
        self.assertEqual(self.capture(), {})
        self.assertTrue(self.validate({}))
        self.goals.create("Persisted active is not armed", **self.coordinates)
        reference = self.capture()
        self.assertTrue(reference)
        self.assertEqual((reference["actor"], reference["generation"]), ("", ""))
        self.assertFalse(self.validate(reference))
        self.assertFalse(self.validate({}), "a newly created goal closes no-goal admission")
        self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])

    async def test_new_task_with_terminal_history_has_no_goal_requirement(self):
        goal = self.goals.create("Already complete historical task", **self.coordinates)["goal"]
        self.goals.update(goal["goal_id"], 1, {"status": "complete"}, **self.coordinates)
        self.assertEqual(self.capture(), {})
        self.assertTrue(self.validate({}))
        goal = self.goals.create("Already cancelled historical task", **self.coordinates)["goal"]
        self.goals.update(goal["goal_id"], 1, {"status": "cancelled"}, **self.coordinates)
        self.assertEqual(self.capture(), {})
        self.assertTrue(self.validate({}))
        self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])

    async def test_old_active_reference_is_not_exempt_after_completion(self):
        reference = await self.settle(self.waiting())
        self.goals.update(reference["goal_id"], 1, {"status": "complete"}, **self.coordinates)
        self.assertEqual(self.capture(), {}, "a new explicitly admitted task sees only terminal history")
        self.assertTrue(self.validate({}))
        self.assertFalse(self.validate(reference), "the original waiting task cannot discard its captured reference")
        self.assertEqual(self.messages, [])

    async def test_reference_cannot_borrow_actor_generation_revision_or_coordinates(self):
        reference = await self.settle(self.waiting())
        for field, value in (("actor", "desktop:other"), ("generation", "forged"),
                             ("goal_id", "other"), ("revision", True), ("coordinates", {})):
            forged = copy.deepcopy(reference)
            forged[field] = value
            with self.subTest(field=field):
                self.assertFalse(self.validate(forged))
        self.assertFalse(self.runtime.validate_recovery_authority(agent_id="other-agent", reference=reference))
        self.assertFalse(self.validate({**reference, "nonce": "not-authority"}))
        self.assertFalse(self.validate(True))
        self.assertTrue(self.validate(reference))

    async def test_failed_or_malformed_stage_receipt_retires_original_grant(self):
        for receipt in (None, True, {"ok": 1, "stage_revision": 1}, {"ok": True, "stage_revision": True},
                        {"ok": True, "stage_revision": 0}, {"ok": True, "stage_revision": "1"},
                        {"ok": False, "stage_revision": 1}):
            with self.subTest(receipt=receipt):
                reference = await self.settle({"_transient_final_failure": True,
                    "_recovery_stage_receipt": receipt})
                self.assertFalse(self.validate(reference))
                self.assertFalse(self.runtime.execution_state(**self.coordinates)["armed"])
        self.assertEqual(self.messages, [])

    async def test_stopped_output_and_coordinator_cancellation_override_real_stage(self):
        reference = await self.settle({**self.waiting(), "status": "stopped"})
        self.assertFalse(self.validate(reference))
        reference = await self.settle(self.waiting(), self.coordinator.request_stop_token)
        self.assertFalse(self.validate(reference))
        self.assertEqual(self.messages, [])

    async def test_ordinary_failure_and_terminal_job_failure_still_disarm(self):
        for output in ({"_transient_final_failure": True}, {"_service_failure": True}, {"_memcore_failure": True}):
            reference = await self.settle(output)
            self.assertFalse(self.validate(reference))
        reference = await self.settle(self.waiting())
        self.runtime.after_agent_job(agent_id=self.agent_id, succeeded=False, run_id="original-run")
        self.assertFalse(self.validate(reference))
        self.assertEqual(self.messages, [])

    async def test_preserved_memcore_warning_is_not_a_failed_goal_turn(self):
        output = {"speech": "Real final", "_memcore_failure": {"status": "failed",
            "reason": "input_turn_not_writable", "delivery_status": "model_reply_preserved"}}
        for failure in ({"_transient_final_failure": True}, {"_service_failure": True}, {"status": "stopped"},
                        {"speech": "  "}, {"_memcore_failure": {"reason": "projection_unavailable"}}):
            with self.subTest(failure=failure):
                reference = await self.settle({**output, **failure})
                self.assertFalse(self.validate(reference))
        reference = await self.settle(output, self.coordinator.request_stop_token)
        self.assertFalse(self.validate(reference))
        self.assertEqual(self.messages, [])

        reference = await self.settle(output)
        self.assertTrue(self.validate(reference))
        self.assertEqual(self.messages, [], "hold release alone cannot submit an Agent Job")
        self.runtime.after_agent_job(agent_id=self.agent_id, succeeded=True, run_id="original-run")
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.messages[0].sender_id, "host.goals")

    async def test_only_later_real_success_can_issue_next_goal_job(self):
        reference = await self.settle(self.waiting())
        self.assertTrue(self.validate(reference))
        await self.settle({"speech": "real later final"})
        self.assertEqual(self.messages, [], "hold release alone cannot submit an Agent Job")
        self.runtime.after_agent_job(agent_id=self.agent_id, succeeded=True, run_id="original-run")
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.messages[0].recipient_agent_id, self.agent_id)
        self.assertTrue(self.validate(reference), "successful recovery retains original grant generation")


if __name__ == "__main__":
    unittest.main()
