"""Agent memory/project isolation must not change the human's channel grants."""
from dataclasses import asdict, replace
from types import SimpleNamespace
import unittest

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.memcore_integration.retrieval.access import MemoryReadPolicy
from companion_v01.project_workspaces.contracts import ProjectWorkspaceScope
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.jobs.agent_sessions import restore_session, session_payload
from companion_v01.jobs.contracts import HostJobOwner


class AgentSessionScopeTests(unittest.TestCase):
    def setUp(self):
        self.parent = ToolExecutionContext("guest", "qq_pri_555", 0, {}, character_pack_id="akane")
        self.agent = AgentSessionScope("subagent_a", "小樱", "guest", "qq_pri_555", "akane")
        self.context = replace(self.parent, agent_session=self.agent)
        self.policy = MemoryReadPolicy(store=None, bot_id="b", master_qq="12345",
                                      enabled=lambda: True, resolve_origin=lambda _: None, key=b"a" * 32)

    def test_memory_default_is_agent_but_channel_identity_is_unchanged(self):
        target, _, error = self.policy.prepare(context=self.context, call={}, tool="browse_memory")
        self.assertIsNone(error)
        self.assertEqual((target.profile_user_id, target.session_id, target.character_pack_id),
                         ("subagent_a", "subagent_a", ""))
        self.assertEqual((self.context.profile_user_id, self.context.session_id, self.context.character_pack_id),
                         ("guest", "qq_pri_555", "akane"))

    def test_agent_does_not_gain_cross_conversation_permission(self):
        _, _, error = self.policy.prepare(context=self.context, call={"conversation": "master"}, tool="browse_memory")
        self.assertEqual(error["status"], "forbidden")

    def test_old_job_scope_restores_history_and_writes_only_current_scope_fields(self):
        retired_settings = {"activity_read_only": True, "activity_duration_seconds": 300,
                            "activity_timing_key": "old-clock", "initiative_decision_id": "old-decision"}
        legacy = {**asdict(self.agent), "activity_kind": "bilibili", **retired_settings}
        job = SimpleNamespace(payload={"agent_session": legacy}, owner=HostJobOwner("guest", "qq_pri_555"),
                              character_pack_id="akane")
        restored = restore_session(job)
        self.assertEqual(restored.activity_kind, "bilibili")
        self.assertEqual(restored.parent_coordinates, self.agent.parent_coordinates)
        current = session_payload(replace(self.context, agent_session=restored))["agent_session"]
        self.assertFalse(set(current) & retired_settings.keys())
        self.assertEqual(job.payload["agent_session"], legacy, "Reading history must not rewrite the stored scope")
        for key in ("parent_profile_user_id", "parent_session_id", "parent_character_pack_id"):
            with self.subTest(key=key):
                job.payload = {"agent_session": {**legacy, key: "someone-else"}}
                with self.assertRaisesRegex(ValueError, "agent_job_scope_mismatch"):
                    restore_session(job)
        job.payload = {"agent_session": {**legacy, "unrecognized_setting": True}}
        with self.assertRaises(TypeError):
            restore_session(job)

    def test_cursor_cannot_move_between_agents_or_back_to_parent(self):
        saved = {"profile": "subagent_a", "session": "subagent_a", "character": "",
                 "actor": "local:guest:qq_pri_555"}
        self.assertTrue(self.policy._cursor_matches(saved, self.context))
        other = replace(self.context, agent_session=replace(self.agent, agent_id="subagent_b"))
        self.assertFalse(self.policy._cursor_matches(saved, other))
        self.assertFalse(self.policy._cursor_matches(saved, self.parent))

    def test_project_selection_is_agent_scoped_but_catalog_grants_remain(self):
        scope = ProjectWorkspaceScope("user", "555", "qq:555", "qq_group_shared_87")
        agent = scope.for_agent("subagent_a")
        self.assertNotEqual(scope.selection_key, agent.selection_key)
        self.assertNotEqual(agent.selection_key, scope.for_agent("subagent_b").selection_key)
        self.assertEqual((agent.owner_kind, agent.owner_id, agent.actor_scope),
                         (scope.owner_kind, scope.owner_id, scope.actor_scope))
        # Group members share this Agent's choice, without sharing catalog grants.
        other_member = replace(scope, owner_id="777", actor_scope="qq:777").for_agent("subagent_a")
        self.assertEqual(agent.selection_key, other_member.selection_key)
