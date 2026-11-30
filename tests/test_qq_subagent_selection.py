"""Persistent QQ targeting reuses the real local-command and admission path."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.channels.qq.commands.subagents import parse_subagent_command_args
from companion_v01.channels.qq.preferences import QQSessionPreferences
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from tests import test_host_subagent_jobs as job_fixtures
from tests import test_qq_command_dispatch as dispatch_fixtures
from tests import test_subagent_engine as engine_fixtures
from tests import test_subagent_policy as policy_fixtures


def preferences(path):
    value = QQSessionPreferences(state_path=path, default_character_pack_id=lambda: "akane",
                                 default_reply_mode=lambda: "text")
    value._load_persisted_state()
    return value


class SubagentSelectionPreferencesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "qq.json"
        self.scope = dict(profile_user_id="group", session_id="qq_group_shared_303",
                          character_pack_id="cecilia")
        self.agent_id = "subagent_" + "a" * 32

    def test_save_reload_scope_and_exit_preserve_other_preferences(self):
        current = preferences(self.path)
        current.character_pack_overrides["qq_group_shared_303"] = "cecilia"
        self.assertTrue(current.select_subagent(self.agent_id, **self.scope))
        reopened = preferences(self.path)
        self.assertEqual(reopened.selected_subagent(**self.scope), self.agent_id)
        for override in ({"session_id": "qq_group_shared_404"},
                         {"character_pack_id": "akane"}, {"profile_user_id": "another"}):
            self.assertEqual(reopened.selected_subagent(**{**self.scope, **override}), "")
        self.assertEqual(preferences(self.path.with_name("other-bot.json")).selected_subagent(**self.scope), "")
        self.assertTrue(reopened.select_subagent("", **self.scope))
        self.assertEqual(preferences(self.path).selected_subagent(**self.scope), "")
        self.assertEqual(preferences(self.path).character_pack_overrides["qq_group_shared_303"], "cecilia")

    def test_failed_atomic_save_rolls_back_selection_and_exit(self):
        current = preferences(self.path)
        self.assertTrue(current.select_subagent(self.agent_id, **self.scope))
        with patch.object(Path, "replace", side_effect=OSError("fixture")):
            self.assertFalse(current.select_subagent("", **self.scope))
            self.assertEqual(current.selected_subagent(**self.scope), self.agent_id)
            self.assertFalse(current.select_subagent("subagent_" + "b" * 32, **self.scope))
        self.assertEqual(preferences(self.path).selected_subagent(**self.scope), self.agent_id)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_old_personal_selections_do_not_choose_a_group_target(self):
        self.path.write_text(json.dumps({"subagent_selections": {
            json.dumps([*self.scope.values(), "qq:1"]): self.agent_id,
            json.dumps([*self.scope.values(), "qq:2"]): "subagent_" + "b" * 32,
        }}), encoding="utf-8")
        current = preferences(self.path)
        self.assertEqual(current.selected_subagent(**self.scope), "")
        self.assertEqual(current.subagent_selections, {})

    def test_malformed_old_state_is_ignored_at_the_storage_boundary(self):
        self.path.write_text(json.dumps({"subagent_selections": {
            "bad-json": self.agent_id, "[1,2,3,4]": self.agent_id,
            json.dumps(list(self.scope.values())): "invalid-child"}}), encoding="utf-8")
        self.assertEqual(preferences(self.path).selected_subagent(**self.scope), "")

    def test_old_private_selection_remains_in_its_private_session(self):
        private = dict(profile_user_id="master", session_id="qq_pri_10002", character_pack_id="cecilia")
        self.path.write_text(json.dumps({"subagent_selections": {
            json.dumps([*private.values(), "qq:10002"]): self.agent_id,
        }}), encoding="utf-8")
        current = preferences(self.path)
        self.assertEqual(current.selected_subagent(**private), self.agent_id)
        self.assertEqual(current.selected_subagent(**{**private, "session_id": "qq_pri_10003"}), "")

    def test_grammar_requires_an_explicit_target_and_no_exit_arguments(self):
        self.assertEqual(parse_subagent_command_args("切换 开发伙伴"), {"action": "switch", "target": "开发伙伴"})
        self.assertEqual(parse_subagent_command_args("当前"), {"action": "current"})
        self.assertEqual(parse_subagent_command_args("退出"), {"action": "exit"})
        for value in ("切换", "当前 多余参数", "退出 多余参数"):
            self.assertIsNone(parse_subagent_command_args(value))


class QQSelectedChildRoutingTests(unittest.TestCase):
    _event = dispatch_fixtures.QQCommandDispatchTests._event
    _post = dispatch_fixtures.QQCommandDispatchTests._post
    _text = dispatch_fixtures.QQCommandDispatchTests._text

    def setUp(self):
        dispatch_fixtures.QQCommandDispatchTests.setUp(self)
        self.store = HostJobStore(self.root / "jobs.db")
        self.background = job_fixtures._HoldingBackgroundTasks()
        self.runtime = HostSubagentJobRuntime(store=self.store,
            providers=job_fixtures._providers(lambda request, **kwargs: None), provider_name="in_process",
            background_tasks=self.background)
        self.engine.host_subagent_jobs = self.runtime
        self.engine._get_project_workspace_service = lambda: None
        from companion_v01.conversation.agent_messages import AgentMessageService
        self.engine.agent_messages = AgentMessageService(engine=self.engine, subagent_jobs=self.runtime)
        self.engine._resolve_turn_speaker_identity = lambda *args: {"assistant_name": "助手"}
        self.engine._get_generated_file_service = lambda: SimpleNamespace(resolve_input_resource=lambda **kwargs: {
            "handle": kwargs["target"], "source_type": "attachment", "name": "requirement.txt"})
        self.engine.llm = engine_fixtures.ScriptedModel()
        self.engine._resolve_client_protocol_context = ModeProfileRegistry().resolve_from_payload
        self.authorized = []
        def selection(**kwargs):
            self.authorized.append(kwargs["authorization_profile_user_id"])
            return policy_fixtures.SubagentPolicyTests().selection(("web_search", "agent_message"))
        self.engine._resolve_capability_selection = selection
        self.enterContext(patch("companion_v01.channels.qq.commands.subagents.QQSubagentCommands._reference", return_value="ref"))

    def create(self, *, group=False):
        context = self.gateway.build_message_context(self._event("seed", group=group, target=group))
        result = self.runtime.submit(owner=HostJobOwner(context.profile_user_id, context.session_id),
            task="initial", working_directory=str(self.root), allowed_tools=("web_search",), label="开发伙伴",
            character_pack_id=context.character_pack_id, channel="qq_text", conversation_ref="ref",
            execution_context={"client_mode": "qq_text", "actor_stable_id": "qq:10002"}, idempotency_key="create")
        self.assertTrue(result["ok"], result)
        return context, result

    def test_switch_routes_ordinary_input_quietly_and_exit_returns_to_main(self):
        context, created = self.create()
        switched = self._post("/子代理 切换 开发伙伴")
        self.assertTrue(switched["command_ok"], switched)
        count = len(self.sent)
        routed = self._post("把刚才那个地方说清楚")
        self.assertTrue(routed["command_ok"], routed)
        self.assertEqual(routed["send_result"]["reason"], "async_subagent_reply")
        self.assertEqual(len(self.sent), count)
        self.assertEqual(self.turns_called, [])
        inputs = self.store.pending_subagent_inputs(created["job_id"], owner=HostJobOwner(context.profile_user_id, context.session_id))
        self.assertEqual(inputs[0]["task"], "把刚才那个地方说清楚")
        record = inputs[0]["message"]["input_record"]
        self.assertEqual(record["actor_stable_id"], "qq:10002")
        self.assertTrue(record["source_message_id"])
        current = self._post("/子代理 当前")
        self.assertTrue(current["command_ok"], current)
        self.assertIn("开发伙伴", self._text())
        self.assertNotIn(created["agent_id"], self._text())
        self.assertTrue(self._post("/子代理 退出")["command_ok"])
        self._post("继续主角色聊天")
        self.assertEqual(len(self.turns_called), 1)
        self.assertEqual(len(self.background.calls), 1)

    def test_group_selection_routes_every_member_with_their_own_authorization(self):
        context, created = self.create(group=True)
        child = created["agent_id"]
        self.assertTrue(self._post("/子代理 列表", group=True, target=True, user_id=10003)["command_ok"])
        self.assertIn("开发伙伴", self._text())
        self.assertNotIn(child, self._text())
        self.assertTrue(self._post("/子代理 切换 开发伙伴", group=True, target=True)["command_ok"])
        self.assertIn("本群所有人", self._text())
        current = self._post("/子代理 当前", group=True, target=True, user_id=10003)
        self.assertEqual(current["command_status"], "selected")
        ordinary = self._post("我也看看", group=True, target=True, user_id=10003)
        self.assertTrue(ordinary["command_ok"], ordinary)
        other_job = self.store.get(ordinary["subagent_job_id"], owner=HostJobOwner(context.profile_user_id, context.session_id))
        self.assertEqual(other_job.payload["execution_context"]["actor_stable_id"], "qq:10003")
        self.assertEqual(other_job.payload["execution_context"]["authorization_profile_user_id"], self.authorized[-1])
        self.assertIn("10003", self.authorized[-1])
        self.assertEqual(other_job.status, "queued")
        self.assertNotEqual(other_job.job_id, created["job_id"])
        self.assertIn("assistant", str(other_job.payload["input_record"]["message_addressing"]))
        self._post("这句没有真正艾特", group=True)
        self.assertEqual(self.turns_called, [])
        command = self._post("/ping", group=True, target=True, user_id=10003)
        self.assertEqual(command["reason"], "qq_plugin_command")
        self.assertFalse(self._post("/子代理 退出", group=True, target=True, user_id=10003)["command_ok"])
        self.assertTrue(self._post("/子代理 退出", group=True, target=True)["command_ok"])
        self._post("已经退出，可以找主角色了", group=True, target=True)
        self.assertEqual(len(self.turns_called), 1)

    def test_deleted_saved_target_reports_error_instead_of_sending_to_main(self):
        context, created = self.create()
        self.assertTrue(self._post("/子代理 切换 开发伙伴")["command_ok"])
        with patch.object(self.store, "subagent_record", return_value=None):
            failed = self._post("你还在吗")
        self.assertFalse(failed["command_ok"], failed)
        self.assertEqual(failed["command_status"], "subagent_not_found")
        self.assertEqual(self.turns_called, [])
        self.assertIn("找不到", self._text())

    def test_real_qq_quote_forward_mentions_and_attachment_reach_child_record(self):
        context, created = self.create(group=True)
        self.assertTrue(self._post("/子代理 切换 开发伙伴", group=True, target=True)["command_ok"])
        event = self._event("", group=True, target=True, message_override=[
            {"type": "reply", "data": {"id": "quoted-1"}},
            {"type": "at", "data": {"qq": "10001"}},
            {"type": "at", "data": {"qq": "10003"}},
            {"type": "text", "data": {"text": "看看这个要求"}},
            {"type": "forward", "data": {"id": "forward-1"}},
            {"type": "image", "data": {"file": "image.jpg", "url": "https://example.test/image.jpg"}},
        ])
        event["time"] = int(time.time())
        event["sender"] = {"nickname": "原昵称", "card": "群内称呼", "role": "member"}
        quote = {"ok": True, "status": "resolved", "attachments": [], "quoted_message": {
            "message_id": "quoted-1", "actor_id": "10003", "actor_label": "群友",
            "actor_is_bot": False, "text": "先看引用中的要求", "timestamp": event["time"] - 5}}
        forwards = {"ok": True, "status": "resolved", "attachments": [], "forwards": [{
            "forward_id": "forward-1", "source_message_id": event["message_id"], "ok": True,
            "nodes": [{"actor_id": "qq:10004", "text": "转发里的详细说明"}]}]}
        with patch.object(self.gateway, "resolve_quoted_message_evidence", return_value=quote) as quoted, \
             patch.object(self.gateway, "resolve_forward_message_evidence", return_value=forwards), \
             patch.object(self.engine, "ingest_qq_attachments", create=True, return_value=[{
                 "attachment_id": "att-1", "attachment_handle": "attachment:fixture"}]) as ingest:
            response = self.client.post("/api/qq/napcat/event", json=event).json()
        self.assertTrue(response["command_ok"], response)
        quoted.assert_called_once()
        self.assertFalse(ingest.call_args.kwargs["observe_images"])
        inputs = self.store.pending_subagent_inputs(created["job_id"], owner=HostJobOwner(context.profile_user_id, context.session_id))
        record = inputs[0]["message"]["input_record"]
        self.assertEqual(record["timestamp"], event["time"])
        self.assertEqual(record["actor_display_name"], "群内称呼")
        self.assertEqual(record["source_message_id"], event["message_id"])
        self.assertEqual(record["message_addressing"]["reply_reference"]["message_id"], "quoted-1")
        self.assertEqual({m["actor_id"] for m in record["message_addressing"]["mentions"]}, {"assistant", "qq:10003"})
        self.assertIn("转发里的详细说明", str(record["forward_references"]))
        self.assertEqual(record["memory_metadata"]["current_attachment_ids"], ["att-1"])
        self.assertEqual(inputs[0]["message"]["artifacts"][0]["handle"], "attachment:fixture")

    def test_name_only_create_can_switch_and_start_first_real_conversation(self):
        service = SimpleNamespace(scope_for=lambda **kwargs: object(),
            current=lambda **kwargs: {"working_directory": str(self.root)})
        self.engine.tool_handlers = {"manage_project_workspace": SimpleNamespace(service=service)}
        registered = self._post("/子代理 新建 小白")
        self.assertTrue(registered["command_ok"], registered)
        self.assertEqual(registered["command_status"], "registered")
        child = registered["subagent_agent_id"]
        self.assertNotIn(child, self._text())
        self.assertEqual(self.background.calls, [])
        self.assertEqual(self.engine.llm.requests, [])
        self.assertTrue(self._post("/子代理 切换 小白")["command_ok"])
        self.assertTrue(self._post("/子代理 状态 小白")["command_ok"])
        self.assertTrue(self._post("/子代理 查看 小白")["command_ok"])
        talked = self._post("你好呀")
        self.assertTrue(talked["command_ok"], talked)
        self.assertEqual(len(self.background.calls), 1)
        context = self.gateway.build_message_context(self._event("scope"))
        actual = self.store.get(talked["subagent_job_id"], owner=HostJobOwner(context.profile_user_id, context.session_id))
        self.assertEqual(actual.capability_source, "subagent")
        self.assertEqual(actual.payload["label"], "小白")
        self.assertEqual(actual.payload["task"], "你好呀")
