"""Reversible session visibility through real Jobs + model tools; no live services."""
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.subagent import ManageSubagentsToolHandler
from tests.test_host_subagent_jobs import _HoldingBackgroundTasks, _providers


class SubagentArchivingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "jobs.db"
        self.store = HostJobStore(self.path)
        self.owner = HostJobOwner("owner", "parent")
        self.scope = dict(owner=self.owner, character_pack_id="cecilia", channel="desktop_pet")
        self.runtime = HostSubagentJobRuntime(store=self.store, providers=_providers(self.unexpected_model_call),
            provider_name="in_process", background_tasks=_HoldingBackgroundTasks(),
            memory_deleter=self.unexpected_memory_delete)
        self.engine = SimpleNamespace(owner_private_policy=SimpleNamespace(master_qq="123"))
        self.handler = ManageSubagentsToolHandler(runtime=self.runtime, engine=self.engine)
        self.context = ToolExecutionContext("owner", "parent", 1, {}, character_pack_id="cecilia",
            client_mode="desktop_pet", request_context={"actor_stable_id": "desktop:owner"})

    def unexpected_model_call(self, *_args, **_kwargs):
        self.fail("visibility edits must never invoke the model")

    def unexpected_memory_delete(self, *_args, **_kwargs):
        self.fail("visibility edits must never delete memory")

    def register(self, key, **overrides):
        return self.runtime.register(**{**self.scope, "label": key, "actor_id": "desktop:owner",
            "idempotency_key": key, "conversation_ref": "ref", **overrides})["agent_id"]

    def call(self, action, **kwargs):
        result = self.handler.execute(call=dict(type="manage_subagents", action=action, **kwargs), context=self.context)
        return json.loads(result.followup_context)

    def test_archive_restore_are_idempotent_no_job_report_or_memory_mutations(self):
        agent = self.register("running")
        admitted = self.runtime.submit(**self.scope, agent_id=agent, task="work", tool_call_id="work",
            conversation_ref="ref", execution_context={"actor_stable_id": "desktop:owner"})
        job_id = admitted["job_id"]
        claim = self.store.claim(job_id, worker_id="fixture")
        self.assertTrue(claim["ok"], claim)
        before = asdict(self.store.get(job_id, owner=self.owner))
        artifact = Path(self.temp.name) / "keep.txt"
        artifact.write_text("keep", encoding="utf-8")
        for _ in range(2):
            report = self.call("archive", agent_ids=[agent])
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["results"][0]["status"], "archived")
        self.assertEqual(self.call("list")["agents"], [])
        self.assertTrue(self.call("view", agent_id=agent)["archived"])
        self.assertEqual(before, asdict(self.store.get(job_id, owner=self.owner)))
        self.assertTrue(artifact.exists())
        self.assertEqual(self.runtime.delete(agent, **self.scope, actor_id="desktop:owner")["reason"],
                         "subagent_stop_before_delete")
        self.assertTrue(self.call("restore", agent_ids=["running"])["ok"])
        self.assertTrue(self.call("restore", agent_ids=[agent])["ok"])
        self.assertFalse(self.call("view", agent_id=agent)["archived"])
        self.assertEqual(self.call("list")["agents"][0]["agent_id"], agent)
        self.assertEqual(before, asdict(self.store.get(job_id, owner=self.owner)))

    def test_unconsumed_completed_and_paused_jobs_can_archive_without_settling(self):
        for status in ("queued", "succeeded", "paused"):
            with self.subTest(status=status):
                agent = self.register(status)
                admitted = self.runtime.submit(**self.scope, agent_id=agent, task="work", tool_call_id=status,
                    conversation_ref="ref", execution_context={"actor_stable_id": "desktop:owner"})
                job_id = admitted["job_id"]
                if status == "succeeded":
                    claimed = self.store.claim(job_id, worker_id="fixture")
                    self.store.succeed(job_id, claim_token=claimed["claim_token"], result_summary="Unread report")
                elif status == "paused":
                    self.assertTrue(self.store.control(job_id, owner=self.owner, action="pause")["ok"])
                before = asdict(self.store.get(job_id, owner=self.owner))
                self.assertEqual(before["status"], status)
                self.assertTrue(self.call("archive", agent_ids=[agent])["ok"])
                self.assertEqual(before, asdict(self.store.get(job_id, owner=self.owner)))
                self.assertFalse(before["model_consumed_by"])
                expected = "subagent_report_not_consumed" if status == "succeeded" else "subagent_stop_before_delete"
                self.assertEqual(self.runtime.delete(agent, **self.scope, actor_id="desktop:owner")["reason"], expected)

    def test_working_agent_context_archives_parent_collection_not_own_memory_scope(self):
        agent = self.register("target")
        working = self.register("working")
        scope = AgentSessionScope(working, "working", "owner", "parent", "cecilia")
        self.context = ToolExecutionContext("owner", "parent", 1, {}, character_pack_id="cecilia",
            client_mode="desktop_pet", request_context={"actor_stable_id": "desktop:owner"}, agent_session=scope)
        self.assertEqual(self.context.memory_coordinates["session_id"], working)
        self.assertTrue(self.call("archive", agent_ids=[agent])["ok"])
        self.assertTrue(self.store.agent_view_preferences(**self.scope)[agent]["archived"])
        self.assertEqual(self.store.agent_view_preferences(owner=HostJobOwner(working, working),
            character_pack_id="", channel="desktop_pet"), {})

    def test_filter_happens_before_limit_and_cursor_no_empty_or_lost_pages(self):
        visible = [self.register(f"visible-{n}") for n in range(5)]
        for n in range(55):
            agent = self.register(f"hidden-{n}")
            self.store.set_agent_view_preference(**self.scope, agent_id=agent, archived=True)
        received, cursor = [], 0
        while True:
            page = self.call("list", cursor=cursor, limit=2)
            self.assertTrue(page["agents"])
            received.extend(item["agent_id"] for item in page["agents"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(received, list(reversed(visible)))
        all_ids, cursor = [], 0
        while True:
            page = self.call("list", cursor=cursor, limit=50, include_archived=True)
            all_ids.extend(item["agent_id"] for item in page["agents"])
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual(len(set(all_ids)), 60)
        reopened = HostJobStore(self.path)
        self.assertEqual([item["agent_id"] for item in reopened.list_subagents(**self.scope)["agents"]], received)

    def test_batch_deduplicates_aliases_and_invalid_target_does_not_mutate_batch(self):
        first, second = self.register("one"), self.register("two")
        report = self.call("archive", agent_ids=[first, "one", second, second])
        self.assertEqual(len(report["results"]), 2)
        self.assertTrue(report["ok"])
        self.assertTrue(self.call("restore", agent_ids=[first, second])["ok"])
        denied = self.call("archive", agent_ids=[first, "unknown"])
        self.assertFalse(denied["ok"])
        self.assertFalse(self.call("view", agent_id=first)["archived"])
        other = self.register("foreign", owner=HostJobOwner("other", "parent"))
        self.assertFalse(self.call("archive", agent_ids=[other])["ok"])
        self.assertEqual(len(self.call("list")["agents"]), 2)

    def test_archived_names_still_participate_in_ambiguity_and_resume(self):
        one, two = self.register("one"), self.register("two")
        self.store.set_agent_view_preference(**self.scope, agent_id=one, label="duplicate", archived=True)
        self.store.set_agent_view_preference(**self.scope, agent_id=two, label="duplicate")
        resolved = self.runtime.resolve_target("duplicate", **self.scope)
        self.assertEqual(resolved["reason"], "subagent_target_ambiguous")
        self.assertEqual({row["agent_id"] for row in resolved["candidates"]}, {one, two})
        self.assertTrue(self.call("restore", agent_ids=[one])["ok"])
        self.assertTrue(self.runtime.set_archived(one, **self.scope, archived=True)["ok"])
        self.assertTrue(self.runtime.submit(**self.scope, agent_id=one, task="continue", tool_call_id="continue",
            conversation_ref="ref", execution_context={"actor_stable_id": "desktop:owner"})["ok"])
        self.assertTrue(self.runtime.session(one, **self.scope)["archived"])

    def test_qq_archive_requires_real_actor_or_owner_not_stopped_or_consumed(self):
        scope = {**self.scope, "channel": "qq_text"}
        agent = self.register("qq", channel="qq_text", actor_id="qq:456")
        for actor in ("", "qq:789"):
            self.assertEqual(self.runtime.set_archived(agent, **scope, archived=True, actor_id=actor)["reason"],
                             "subagent_control_not_authorized")
        for actor in ("qq:456", "qq:123"):
            self.context = ToolExecutionContext("owner", "parent", 1, {}, character_pack_id="cecilia",
                client_mode="qq_text", request_context={"actor_stable_id": actor})
            self.assertTrue(self.call("archive", agent_ids=[agent])["ok"])
            self.assertTrue(self.call("restore", agent_ids=[agent])["ok"])
        for overrides in ({"owner": HostJobOwner("owner", "other")}, {"character_pack_id": "other"},
                          {"channel": "desktop_pet"}):
            self.assertEqual(self.runtime.set_archived(agent, **{**scope, **overrides}, archived=True,
                actor_id="qq:123", operator=True)["reason"], "subagent_not_found")

    def test_schema_rejects_missing_targets_wrong_action_fields_and_boolean_types(self):
        for value in (
            {"action": "archive"}, {"action": "restore", "agent_ids": []},
            {"action": "archive", "agent_ids": ["one"], "include_archived": True},
            {"action": "list", "include_archived": "true"},
            {"action": "history", "agent_id": "one", "include_archived": True},
            {"action": "archive", "agent_ids": ["one"] * 51},
            {"action": "archive", "agent_ids": ["bad\0id"]},
        ):
            with self.subTest(value=value):
                self.assertIsNone(self.handler.normalize_call({"type": "manage_subagents", **value}))
        self.assertIsNotNone(self.handler.normalize_call({"type": "manage_subagents", "action": "archive", "agent_ids": ["one"]}))


if __name__ == "__main__":
    unittest.main()
