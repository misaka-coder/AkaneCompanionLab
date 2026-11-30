"""E crosses real generation -> shared Agent -> D SQLite closure/release."""
from types import SimpleNamespace as NS
import time
import unittest
from unittest.mock import patch

from companion_v01.agent.subagents.recovery import recovery_checkpoint
from companion_v01.model_runtime.cooldown import RouteCooldownCoordinator
from companion_v01.model_runtime.failures import ModelFailure
from tests import test_agent_model_recovery_runtime as fixtures
from tests.test_model_retry_budget import Clock


class AgentCooldownRecoveryTests(unittest.TestCase):
    setUp = fixtures.AgentModelRecoveryRuntimeTests.setUp
    wire = fixtures.AgentModelRecoveryRuntimeTests.wire
    submit = fixtures.AgentModelRecoveryRuntimeTests.submit
    job = fixtures.AgentModelRecoveryRuntimeTests.job

    def bind_route(self, outcomes):
        self.wire(outcomes)
        self.clock = Clock()
        self.coordinator = RouteCooldownCoordinator(clock=self.clock, wall_clock=time.time, jitter=lambda: 0.)
        llm = self.engine.llm
        llm.route_coordinator = self.coordinator
        self.registration = self.coordinator.register(llm.chat.client, scope=llm._route_scope,
            base_url="http://fixture.invalid/v1", protocol="openai", credential="fixture")

    def run_original(self):
        accepted = self.submit()
        with patch("companion_v01.agent.generation.retry.wait_for_retry", return_value=None):
            self.runtime._run(accepted["job_id"])
        return self.job(accepted["job_id"])

    def test_three_real_sdk_failures_release_original_job_as_v2_not_fake_budget(self):
        self.bind_route(["503"] * 3)
        waiting = self.run_original()
        value = recovery_checkpoint(waiting)
        self.assertEqual(waiting.status, "queued", waiting)
        self.assertEqual(value["stage"], "waiting_service")
        self.assertEqual(value["handoff"]["version"], 2)
        self.assertEqual(value["handoff"]["reason"], "service_cooldown")
        self.assertEqual(value["handoff"]["failure"]["kind"], "service_cooldown")
        self.assertEqual(value["episode"]["actual_requests"], 3)
        self.assertEqual(value["episode"]["transport_failures"], 3)
        self.assertEqual(len(self.wire_requests), 3)
        self.assertFalse(waiting.claim_token)
        self.assertFalse(self.jobs.pending_completions())
        self.assertFalse([item for item in self.sent if item["type"] in {"final", "final_ui"}])
        agent = waiting.payload["child_session_id"]
        self.assertFalse(self.engine.turn_coordinator.active_token(agent, agent))
        system = self.engine.memcore_manager._get_system(profile_user_id=agent, session_id=agent, character_pack_id="")
        self.assertEqual(str(system.get_turn(value["anchors"]["turn_id"]).status), "aborted")

    def test_preexisting_cooldown_zero_sdk_admission_still_requires_actual_memcore_closure(self):
        self.bind_route([])
        for _ in range(3):
            self.coordinator.acquire(self.registration, self.request.model).settle(ModelFailure("http_status", 503))
        waiting = self.run_original()
        value = recovery_checkpoint(waiting)
        self.assertEqual(waiting.status, "queued", waiting)
        self.assertEqual(value["handoff"]["version"], 2)
        self.assertEqual(value["episode"]["actual_requests"], 0)
        self.assertEqual(value["episode"]["transport_failures"], 0)
        self.assertEqual(self.wire_requests, [])
        self.assertFalse(waiting.claim_token)
        agent = waiting.payload["child_session_id"]
        system = self.engine.memcore_manager._get_system(profile_user_id=agent, session_id=agent,
            character_pack_id="")
        self.assertEqual(str(system.get_turn(value["anchors"]["turn_id"]).status), "aborted")

    def test_unconfirmed_close_rejects_cooldown_wait_even_with_zero_admission(self):
        self.bind_route([])
        for _ in range(3):
            self.coordinator.acquire(self.registration, self.request.model).settle(ModelFailure("http_status", 503))
        with patch.object(self.engine, "_abort_memcore_input_turn", return_value={"ok": False}):
            failed = self.run_original()
        self.assertEqual(failed.status, "failed")
        self.assertNotEqual(recovery_checkpoint(failed).get("stage"), "waiting_service")
        self.assertEqual(self.wire_requests, [])
        self.assertFalse(self.runtime._due_handles)


if __name__ == "__main__":
    unittest.main()
