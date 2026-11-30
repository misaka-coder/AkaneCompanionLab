"""Model-only goal aliases at reminder and continuation outlets keep raw authority."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.initiative.service import GOAL_BINDING_KEY, rule_goal_id
from companion_v01.initiative.wake import render_initiative_brief
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.goals import ManageGoalToolHandler
from companion_v01.tools.handlers.initiative import InitiativeRuleToolHandler
from tests import test_goal_continuation as continuation_fixtures
from tests import test_initiative_goal_binding as binding_fixtures


class GoalReminderReferenceOutletTests(unittest.TestCase):
    def setUp(self):
        self.binding = binding_fixtures.InitiativeGoalBindingTests()
        self.binding.setUp()
        self.addCleanup(self.binding.doCleanups)
        self.f = self.binding.f
        self.references = HostJobStore(Path(self.f._tmp.name) / "references.db")
        self.f.engine.job_store = self.references
        self.context = ToolExecutionContext(**self.binding.scope, now_ts=binding_fixtures.NOW - 60,
            visual_payload={}, client_mode="qq_text")
        self.handler = InitiativeRuleToolHandler(service=self.f.service, reference_store=self.references)
        self.goals = ManageGoalToolHandler(service=self.binding.goals, reference_store=self.references)

    def create_goal(self, *, context=None):
        context = context or self.context
        result = self.goals.execute(call={"type": "manage_goal", "action": "create", "objective": "继续工作"},
            context=replace(context, client_mode="desktop_pet"))
        self.assertIn('"goal_id": "goal1"', result.followup_context)
        return self.binding.goals.get_current(**context.memory_coordinates)

    def call(self, *, context=None, **arguments):
        result = self.handler.execute(call={"type": "initiative_rule", **arguments}, context=context or self.context)
        return result, (json.loads(result.followup_context.splitlines()[0]) if not result.stream_events else None)

    def add(self, **arguments):
        return self.call(action="add", trigger={"kind": "timer", "after_minutes": 1},
            reason="按当前目标接着做", **arguments)

    def test_goal_tool_to_reminder_roundtrip_list_status_update_and_detach(self):
        goal = self.create_goal()
        result, added = self.add(goal_id="goal1")
        self.assertTrue(added["ok"], added)
        rule_id = added["rule"]["rule_id"]
        raw_rule_id = result.state_updates["initiative_rule"]["rule_id"]
        self.assertEqual(rule_id, "rule1")
        self.assertEqual(added["rule"]["goal_id"], "goal1")
        self.assertEqual(result.state_updates["initiative_rule"]["goal_id"], goal["goal_id"])
        self.assertNotIn(goal["goal_id"], result.followup_envelope.content)
        self.assertEqual(rule_goal_id(self.f._rule(raw_rule_id)), goal["goal_id"])
        for action in ("list", "status"):
            result, body = self.call(action=action)
            self.assertEqual(body["rules"][0]["goal_id"], "goal1")
            self.assertEqual(result.state_updates["initiative_rule"][0]["goal_id"], goal["goal_id"])
        self.handler.reference_store = HostJobStore(Path(self.f._tmp.name) / "references.db")
        _, preserved = self.call(action="update", rule_id=rule_id, intent="下一步")
        self.assertEqual(preserved["rule"]["goal_id"], "goal1")
        _, detached = self.call(action="update", rule_id=rule_id, goal_id="")
        self.assertEqual(detached["rule"]["goal_id"], "")
        self.assertEqual(rule_goal_id(self.f._rule(raw_rule_id)), "")
        _, rebound = self.call(action="update", rule_id=rule_id, goal_id="goal1")
        self.assertEqual(rebound["rule"]["goal_id"], "goal1")
        self.assertEqual(rule_goal_id(self.f._rule(raw_rule_id)), goal["goal_id"])

    def test_old_ids_and_no_reference_store_keep_existing_workflow(self):
        goal = self.binding.goal()
        self.handler.reference_store = None
        result, body = self.add(goal_id=goal["goal_id"])
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["rule"]["goal_id"], goal["goal_id"])
        self.assertEqual(result.state_updates["initiative_rule"]["goal_id"], goal["goal_id"])
        self.handler.reference_store = self.references
        _, listed = self.call(action="list")
        self.assertEqual(listed["rules"][0]["goal_id"], "goal1")

    def test_unavailable_reference_returns_recovery_without_creating_rule(self):
        result, _ = self.add(goal_id="goal9")
        self.assertTrue(result.stream_events)
        self.assertIn("goal_reference_unknown", result.followup_context)
        self.assertIn("manage_goal get", result.followup_context)
        self.assertEqual(self.f.service.list_rules(**self.binding.scope, channel="qq_private"), [])

    def test_working_agent_reference_uses_own_goal_not_parent_coordinates(self):
        self.create_goal()
        agent, calls = self.binding.agent_fixture()
        context = replace(self.context, client_mode="desktop_pet", agent_session=agent,
            request_context={"actor_stable_id": "desktop:actual-owner"})
        child_goal = self.create_goal(context=context)
        result, body = self.add(context=context, goal_id="goal1")
        self.assertTrue(body["ok"], body)
        self.assertEqual(result.state_updates["initiative_rule"]["goal_id"], child_goal["goal_id"])
        self.assertEqual(self.binding.tick()["fired"], 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("关联目标：goal1", calls[0].body)
        self.assertNotIn(child_goal["goal_id"], calls[0].body)
        self.assertEqual(calls[0].recipient_agent_id, agent.agent_id)
        self.assertEqual(calls[0].scope.actor_stable_id, "desktop:actual-owner")

    def test_scheduled_brief_is_short_clone_and_original_guard_and_settlement_work(self):
        goal = self.create_goal()
        result, added = self.add(goal_id="goal1")
        rule_id = result.state_updates["initiative_rule"]["rule_id"]
        seen = []
        def render(**arguments):
            seen.append(deepcopy(arguments["rule"]))
            return render_initiative_brief(**arguments)
        with patch("companion_v01.initiative.scheduler.render_initiative_brief", side_effect=render):
            self.assertEqual(self.binding.tick()["fired"], 1)
        self.assertEqual(seen[0]["execution"][GOAL_BINDING_KEY], "goal1")
        self.assertEqual(rule_goal_id(self.f._rule(rule_id)), goal["goal_id"])
        intent = self.f.requests.intents[0]
        self.assertIn("关联目标：goal1", intent.message)
        self.assertNotIn(goal["goal_id"], intent.message)
        self.assertEqual(intent.initiative_rule_id, rule_id)
        self.assertEqual(intent.initiative_fire["rule_id"], rule_id)
        self.assertNotIn(GOAL_BINDING_KEY, intent.initiative_fire["options"])
        payload = {"initiative_rule_id": rule_id, "initiative_fire": intent.initiative_fire}
        self.assertTrue(self.f.engine.initiative_wake_is_current(payload=payload,
            now_ts=binding_fixtures.NOW + 1, **self.binding.scope)["ok"])
        outcome = self.f.engine._note_initiative_turn_outcome(payload=payload,
            now_ts=binding_fixtures.NOW + 2, **self.binding.scope,
            delivery={"frame": {}, "send_result": {"ok": True}, "reply_messages": ["完成本轮"],
                      "final_frame_received": True})
        self.assertEqual(outcome["outcome"], "spoke")
        stored = self.f._rule(rule_id)
        self.assertEqual((stored["state"], stored["fire_count"]), ("fired", 1))
        self.assertEqual(rule_goal_id(stored), goal["goal_id"])


class GoalContinuationReferenceOutletTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = continuation_fixtures.GoalContinuationTests()
        await self.f.asyncSetUp()
        self.addAsyncCleanup(self.f.asyncTearDown)
        self.references = HostJobStore(Path(self.f.temp.name) / "references.db")
        self.f.runtime.engine = SimpleNamespace(job_store=self.references)

    async def test_restored_event_uses_alias_but_grant_envelope_and_actor_stay_raw(self):
        goal, _ = await self.f.create_in_turn()
        envelope = self.f.intents[0].data["continuation"]
        original = deepcopy(envelope)
        payload = {"actor_stable_id": "synthetic"}
        self.assertTrue(self.f.runtime.restore_authority(payload, envelope))
        self.assertEqual(payload["plugin_external_event"], {"source": "host.goals", "event_type": "goal.continue",
            "data": {"goal_id": "goal1"}})
        self.assertEqual(payload["actor_stable_id"], "desktop:owner")
        self.assertEqual(payload["_goal_continuation"], original)
        self.assertEqual(envelope, original)
        self.assertEqual(envelope["goal_id"], goal["goal_id"])
        self.assertEqual(self.f.runtime.validate_envelope(envelope).goal_id, goal["goal_id"])
        async with self.f.coordinator.hold("owner", "desktop", actor_id="desktop:owner") as token:
            payload["_turn_control_id"] = token
            self.assertTrue(self.f.runtime.before_model(payload))
            self.f.runtime.note_outcome(payload, {"speech": "继续完成"})
        self.assertEqual(len(self.f.intents), 2)
        self.assertEqual(self.f.intents[1].data["continuation"]["goal_id"], goal["goal_id"])

    async def test_runtime_without_reference_store_keeps_raw_event_compatibility(self):
        self.f.runtime.engine = None
        goal, _ = await self.f.create_in_turn()
        payload = {}
        self.assertTrue(self.f.runtime.restore_authority(payload, self.f.intents[0].data["continuation"]))
        self.assertEqual(payload["plugin_external_event"]["data"]["goal_id"], goal["goal_id"])


if __name__ == "__main__":
    unittest.main()
