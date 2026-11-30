"""Shared child visibility must never share a caller's frozen execution grants."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.subagents.contracts import SubagentRunResult
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.agent.subagents.policy import is_subagent_operator
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope, AgentMessageService
from companion_v01.conversation.intents import HostTurnResult
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.subagent import ManageSubagentsToolHandler
from tests import test_host_subagent_jobs as fixtures


class SharedSubagentRunsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = HostJobStore(self.root / "jobs.db")
        self.owner = HostJobOwner("group", "qq_group_shared_303")
        self.scope = dict(owner=self.owner, character_pack_id="cecilia", channel="qq_text")

    def build(self, runner, *, background=None):
        if background is None:
            background = BackgroundTaskRunner({"subagents": 3})
            self.addCleanup(background.close)
        self.runtime = HostSubagentJobRuntime(store=self.store, providers=fixtures._providers(runner),
            provider_name="in_process", background_tasks=background,
            memory_deleter=lambda *args, **kwargs: {"ok": True})
        self.addCleanup(self.runtime.request_shutdown)
        return background

    def submit(self, key, actor, *, agent_id="", allowed=("web_search",), operator=False):
        result = self.runtime.submit(**self.scope, task=key, label="共享开发伙伴", agent_id=agent_id,
            working_directory=str(self.root), conversation_ref="ref", allowed_tools=allowed,
            execution_context={"client_mode": "qq_text", "actor_stable_id": actor,
                "authorization_profile_user_id": actor},
            idempotency_key=key, message_id=key, sender_kind="human", sender_id=actor,
            allow_other_actor=operator)
        self.assertTrue(result["ok"], result)
        return result

    def test_other_actor_waits_and_never_enters_privileged_active_run(self):
        entered, release, other_entered = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        runs, pending, active = [], {}, set()
        guard = threading.Lock()

        def run(request, **kwargs):
            with guard:
                self.assertNotIn(request.child_session_id, active)
                active.add(request.child_session_id)
                runs.append(request)
            if request.task == "owner-start":
                entered.set()
                self.assertTrue(release.wait(5))
            elif request.task == "independent-child":
                other_entered.set()
            pending[request.task] = self.store.pending_subagent_inputs(request.run_id, owner=self.owner)
            with guard:
                active.remove(request.child_session_id)
            return SubagentRunResult("succeeded", request.child_session_id, summary="done")

        background = self.build(run)
        first = self.submit("owner-start", "qq:1", allowed=("run_command", "web_search"))
        self.assertTrue(entered.wait(3))
        child = first["agent_id"]
        second = self.submit("member-start", "qq:2", agent_id=child)
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertEqual(self.store.get(second["job_id"], owner=self.owner).status, "queued")
        member_followup = self.submit("member-followup", "qq:2", agent_id=child)
        self.assertEqual(member_followup["job_id"], second["job_id"])
        owner_followup = self.submit("owner-followup", "qq:1", agent_id=child)
        self.assertEqual(owner_followup["job_id"], first["job_id"])
        operator_followup = self.submit("operator-followup", "qq:9", agent_id=child, operator=True)
        self.assertEqual(operator_followup["job_id"], first["job_id"])
        self.assertEqual(self.runtime.session(child, **self.scope)["job_id"], first["job_id"])
        # An unrelated child still runs while the first child's head is blocked.
        self.submit("independent-child", "qq:3")
        self.assertTrue(other_entered.wait(3))
        release.set()
        self.assertTrue(background.wait_idle(lane="subagents", timeout=5))
        self.assertEqual([r.task for r in runs if r.child_session_id == child], ["owner-start", "member-start"])
        self.assertEqual([p["task"] for p in pending["owner-start"]], ["owner-followup", "operator-followup"])
        self.assertEqual([p["task"] for p in pending["member-start"]], ["member-followup"])
        member = next(r for r in runs if r.task == "member-start")
        self.assertEqual(member.allowed_tools, ("web_search",))
        self.assertEqual(member.execution_context["authorization_profile_user_id"], "qq:2")

    def test_owner_can_append_without_upgrading_the_members_frozen_authority(self):
        from companion_v01.agent.subagents.inputs import session_payload
        from companion_v01.tools.handlers.management_permissions import can_manage_extensions
        from companion_v01.tools.execution.permissions import _satellite_channel_rejection
        from companion_v01.tools.protocol.invocation import ToolInvocation
        captured = []

        def run(request, **kwargs):
            config = SimpleNamespace(scope=SimpleNamespace(agent_id=request.child_session_id), recovery_context={})
            payload = session_payload(request, config)
            context = ToolExecutionContext("master", "group", 0, {}, client_mode="qq_text", request_context=payload)
            self.assertFalse(can_manage_extensions(context))
            self.assertIsNotNone(_satellite_channel_rejection(SimpleNamespace(capability_id="desktop_context_snapshot"),
                ToolInvocation("desktop_context_snapshot"), payload))
            captured.extend(self.store.pending_subagent_inputs(request.run_id, owner=self.owner))
            return SubagentRunResult("succeeded", request.child_session_id, summary="done")

        self.build(run, background=fixtures._HoldingBackgroundTasks())
        with patch("config.MASTER_QQ", "9"):
            member = self.submit("member-start", "qq:2")
            before = dict(self.store.get(member["job_id"], owner=self.owner).payload)
            owner = self.submit("owner-followup", "qq:9", agent_id=member["agent_id"], operator=True)
            self.assertEqual(owner["job_id"], member["job_id"])
            self.assertEqual(self.store.get(member["job_id"], owner=self.owner).payload, before)
            self.runtime._run(member["job_id"])
        self.assertEqual([item["task"] for item in captured], ["owner-followup"])
        self.assertEqual(self.store.get(member["job_id"], owner=self.owner).status, "succeeded")

    def test_shared_reads_keep_parent_channel_character_and_bot_boundaries(self):
        self.build(lambda request, **kwargs: SubagentRunResult("succeeded", request.child_session_id),
                   background=fixtures._HoldingBackgroundTasks())
        admitted = self.submit("create", "qq:1")
        child = admitted["agent_id"]
        self.assertEqual(self.store.list_subagents(**self.scope)["agents"][0]["agent_id"], child)
        self.assertTrue(self.runtime.session(child, **self.scope)["ok"])
        for override in ({"owner": HostJobOwner("group", "qq_group_shared_404")},
                         {"character_pack_id": "akane"}, {"channel": "desktop_pet"}):
            self.assertFalse(self.runtime.history(child, **{**self.scope, **override})["ok"])
        other_bot = HostJobStore(self.root / "other-bot.db")
        self.assertEqual(other_bot.list_subagents(**self.scope)["agents"], [])
        denied = self.runtime.delete(child, actor_id="qq:2", **self.scope)
        self.assertEqual(denied["reason"], "subagent_control_not_authorized")

    def test_question_uses_exact_running_job_even_when_another_actor_is_queued(self):
        self.build(lambda request, **kwargs: SubagentRunResult("succeeded", request.child_session_id),
                   background=fixtures._HoldingBackgroundTasks())
        first = self.submit("first", "qq:1")
        second = self.submit("second", "qq:2", agent_id=first["agent_id"])
        scope = AgentMessageScope(self.owner.profile_user_id, self.owner.session_id,
            character_pack_id="cecilia", channel="qq_text", actor_stable_id="qq:1", run_id=first["job_id"])
        from tests.test_agent_messages import _Engine
        engine = _Engine(self.store)
        service = AgentMessageService(engine=engine, subagent_jobs=self.runtime)
        with patch.object(service, "submit_host_turn", return_value=HostTurnResult(True, "queued", item_id="inbox")):
            asked = service.send(AgentMessageRequest("question", "subagent", first["agent_id"], "parent_model",
                                                    "Which file?", scope))
        self.assertTrue(asked["ok"], asked)
        stored = self.store.subagent_question_record("question", owner=self.owner, agent_id=first["agent_id"])
        self.assertEqual(stored["job"].job_id, first["job_id"])
        self.assertNotEqual(stored["job"].job_id, second["job_id"])
        answered = service.send(AgentMessageRequest("answer", "parent_model", "parent_model", "subagent",
            "Use src/main.py.", scope, recipient_agent_id=first["agent_id"], reply_to="question"))
        self.assertTrue(answered["ok"], answered)
        self.assertEqual((self.store.get(second["job_id"], owner=self.owner).checkpoint or {}).get("agent_questions", []), [])

    def test_sealed_input_and_failed_scheduler_do_not_lose_later_actors(self):
        holding = fixtures._HoldingBackgroundTasks()
        self.build(lambda request, **kwargs: SubagentRunResult("succeeded", request.child_session_id, summary="done"), background=holding)
        first = self.submit("first", "qq:1")
        self.assertTrue(self.store.seal_subagent_inputs(first["job_id"], owner=self.owner))
        second = self.submit("late", "qq:1", agent_id=first["agent_id"])
        third = self.submit("third", "qq:3", agent_id=first["agent_id"])
        original_submit = holding.submit
        def schedule(**kwargs):
            if kwargs["args"] == (second["job_id"],):
                raise RuntimeError("scheduler fixture failure")
            return original_submit(**kwargs)
        with patch.object(holding, "submit", side_effect=schedule):
            self.runtime._run(first["job_id"])
        failed = self.store.get(second["job_id"], owner=self.owner)
        self.assertEqual(failed.last_error, "subagent_scheduler_failed")
        self.assertEqual(holding.calls[-1]["args"], (third["job_id"],))
        self.runtime._run(third["job_id"])
        self.assertEqual(self.store.get(third["job_id"], owner=self.owner).status, "succeeded")

    def test_operator_comes_from_actual_owner_policy(self):
        engine = SimpleNamespace(owner_private_policy=SimpleNamespace(master_qq="123"))
        self.assertTrue(is_subagent_operator(engine, channel="qq_text", actor_id="qq:123"))
        self.assertFalse(is_subagent_operator(engine, channel="qq_text", actor_id="qq:456"))
        self.assertFalse(is_subagent_operator(engine, channel="desktop_pet", actor_id="qq:123"))
        self.assertFalse(is_subagent_operator(SimpleNamespace(), channel="qq_text", actor_id="qq:123"))

    def test_cancelled_successor_does_not_hide_an_active_head_or_unlock_project(self):
        self.build(lambda request, **kwargs: SubagentRunResult("succeeded", request.child_session_id, summary="done"),
                   background=fixtures._HoldingBackgroundTasks())
        first = self.submit("first", "qq:1")
        second = self.submit("second", "qq:2", agent_id=first["agent_id"])
        self.assertTrue(self.runtime.control(second["job_id"], owner=self.owner, action="stop")["ok"])
        self.assertTrue(self.runtime.management_access(first["agent_id"], **self.scope, actor_id="qq:1")["ok"])
        rebound = self.store.rebind_subagent_project(first["agent_id"], owner=self.owner,
                                                    working_directory=str(self.root / "another"))
        self.assertEqual(rebound["reason"], "subagent_project_busy")

    def test_main_model_can_list_shared_children_without_inheriting_shell_or_delete_rights(self):
        from tests.test_capability_adapter_mcp_orchestration import build_engine
        self.build(lambda request, **kwargs: SubagentRunResult("succeeded", request.child_session_id, summary="done"),
                   background=fixtures._HoldingBackgroundTasks())
        created = self.submit("first", "qq:1")
        engine = build_engine(self.root)
        handler = ManageSubagentsToolHandler(runtime=self.runtime, engine=engine)
        engine.tool_handlers["manage_subagents"] = handler
        selected = engine._resolve_capability_selection(client_context=engine._resolve_client_protocol_context(
            {"client_mode": "qq_text"}), profile_user_id=self.owner.profile_user_id,
            session_id=self.owner.session_id, authorization_profile_user_id="member")
        self.assertIn("manage_subagents", selected.tool_names)
        self.assertNotIn("run_command", selected.tool_names)
        context = ToolExecutionContext(self.owner.profile_user_id, self.owner.session_id, 1, {},
            character_pack_id="cecilia", client_mode="qq_text", request_context={"actor_stable_id": "qq:2"})
        listing = handler.execute(call={"type": "manage_subagents", "action": "list"}, context=context)
        self.assertIn(created["agent_id"], listing.followup_context)
        deletion = handler.execute(call={"type": "manage_subagents", "action": "delete", "agent_ids": [created["agent_id"]]},
                                   context=context)
        self.assertIn("subagent_control_not_authorized", deletion.followup_context)

    def register(self):
        value = self.runtime.register(**self.scope, label="小白", actor_id="qq:1",
            idempotency_key="register-one", conversation_ref="ref", working_directory=str(self.root))
        self.assertTrue(value["ok"], value)
        return value["agent_id"]

    def test_name_only_registration_is_durable_idle_and_not_a_model_run(self):
        calls = []
        def runner(request, **kwargs):
            calls.append(request)
            return SubagentRunResult("succeeded", request.child_session_id, summary="第一条答复")
        holding = self.build(runner, background=fixtures._HoldingBackgroundTasks())
        child = self.register()
        self.assertEqual(self.register(), child)
        self.assertEqual(holding.calls, [])
        self.assertEqual(calls, [])
        self.store = HostJobStore(self.root / "jobs.db")
        self.runtime.store = self.store
        view = self.runtime.session(child, **self.scope)
        self.assertEqual(view["status"], "idle")
        self.assertEqual(view["reply"]["text"], "")
        self.assertEqual(self.runtime.history(child, **self.scope)["total"], 0)
        self.assertEqual(self.store.list_subagents(**self.scope)["agents"][0]["label"], "小白")
        self.assertEqual(self.store.pending_job_ids(capability_source="subagent"), [])
        job = self.store.subagent_record(child, **self.scope)["job"]
        self.assertEqual(job.capability_source, "subagent_session")
        self.assertEqual(job.completion_status, "silent")
        self.assertTrue(self.runtime.management_access(child, actor_id="qq:1", **self.scope)["ok"])
        self.assertTrue(self.store.rebind_subagent_project(child, owner=self.owner,
            working_directory=str(self.root), project_id="proj-1")["ok"])
        first = self.submit("first real input", "qq:2", agent_id=child)
        self.assertEqual(len(holding.calls), 1)
        self.runtime._run(first["job_id"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].task, "first real input")
        self.assertEqual(calls[0].label, "小白")
        self.assertEqual(calls[0].execution_context["actor_stable_id"], "qq:2")
        self.assertEqual(self.runtime.history(child, **self.scope)["total"], 1)

    def test_unused_session_can_be_deleted_without_report_or_model(self):
        holding = self.build(lambda request, **kwargs: None, background=fixtures._HoldingBackgroundTasks())
        child = self.register()
        self.assertEqual(self.runtime.delete(child, actor_id="qq:2", **self.scope)["reason"], "subagent_control_not_authorized")
        self.assertTrue(self.runtime.delete(child, actor_id="qq:1", **self.scope)["ok"])
        self.assertEqual(self.store.list_subagents(**self.scope)["agents"], [])
        self.assertEqual(holding.calls, [])
        retry = self.runtime.register(**self.scope, label="小白", actor_id="qq:1", idempotency_key="register-one",
            conversation_ref="ref", working_directory=str(self.root))
        self.assertEqual(retry["reason"], "subagent_deleted")
