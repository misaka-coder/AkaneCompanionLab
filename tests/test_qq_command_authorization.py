"""Regression checks for QQ shared-state command authorization."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_qq_command_dispatch as dispatch
from tests import test_qq_subagent_selection as selection


class QQSharedStateAuthorizationTests(unittest.TestCase):
    def setUp(self):
        dispatch.QQCommandDispatchTests.setUp(self)
        self.engine.desktop_pet_character_resources = SimpleNamespace(
            list_character_packs=lambda: [{"pack_id": "reimu", "name": "Reimu"}],
            build_character_identity=lambda pack_id: {"pack_id": pack_id, "assistant_name": "Reimu"})
    _event = dispatch.QQCommandDispatchTests._event
    _post = dispatch.QQCommandDispatchTests._post
    _text = dispatch.QQCommandDispatchTests._text

    def _as_role(self, command, *, role="member", user_id=10003):
        event = self._event(command, group=True, target=True, user_id=user_id)
        event["sender"]["role"] = role
        response = self.client.post("/api/qq/napcat/event", json=event)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_member_cannot_mutate_any_shared_preference_branch(self):
        self.gateway.set_session_character_pack_id("qq_group_shared_20001", "reimu")
        before = (self.root / "qq-state.json").read_bytes()
        for command in ("/角色 reimu", "/角色 默认", "/角色 内置", "/服装 水手服",
                        "/服装 默认", "/回复 双发", "/回复 默认"):
            with self.subTest(command=command):
                result = self._as_role(command)
                self.assertFalse(result["command_ok"], result)
                self.assertEqual(result["command_status"], "forbidden")
                self.assertEqual((self.root / "qq-state.json").read_bytes(), before)
                self.assertEqual(self.turns_called, [])

    def test_group_owner_admin_and_master_can_change_preferences(self):
        for role, user_id in (("owner", 10003), ("admin", 10004), ("member", 10002)):
            with self.subTest(role=role, user_id=user_id):
                self.assertTrue(self._as_role("/角色 reimu", role=role, user_id=user_id)["command_ok"])
                # Outfit success enters the normal model turn, not a local command receipt.
                before = len(self.turns_called)
                self.assertEqual(self._as_role("/服装 水手服", role=role, user_id=user_id)["status"], "ok")
                self.assertEqual(len(self.turns_called), before + 1)
                self.assertTrue(self._as_role("/回复 文字", role=role, user_id=user_id)["command_ok"])

    def test_member_queries_stay_available(self):
        self.gateway.set_session_character_pack_id("qq_group_shared_20001", "reimu")
        for command in ("/角色", "/角色 列表", "/服装", "/服装 列表", "/回复"):
            with self.subTest(command=command):
                self.assertTrue(self._as_role(command)["command_ok"])
        self.assertEqual(self.turns_called, [])

    def test_missing_master_does_not_authorize_an_ordinary_member(self):
        with patch("companion_v01.channels.qq.gateway.config.MASTER_QQ", ""):
            result = self._as_role("/回复 文字")
        self.assertEqual(result["command_status"], "forbidden")

    def test_private_preferences_remain_personal(self):
        self.assertTrue(self._post("/回复 文字", user_id=10003)["command_ok"])

    def test_group_material_changes_require_master_before_shared_service_call(self):
        with patch("companion_v01.channels.qq.commands.handler.clear_workspace_files") as clear:
            for user_id, role in enumerate(("member", "admin", "owner"), start=10003):
                for command in ("/材料 清理", "/材料 清理 最近", "/材料 删除原文件", "/材料 删除原文件 gen_001"):
                    with self.subTest(role=role, command=command):
                        result = self._as_role(command, role=role, user_id=user_id)
                        self.assertEqual(result["command_status"], "forbidden", result)
                        self.assertFalse(result["command_ok"])
            clear.assert_not_called()

    def test_master_and_private_material_changes_keep_existing_scope(self):
        with patch("companion_v01.channels.qq.commands.handler.clear_workspace_files",
                   return_value={"ok": True, "status": "cleared"}) as clear:
            for command in ("/材料 清理", "/材料 删除原文件"):
                self.assertTrue(self._as_role(command, user_id=10002)["command_ok"])
                self.assertEqual(clear.call_args.kwargs["session_id"], "qq_group_shared_20001")
                self.assertEqual(clear.call_args.kwargs["delete_storage"], "删除" in command)
            self.assertTrue(self._post("/材料 清理", user_id=10003)["command_ok"])
            self.assertNotEqual(clear.call_args.kwargs["session_id"], "qq_group_shared_20001")

    def test_group_material_query_remains_open(self):
        for user_id, role in enumerate(("member", "admin", "owner"), start=10003):
            self.assertTrue(self._as_role("/材料", role=role, user_id=user_id)["command_ok"])


class QQSubagentSelectionAuthorizationTests(unittest.TestCase):
    setUp = selection.QQSelectedChildRoutingTests.setUp
    _event = dispatch.QQCommandDispatchTests._event
    _post = dispatch.QQCommandDispatchTests._post
    _text = dispatch.QQCommandDispatchTests._text
    create = selection.QQSelectedChildRoutingTests.create

    def test_only_master_can_switch_or_exit_group_selection(self):
        context, created = self.create(group=True)
        self.assertTrue(self._post("/子代理 切换 开发伙伴", group=True, target=True)["command_ok"])
        for user_id, role in enumerate(("member", "admin", "owner"), start=10003):
            for command in ("/子代理 切换 开发伙伴", "/子代理 退出"):
                with self.subTest(role=role, command=command):
                    event = self._event(command, group=True, target=True, user_id=user_id)
                    event["sender"]["role"] = role
                    result = self.client.post("/api/qq/napcat/event", json=event).json()
                    self.assertEqual(result["command_status"], "forbidden")
                    self.assertFalse(result["command_ok"])
                    self.assertEqual(self.gateway._preferences.selected_subagent(
                        profile_user_id=context.profile_user_id, session_id=context.session_id,
                        character_pack_id=context.character_pack_id), created["agent_id"])
        self.assertTrue(self._post("/子代理 当前", group=True, target=True, user_id=10003)["command_ok"])
        self.assertTrue(self._post("/子代理 退出", group=True, target=True)["command_ok"])
