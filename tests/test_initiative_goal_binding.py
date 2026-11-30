"""Goal-bound reminders reuse durable initiative rules, real scopes and original queues."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.goals.service import GoalService
from companion_v01.initiative.rules import InitiativeRuleError
from companion_v01.initiative.service import InitiativeRuleService, WAKE_CONTEXT_KEY
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.initiative import InitiativeRuleToolHandler
from tests import test_initiative_scheduler as fixtures

NOW = fixtures.NOW


class InitiativeGoalBindingTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.InitiativeSchedulerTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.goals = GoalService(store=self.f.store)
        self.f.service.goal_service = self.goals
        self.f.engine.goal_service = self.goals
        self.scope = dict(profile_user_id="master", session_id=fixtures.SESSION, character_pack_id="cecilia")
        self.f._enable()

    def goal(self, scope=None):
        result = self.goals.create(objective="fixture objective", timestamp=NOW - 100, **(scope or self.scope))
        self.assertTrue(result["ok"], result)
        return result["goal"]

    def change(self, goal, status, scope=None):
        result = self.goals.update(goal["goal_id"], goal["revision"], {"status": status},
                                   timestamp=NOW + 1, **(scope or self.scope))
        self.assertTrue(result["ok"], result)
        return result["goal"]

    def tick(self, now=NOW):
        return asyncio.run(self.f.scheduler.tick(now_ts=now))

    def test_terminal_goal_suppresses_only_its_own_rule(self):
        goal = self.goal()
        bound = self.f._add_rule(goal_id=goal["goal_id"])
        independent = self.f._add_rule()
        self.change(goal, "complete")
        self.assertEqual(self.tick()["fired"], 1)
        self.assertEqual(self.f.requests.intents[0].initiative_rule_id, independent["rule_id"])
        self.assertEqual(self.f._rule(bound["rule_id"])["fire_count"], 0)

    def test_paused_goal_does_not_wake_but_explicit_resume_restores_rule(self):
        goal = self.goal()
        self.f._add_rule(goal_id=goal["goal_id"])
        paused = self.change(goal, "paused")
        self.assertEqual(self.tick()["fired"], 0)
        self.change(paused, "active")
        self.assertEqual(self.tick(NOW + 2)["fired"], 1)

    def test_blocked_goal_can_wake_for_followup(self):
        goal = self.goal()
        self.f._add_rule(goal_id=goal["goal_id"])
        self.change(goal, "blocked")
        self.assertEqual(self.tick()["fired"], 1)

    def test_goal_id_is_not_cross_scope_authority(self):
        foreign = self.goal({**self.scope, "session_id": "another-session"})
        with self.assertRaisesRegex(InitiativeRuleError, "initiative_goal_missing"):
            self.f._add_rule(goal_id=foreign["goal_id"])
        self.assertEqual(self.f.service.list_rules(**self.scope, channel="qq_private"), [])

    def test_goal_changed_while_pending_is_guarded_and_superseded(self):
        goal = self.goal()
        rule = self.f._add_rule(goal_id=goal["goal_id"])
        self.assertEqual(self.tick()["fired"], 1)
        intent = self.f.requests.intents[0]
        self.change(goal, "cancelled")
        result = self.f.engine.initiative_wake_is_current(payload={
            "initiative_rule_id": rule["rule_id"], "initiative_fire": intent.initiative_fire},
            now_ts=NOW + 2, **self.scope)
        self.assertFalse(result["ok"])
        self.assertEqual(self.f._decisions()[0]["outcome"], "superseded")

    def test_unreadable_goal_keeps_pending_and_never_defaults_to_active(self):
        goal = self.goal()
        self.f._add_rule(goal_id=goal["goal_id"])
        self.tick()
        intent = self.f.requests.intents[0]
        with patch.object(self.goals, "get", side_effect=RuntimeError("unreadable")):
            result = self.f.engine.initiative_wake_is_current(payload={
                "initiative_rule_id": intent.initiative_rule_id, "initiative_fire": intent.initiative_fire},
                now_ts=NOW + 1, **self.scope)
        self.assertEqual(result["reason"], "initiative_goal_unreadable")
        pending = self.f.store.list_initiative_pending_fires(**self.scope, channel="qq_private")
        self.assertEqual(pending[0]["decision_id"], intent.initiative_fire["decision_id"])

    def test_missing_or_unavailable_goal_never_arms_a_bound_rule(self):
        with self.assertRaisesRegex(InitiativeRuleError, "initiative_goal_missing"):
            self.f._add_rule(goal_id="missing-goal")
        self.f.service.goal_service = None
        with self.assertRaisesRegex(InitiativeRuleError, "initiative_goal_unavailable"):
            self.f._add_rule(goal_id="missing-goal")

    def test_reconstructed_service_reads_persisted_binding_and_explicit_detach(self):
        goal = self.goal()
        rule = self.f._add_rule(goal_id=goal["goal_id"], wake_context={"conversation_ref": "private-host-only"})
        service = InitiativeRuleService(store=self.f.store, goal_service=self.goals)
        listed = service.list_rules(**self.scope, channel="qq_private")[0]
        self.assertEqual(listed["goal_id"], goal["goal_id"])
        self.assertEqual(listed["execution"], {})
        self.assertNotIn("private-host-only", str(listed))
        preserved = service.update_rule(**self.scope, channel="qq_private", rule_id=rule["rule_id"], execution={})
        self.assertEqual(preserved["goal_id"], goal["goal_id"])
        detached = service.update_rule(**self.scope, channel="qq_private", rule_id=rule["rule_id"], goal_id="")
        self.assertEqual(detached["goal_id"], "")
        self.change(goal, "complete")
        self.assertEqual(self.tick()["fired"], 1)

    def desktop(self):
        self.scope = dict(profile_user_id="master", session_id="desktop-session", character_pack_id="cecilia")
        refs = ConversationReferenceAuthority(Path(self.f._tmp.name) / "refs.key", instance_id="fixture")
        self.f.scheduler.conversation_refs = refs
        reference = refs.issue_desktop(**self.scope)
        self.f.service.set_enabled(**self.scope, channel="desktop_pet", enabled=True, now_ts=NOW - 1)
        return reference

    def add_desktop(self, **kwargs):
        return self.f.service.add_rule(**self.scope, channel="desktop_pet", reason="fixture reminder",
            trigger={"kind": "timer", "after_minutes": 1}, now_ts=NOW - 60, **kwargs)

    def test_desktop_due_rule_enters_original_turn_requests_and_settles_in_desktop_scope(self):
        reference = self.desktop()
        goal = self.goal()
        rule = self.add_desktop(goal_id=goal["goal_id"], wake_context={"conversation_ref": reference})
        self.assertEqual(self.tick()["fired"], 1)
        intent = self.f.requests.intents[0]
        self.assertEqual(intent.conversation_ref, reference)
        self.assertTrue(intent.requires_queue)
        self.assertEqual(intent.source, "host.initiative")
        self.assertEqual(intent.initiative_fire["channel"], "desktop_pet")
        payload = {"initiative_rule_id": rule["rule_id"], "initiative_fire": intent.initiative_fire}
        self.assertTrue(self.f.engine.initiative_wake_is_current(payload=payload, now_ts=NOW + 1, **self.scope)["ok"])
        result = self.f.engine._note_initiative_turn_outcome(payload=payload, now_ts=NOW + 2, **self.scope,
            delivery={"frame": {}, "send_result": {"ok": True}, "reply_messages": ["actual reply"], "final_frame_received": True})
        self.assertEqual(result["outcome"], "spoke")
        saved = self.f.store.get_initiative_rule(**self.scope, channel="desktop_pet", rule_id=rule["rule_id"])
        self.assertEqual((saved["state"], saved["fire_count"]), ("fired", 1))

    def test_desktop_signed_reference_cannot_retarget_another_scope(self):
        reference = self.desktop()
        self.scope = {**self.scope, "session_id": "other-desktop"}
        self.f.service.set_enabled(**self.scope, channel="desktop_pet", enabled=True, now_ts=NOW - 1)
        self.add_desktop(wake_context={"conversation_ref": reference})
        self.assertEqual(self.tick()["fired"], 0)
        self.assertEqual(self.f.requests.intents, [])

    def test_desktop_private_mapping_validates_memory_scope_without_retargeting_reference(self):
        reference = self.desktop()
        self.scope = {**self.scope, "session_id": "canonical-private"}
        observed = []
        def resolve(payload, *, character):
            observed.append((payload, character))
            self.assertEqual(payload["user_id"], "desktop-session")
            self.assertEqual(payload["_memory_desktop_ref"], reference)
            return SimpleNamespace(memory_identity=("master", "canonical-private"))
        self.f.engine.owner_private_policy = SimpleNamespace(resolve=resolve)
        self.f.service.set_enabled(**self.scope, channel="desktop_pet", enabled=True, now_ts=NOW - 1)
        self.add_desktop(wake_context={"conversation_ref": reference})
        self.assertEqual(self.tick()["fired"], 1)
        self.assertTrue(observed)
        self.assertEqual(self.f.requests.intents[0].conversation_ref, reference)

    def agent_fixture(self, *, busy=False):
        from tests.test_initiative_agent_handoff import bind_agent_runtime
        reference = self.desktop()
        parent = dict(self.scope)
        runtime, messages, agent_id = bind_agent_runtime(self.f, parent, reference)
        agent = AgentSessionScope(agent_id, "fixture", parent["profile_user_id"],
            parent["session_id"], parent["character_pack_id"], conversation_ref=reference)
        self.scope = agent.memory_coordinates
        self.f.service.set_enabled(**self.scope, channel="desktop_pet", enabled=True, now_ts=NOW - 1)
        if busy:
            from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
            messages.send(AgentMessageRequest(message_id="busy-human", sender="human", sender_id="desktop:master",
                recipient="subagent", recipient_agent_id=agent_id, body="Human work",
                scope=AgentMessageScope(**parent, channel="desktop_pet", actor_stable_id="desktop:master")))
        calls = []
        original = messages.send
        def send(request, **kwargs):
            result = original(request, **kwargs)
            if result.get("ok"):
                calls.append(request)
            return result
        messages.send = send
        return agent, calls

    def test_working_agent_uses_own_goal_scope_and_real_parent_actor(self):
        agent, calls = self.agent_fixture()
        goal = self.goal()
        context = ToolExecutionContext(profile_user_id=agent.parent_profile_user_id,
            session_id=agent.parent_session_id, character_pack_id=agent.parent_character_pack_id,
            client_mode="desktop_pet", now_ts=NOW - 60, visual_payload={}, agent_session=agent,
            request_context={"actor_stable_id": "desktop:actual-owner", "actor_profile_user_id": "master",
                             "authorization_profile_user_id": "master"})
        handler = InitiativeRuleToolHandler(service=self.f.service)
        result = handler.execute(call={"action": "add", "trigger": {"kind": "timer", "after_minutes": 1},
            "reason": "fixture", "goal_id": goal["goal_id"]}, context=context)
        self.assertIn('"ok": true', result.followup_context)
        self.assertEqual(self.tick()["fired"], 1)
        self.assertEqual(len(calls), 1)
        request = calls[0]
        self.assertEqual(request.sender, "host")
        self.assertEqual(request.scope.actor_stable_id, "desktop:actual-owner")
        self.assertEqual(request.scope.session_id, agent.parent_session_id)
        self.assertEqual(request.recipient_agent_id, agent.agent_id)
        self.assertEqual(request.input_record["initiative_fire"]["channel"], "desktop_pet")
        self.assertEqual(self.f.requests.intents, [])

    def test_busy_working_agent_is_not_steered_or_interrupted(self):
        agent, calls = self.agent_fixture(busy=True)
        self.add_desktop(wake_context={"agent_id": agent.agent_id,
            "parent_coordinates": agent.parent_coordinates, "conversation_ref": agent.conversation_ref,
            "actor_stable_id": "desktop:master"})
        self.assertEqual(self.tick()["fired"], 0)
        self.assertEqual(calls, [])

    def test_pending_agent_job_reads_only_exact_id_and_parent_owner(self):
        agent, calls = self.agent_fixture()
        self.add_desktop(wake_context={"agent_id": agent.agent_id,
            "parent_coordinates": agent.parent_coordinates, "conversation_ref": agent.conversation_ref,
            "actor_stable_id": "desktop:master"})
        self.assertEqual(self.tick()["fired"], 1)
        observed = []
        def get(job_id, *, owner):
            observed.append((job_id, owner.profile_user_id, owner.session_id))
            return SimpleNamespace(status="unknown")
        self.f.engine.host_subagent_jobs.store.get = get
        pending = self.f.store.list_initiative_pending_fires(**self.scope, channel="desktop_pet")[0]
        self.assertTrue(self.f.scheduler._is_waiting({**self.scope, "channel": "desktop_pet"}, pending, NOW + 901))
        self.assertEqual(observed, [(pending["item_id"].removeprefix("initiative-job:"),
            agent.parent_profile_user_id, agent.parent_session_id)])
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
