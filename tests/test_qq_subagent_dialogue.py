"""QQ direct conversation with one persistent child agent."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.subagents.driver import EngineSubagentDriver
from companion_v01.channels.qq.commands.parser import resolve_qq_command
from companion_v01.channels.qq.commands.subagents import (
    QQSubagentCommands,
    parse_subagent_command_args,
    subagent_usage_reply,
)
from companion_v01.channels.qq.preferences import QQSessionPreferences
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.turns.queue import QQSessionQueue
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.agent.subagents.providers import InProcessSubagentProvider, SubagentProviderRegistry
from tests.test_qq_voice_delivery import FakeQQGateway
from tests import test_host_subagent_jobs as job_fixtures
from tests import test_subagent_engine as fixtures


OWNER = HostJobOwner("master", "qq_pri_10001")


def _preferences(path=None):
    return QQSessionPreferences(state_path=path, default_character_pack_id=lambda: "cecilia",
                                default_reply_mode=lambda: "text")


class SubagentCommandParsingTests(unittest.TestCase):
    def test_every_documented_form_parses(self):
        cases = {
            "": {"action": "list", "cursor": 0},
            "列表": {"action": "list", "cursor": 0},
            "列表 20": {"action": "list", "cursor": 20},
            "新建 开发伙伴 先看下这个失败测试": {"action": "create", "label": "开发伙伴",
                                     "text": "先看下这个失败测试"},
            "新建 开发伙伴": {"action": "create", "label": "开发伙伴", "text": ""},
            "开发伙伴 帮我核对缓存": {"action": "talk", "target": "开发伙伴", "text": "帮我核对缓存"},
            "subagent_" + "a" * 32 + " 继续": {"action": "talk", "target": "subagent_" + "a" * 32,
                                          "text": "继续"},
            "状态 开发伙伴": {"action": "status", "target": "开发伙伴"},
            "查看 开发伙伴": {"action": "history", "target": "开发伙伴", "cursor": 0},
            "查看 开发伙伴 2": {"action": "history", "target": "开发伙伴", "cursor": 2},
            "项目 开发伙伴": {"action": "project", "target": "开发伙伴", "project_id": ""},
            "项目 开发伙伴 proj_9": {"action": "project", "target": "开发伙伴", "project_id": "proj_9"},
            "停止 开发伙伴": {"action": "stop", "target": "开发伙伴"},
            "删除 开发伙伴": {"action": "delete", "target": "开发伙伴"},
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                self.assertEqual(parse_subagent_command_args(args), expected)

    def test_incomplete_or_invalid_forms_are_refused_locally(self):
        for args in ("新建", "状态", "查看", "项目", "开发伙伴", "列表 abc",
                     "查看 开发伙伴 x"):
            with self.subTest(args=args):
                self.assertIsNone(parse_subagent_command_args(args))

    def test_the_real_qq_parser_reaches_the_subagent_command(self):
        resolved = resolve_qq_command("/子代理 列表")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.definition.name, "子代理")
        self.assertEqual(resolved.payload, {"action": "list", "cursor": 0})
        self.assertFalse(resolved.error)
        invalid = resolve_qq_command("/子代理 新建")
        self.assertTrue(invalid.error)
        self.assertIn("用法", invalid.error)

    def test_usage_lists_every_supported_form(self):
        usage = subagent_usage_reply()
        for token in ("列表", "新建", "状态", "查看", "项目", "停止", "删除"):
            self.assertIn(token, usage)


def _context(**overrides) -> QQMessageContext:
    values = dict(should_respond=True, reason="qq_command", is_group=False, target_id=10001,
                  user_id=10001, session_id="qq_pri_10001", profile_user_id="master",
                  clean_message="/子代理 列表", character_pack_id="cecilia", reply_mode="text",
                  source_message_id="m-1")
    values.update(overrides)
    return QQMessageContext(**values)


class QQSubagentCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = HostJobStore(self.root / "jobs.db")
        self.background = job_fixtures._HoldingBackgroundTasks()
        self.runtime = HostSubagentJobRuntime(
            store=self.store,
            providers=job_fixtures._providers(lambda request, **kwargs: fixtures.agent_result(
                fixtures.response({"status": "succeeded", "summary": "Finished."}))),
            provider_name="in_process",
            background_tasks=self.background,
            memory_deleter=lambda agent_id, **kwargs: {"ok": True, "status": "deleted"},
        )
        self.engine = SimpleNamespace(host_subagent_jobs=self.runtime, tool_handlers={})
        self.preferences = _preferences(self.root / "qq.json")
        self.commands = QQSubagentCommands(engine=self.engine, preferences=self.preferences, master_qq="10001")

    def admit(self, *, label="开发伙伴", channel="qq_text", character="cecilia", task="First.",
              actor="qq:10001"):
        admitted = self.runtime.submit(
            owner=OWNER, task=task, label=label, working_directory=str(self.root),
            allowed_tools=("project_inspect",), conversation_ref="ref", character_pack_id=character,
            channel=channel, execution_context={"client_mode": channel, "actor_stable_id": actor},
            idempotency_key="spawn-1", tool_call_id="spawn-1")
        self.assertTrue(admitted["ok"], admitted)
        return admitted["agent_id"]

    def test_list_shows_names_and_continue_hint(self):
        agent_id = self.admit()
        result = self.commands.handle(context=_context(), payload={"action": "list", "cursor": 0})
        self.assertTrue(result["ok"], result)
        self.assertIn("开发伙伴", result["reply"])
        self.assertNotIn(agent_id, result["reply"])
        self.assertIn("/子代理", result["reply"])

    def test_list_is_empty_without_children(self):
        result = self.commands.handle(context=_context(), payload={"action": "list", "cursor": 0})
        self.assertTrue(result["ok"])
        self.assertIn("还没有可访问的子代理", result["reply"])

    def test_status_and_history_read_public_facts_without_a_model(self):
        agent_id = self.admit()
        status = self.commands.handle(context=_context(), payload={"action": "status", "target": agent_id})
        self.assertTrue(status["ok"], status)
        self.assertIn("开发伙伴", status["reply"])
        self.assertNotIn(agent_id, status["reply"])
        self.assertIn("状态", status["reply"])
        history = self.commands.handle(context=_context(), payload={"action": "history", "target": agent_id,
                                                                   "cursor": 0})
        self.assertTrue(history["ok"], history)
        self.assertIn("公开记录", history["reply"])
        self.assertIn("First.", history["reply"])

    def test_talk_without_a_project_reports_the_real_blocker(self):
        admitted = self.runtime.submit(
            owner=OWNER, task="First.", label="无项目", working_directory="",
            allowed_tools=("project_inspect",), conversation_ref="ref", character_pack_id="cecilia",
            channel="qq_text",
            execution_context={"client_mode": "qq_text", "actor_stable_id": "qq:10001"},
            idempotency_key="spawn-noproj", tool_call_id="spawn-noproj")
        self.assertTrue(admitted["ok"], admitted)
        self.engine.llm = None
        result = self.commands.handle(context=_context(), payload={
            "action": "talk", "target": admitted["agent_id"], "text": "Please check it."},
            conversation_ref_issuer=lambda **kwargs: "ref")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["status"], "subagent_model_route_unavailable")

    def test_unknown_and_ambiguous_names_are_resolved_locally(self):
        agent_id = self.admit()
        unknown = self.commands.handle(context=_context(), payload={"action": "status", "target": "不存在"})
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["status"], "subagent_not_found")
        self.admit_second = self.runtime.submit(
            owner=OWNER, task="Second.", label="开发伙伴", working_directory=str(self.root),
            allowed_tools=("project_inspect",), conversation_ref="ref", character_pack_id="cecilia",
            channel="qq_text",
            execution_context={"client_mode": "qq_text", "actor_stable_id": "qq:10001"},
            idempotency_key="spawn-2", tool_call_id="spawn-2")
        ambiguous = self.commands.handle(context=_context(), payload={"action": "status", "target": "开发伙伴"})
        self.assertFalse(ambiguous["ok"])
        self.assertEqual(ambiguous["status"], "subagent_target_ambiguous")
        self.assertIn(agent_id, ambiguous["reply"])

    def test_stop_and_delete_keep_the_real_receipt(self):
        agent_id = self.admit()
        refused_while_queued = self.commands.handle(
            context=_context(), payload={"action": "delete", "target": agent_id})
        self.assertFalse(refused_while_queued["ok"], refused_while_queued)
        self.assertEqual(refused_while_queued["status"], "subagent_stop_before_delete")
        self.assertIn("先停止", refused_while_queued["reply"])
        stopped = self.commands.handle(context=_context(), payload={"action": "stop", "target": agent_id})
        self.assertTrue(stopped["ok"], stopped)
        self.assertEqual(stopped["status"], "cancelled")
        # A cancelled run whose answer never reached the requester still blocks
        # deletion; the host states the real reason instead of dropping it.
        unsettled = self.commands.handle(context=_context(), payload={"action": "delete", "target": agent_id})
        self.assertFalse(unsettled["ok"], unsettled)
        self.assertEqual(unsettled["status"], "subagent_report_not_consumed")

    def test_child_of_another_group_is_not_visible(self):
        other = HostJobOwner("master", "qq_group_shared_777")
        admitted = self.runtime.submit(
            owner=other, task="Group work.", label="群助手", working_directory=str(self.root),
            allowed_tools=("project_inspect",), conversation_ref="ref", character_pack_id="cecilia",
            channel="qq_text",
            execution_context={"client_mode": "qq_text", "actor_stable_id": "qq:10001"},
            idempotency_key="spawn-g", tool_call_id="spawn-g")
        self.assertTrue(admitted["ok"], admitted)
        result = self.commands.handle(context=_context(), payload={"action": "list", "cursor": 0})
        self.assertNotIn(admitted["agent_id"], result["reply"])

    def test_unavailable_runtime_is_stated_not_guessed(self):
        commands = QQSubagentCommands(engine=SimpleNamespace(host_subagent_jobs=None, tool_handlers={}),
                                      preferences=_preferences())
        result = commands.handle(context=_context(), payload={"action": "list", "cursor": 0})
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unavailable")

    def test_exit_remains_available_when_child_runtime_is_unavailable(self):
        commands = QQSubagentCommands(engine=SimpleNamespace(host_subagent_jobs=None), preferences=self.preferences)
        context = _context()
        self.preferences.select_subagent("subagent_" + "a" * 32, **commands._selection_scope(context))
        result = commands.handle(context=context, payload={"action": "exit"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(commands.selected_agent(context), "")


class _ProjectService:
    """Project catalog double with the actual per-Agent selection contract."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.selected_calls = []
        self.agent_selections = {}

    def scope_for(self, **_kwargs):
        from companion_v01.project_workspaces.contracts import ProjectWorkspaceScope
        return ProjectWorkspaceScope('user', 'fixture', 'fixture')

    def current(self, *, scope):
        if scope.selection_scope:
            project_id = self.agent_selections.get(scope.selection_scope)
            return self.resolve(scope=scope,workspace_id=project_id) if project_id else None
        return {"workspace_id": "proj_1", "working_directory": str(self.root),
                "display_name": "测试项目"}

    def resolve(self, *, scope, workspace_id):
        return {"workspace_id": workspace_id, "working_directory": str(self.root),
                "display_name": "测试项目"}

    def select(self, *, scope, workspace_id):
        if not scope.selection_scope.startswith('agent:'):
            raise AssertionError("child project binding must not change the parent selection")
        self.selected_calls.append(scope.selection_scope)
        self.agent_selections[scope.selection_scope] = workspace_id
        return self.resolve(scope=scope,workspace_id=workspace_id)


class QQSubagentCreateTests(unittest.TestCase):
    def setUp(self):
        from tests.test_capability_adapter_mcp_orchestration import build_engine

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        configuration = patch("config.DATA_DIR", self.temp.name)
        configuration.start()
        self.addCleanup(configuration.stop)
        self.engine = build_engine(self.root)
        self.engine.llm = fixtures.ScriptedModel()
        self.store = HostJobStore(self.root / "jobs.db")
        self.projects = _ProjectService(self.root)
        self.engine.tool_handlers["manage_project_workspace"] = SimpleNamespace(service=self.projects)
        self.background = job_fixtures._HoldingBackgroundTasks()
        self.runtime = HostSubagentJobRuntime(
            store=self.store,
            providers=job_fixtures._providers(lambda request, **kwargs: None),
            provider_name="in_process",
            background_tasks=self.background,
        )
        self.engine.host_subagent_jobs = self.runtime
        from companion_v01.conversation.agent_messages import AgentMessageService
        self.engine.agent_messages = AgentMessageService(engine=self.engine, subagent_jobs=self.runtime)
        self.preferences = _preferences(self.root / "qq.json")
        self.commands = QQSubagentCommands(engine=self.engine, preferences=self.preferences, master_qq="10001")

    def test_create_and_talk_accept_an_unbound_project(self):
        self.engine.tool_handlers["manage_project_workspace"] = SimpleNamespace(
            service=SimpleNamespace(current=lambda **_kwargs: None))
        result = self.commands.handle(
            context=_context(), payload={"action": "create", "label": "开发伙伴", "text": "开始"},
            conversation_ref_issuer=lambda **kwargs: "ref")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.store.get(result["job_id"], owner=OWNER).payload["working_directory"], "")

    def test_name_only_creation_needs_no_project_or_model_request(self):
        self.engine.tool_handlers = {}
        self.engine.llm = None
        result = self.commands.handle(context=_context(), payload={"action": "create", "label": "小白", "text": ""},
                                      conversation_ref_issuer=lambda **kwargs: "ref")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "registered")
        self.assertIn("小白", result["reply"])
        self.assertNotIn(result["agent_id"], result["reply"])
        self.assertEqual(self.background.calls, [])

    def test_create_admits_a_child_with_the_current_project_and_reply_target(self):
        result = self.commands.handle(
            context=_context(), payload={"action": "create", "label": "开发伙伴", "text": "先看失败测试"},
            conversation_ref_issuer=lambda **kwargs: "ref-group")
        self.assertTrue(result["ok"], result)
        agent_id = result["agent_id"]
        self.assertIn("开发伙伴", result["reply"])
        self.assertNotIn(agent_id, result["reply"])
        self.assertIn("/子代理", result["reply"])
        job = self.store.get(result["job_id"], owner=OWNER)
        self.assertEqual(job.character_pack_id, "cecilia")
        self.assertEqual(job.channel, "qq_text")
        self.assertEqual(job.delivery_target, "ref-group")
        self.assertEqual(job.payload["working_directory"], str(self.root))
        self.assertEqual(job.payload["origin"], "dialogue")
        self.assertEqual(job.payload["sender_kind"], "human")
        self.assertEqual(job.payload["reply_delivery"]["channel"], "qq")
        self.assertEqual(job.payload["reply_delivery"]["context"]["target_id"], 10001)

    def test_group_actor_authority_and_registered_material_reach_the_child(self):
        self.engine._get_generated_file_service = lambda: SimpleNamespace(resolve_input_resource=lambda **kwargs: {
            "handle": kwargs["target"], "source_type": "attachment", "name": "requirement.txt"})
        context = _context(is_group=True, group_id=303, target_id=303, actor_profile_user_id="master")
        result = self.commands.handle(context=context, payload={"action": "create", "label": "开发伙伴",
            "text": "Read the attached requirement.", "artifacts": [{"handle": "file_001", "source": "qq"}]},
            conversation_ref_issuer=lambda **_kwargs: "parent-ref")
        self.assertTrue(result["ok"], result)
        job = self.store.get(result["job_id"], owner=HostJobOwner(context.profile_user_id, context.session_id))
        self.assertEqual(job.payload["execution_context"]["authorization_profile_user_id"], "master")
        self.assertEqual(job.payload["artifacts"][0]["handle"], "file_001")
        self.assertTrue(job.payload["allowed_tools"])
        self.assertEqual(self.projects.selected_calls, [])

    def test_talk_to_a_running_child_is_steered_with_its_own_reply_target(self):
        created = self.commands.handle(
            context=_context(), payload={"action": "create", "label": "开发伙伴", "text": "先看失败测试"},
            conversation_ref_issuer=lambda **kwargs: "ref-group")
        self.assertTrue(created["ok"], created)
        talked = self.commands.handle(
            context=_context(source_message_id="m-2"),
            payload={"action": "talk", "target": created["agent_id"], "text": "再补一条约束"},
            conversation_ref_issuer=lambda **kwargs: "ref-group")
        self.assertTrue(talked["ok"], talked)
        self.assertEqual(talked["status"], "steered")
        job = self.store.get(created["job_id"], owner=OWNER)
        pending = self.store.pending_subagent_inputs(job.job_id, owner=OWNER)
        self.assertEqual([item["task"] for item in pending], ["再补一条约束"])
        self.assertEqual(pending[0]["message"]["sender_kind"], "human")

    def test_project_rebinding_is_refused_while_the_child_runs(self):
        created = self.commands.handle(
            context=_context(), payload={"action": "create", "label": "开发伙伴", "text": "开始"},
            conversation_ref_issuer=lambda **kwargs: "ref-group")
        self.assertTrue(created["ok"], created)
        rebound = self.commands.handle(
            context=_context(),
            payload={"action": "project", "target": created["agent_id"], "project_id": "proj_9"})
        self.assertFalse(rebound["ok"], rebound)
        self.assertEqual(rebound["status"], "subagent_project_busy")
        shown = self.commands.handle(
            context=_context(), payload={"action": "project", "target": created["agent_id"], "project_id": ""})
        self.assertTrue(shown["ok"], shown)
        self.assertIn(str(self.root), shown["reply"])

    def test_idle_project_rebind_updates_only_the_child_catalog_selection(self):
        created = self.commands.handle(context=_context(), payload={'action':'create','label':'开发伙伴','text':''},
            conversation_ref_issuer=lambda **kwargs:'ref-group')
        self.assertTrue(created['ok'],created)
        changed = self.commands.handle(context=_context(),
            payload={'action':'project','target':created['agent_id'],'project_id':'proj_9'})
        self.assertTrue(changed['ok'],changed)
        self.assertEqual(self.projects.agent_selections, {'agent:'+created['agent_id']:'proj_9'})


class _CaptureEngine:
    def __init__(self, speech: str, *, failed: bool = False, events=()) -> None:
        self.speech = speech
        self.failed = failed
        self.events = list(events)

    def process_turn_stream(self, payload):
        frame: dict[str, object] = {"speech": self.speech, "tool_events": self.events}
        if self.failed:
            frame["_transient_final_failure"] = True
        yield {"type": "final_ui", "payload": frame}


class QQAgentMessagePublicOutputTests(unittest.TestCase):
    def test_legacy_reply_target_does_not_capture_the_characters_public_final(self):
        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=_CaptureEngine("分支已经查过，走修复路线。", events=[{
                "type": "file_ready", "file": {"attachment_handle": "file_001"}, "send_to_user": True}]),
            qq_gateway=gateway,
            context=SimpleNamespace(session_id="qq_pri_10001", profile_user_id="master",
                                    character_pack_id="cecilia", reply_mode="text"),
            turn_payload={"message": "来自子代理的问题", "agent_reply_target": {
                "kind": "subagent", "agent_id": "subagent_" + "a" * 32, "message_id": "msg-1"}},
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True),
        )
        self.assertEqual(gateway.text_sends, [["分支已经查过，走修复路线。"]])
        self.assertNotIn("agent_reply", result)
        self.assertNotEqual(result["send_result"].get("status"), "captured")

    def test_a_failed_internal_turn_is_reported_as_such(self):
        gateway = FakeQQGateway()
        result = _process_qq_turn_streaming(
            engine=_CaptureEngine("", failed=True),
            qq_gateway=gateway,
            context=SimpleNamespace(session_id="qq_pri_10001", profile_user_id="master",
                                    character_pack_id="cecilia", reply_mode="text"),
            turn_payload={"message": "q", "agent_reply_target": {
                "kind": "subagent", "agent_id": "subagent_" + "a" * 32, "message_id": "msg-1"}},
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True),
        )
        self.assertTrue(gateway.text_sends)
        self.assertNotIn("agent_reply", result)


if __name__ == "__main__":
    unittest.main()
