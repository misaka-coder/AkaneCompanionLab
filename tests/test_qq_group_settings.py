from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from companion_v01.channels.qq.preferences import QQSessionPreferences
from companion_v01.configuration.overrides import (
    RuntimeConfigView,
    SettingOverrideError,
    SettingsOverrideStore,
    coerce_value,
    load_saved_overrides,
)
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.routes.qq_groups import build_qq_groups_router
from companion_v01.store import MemoryStore


class QQGroupSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.config = RuntimeConfigView(
            config,
            {
                "QQ_GROUP_ATTENTION_MODE": "engaged",
                "QQ_CHARACTER_PACK_ID": "reimu",
            },
        )
        self.overrides = SettingsOverrideStore(root / "overrides.json")
        self.preferences = QQSessionPreferences(
            state_path=root / "qq_state.json",
            default_character_pack_id=lambda: "reimu",
            default_reply_mode=lambda: "text",
        )
        self.transport = Mock()
        self.transport.call.return_value = SimpleNamespace(
            ok=True,
            data={
                "items": [
                    {"group_id": 900010001, "group_name": "示例测试交流群"},
                    {"group_id": 800020002, "group_name": "另一个群"},
                ]
            },
        )
        self.store = MemoryStore(root / "host")
        self.store.add_message(
            profile_user_id="qq_group_shared_900010001",
            session_id="qq_group_shared_900010001",
            character_pack_id="reimu",
            role="user",
            content="PRIVATE-GROUP-DIALOGUE-MUST-NOT-LEAK",
            memory_metadata={"client_mode": "qq_text"},
        )
        self.character_service = Mock()
        self.character_service.list_character_packs.return_value = [
            {"pack_id": "reimu", "name": "博丽灵梦"},
            {"pack_id": "cecilia", "name": "塞西莉亚"},
        ]
        self.runtime = SimpleNamespace(
            bot_id="personal",
            qq_gateway=SimpleNamespace(
                bridge_enabled=True,
                _preferences=self.preferences,
                _onebot_transport=self.transport,
            ),
            config_module=self.config,
            settings_override_store=self.overrides,
            admin_write_auth=AdminWriteAuth(
                token="fixture-owner",
                require_token=True,
                allow_loopback_without_token=False,
            ),
            engine=SimpleNamespace(
                store=self.store,
                desktop_pet_character_resources=self.character_service,
            ),
        )
        app = FastAPI()
        app.include_router(build_qq_groups_router(runtime=self.runtime), prefix="/api/bots/personal")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer fixture-owner"}
        self.base_url = "/api/bots/personal/control-center/qq-groups"

    def test_reads_and_writes_require_owner_auth(self):
        self.assertEqual(self.client.get(self.base_url).status_code, 401)
        self.assertEqual(self.client.post(f"{self.base_url}/defaults", json={"attentionMode": "off"}).status_code, 401)
        self.assertEqual(
            self.client.post(f"{self.base_url}/900010001", json={"attentionMode": "adaptive"}).status_code,
            401,
        )
        self.transport.call.assert_not_called()

    def test_read_merges_gateway_names_history_and_overrides_without_reading_dialogue(self):
        self.preferences.set_group_attention_mode(900010001, "adaptive", default="engaged")
        self.preferences.set_group_vision_enabled(800020002, False)
        resp = self.client.get(self.base_url, headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("cache-control"), "no-store")
        body = resp.json()
        self.assertNotIn("PRIVATE-GROUP-DIALOGUE", str(body))
        self.assertTrue(body["ok"])
        self.assertTrue(body["groupNamesAvailable"])
        self.assertEqual(body["defaults"]["attentionMode"], "engaged")
        self.assertEqual(body["defaults"]["characterPackId"], "reimu")
        self.assertEqual([c["id"] for c in body["availableCharacters"]], ["reimu", "cecilia"])

        by_id = {g["groupId"]: g for g in body["groups"]}
        self.assertEqual(by_id["900010001"]["name"], "示例测试交流群")
        self.assertEqual(by_id["900010001"]["attentionMode"], "adaptive")
        self.assertEqual(by_id["900010001"]["attentionModeOverride"], "adaptive")
        self.assertTrue(by_id["900010001"]["hasCustomSettings"])
        self.assertFalse(by_id["800020002"]["visionEnabled"])
        self.assertTrue(by_id["800020002"]["emotionEnabled"])

    def test_defaults_update_validates_enum_and_hot_applies(self):
        bad = self.client.post(f"{self.base_url}/defaults", headers=self.headers, json={"attentionMode": "loud"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.config.QQ_GROUP_ATTENTION_MODE, "engaged")

        with self.assertRaises(SettingOverrideError):
            coerce_value("QQ_GROUP_ATTENTION_MODE", "invalid_mode")

        ok = self.client.post(f"{self.base_url}/defaults", headers=self.headers, json={"attentionMode": "off"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["defaults"]["attentionMode"], "off")
        self.assertEqual(self.config.QQ_GROUP_ATTENTION_MODE, "off")
        self.assertEqual(load_saved_overrides(self.overrides).get("QQ_GROUP_ATTENTION_MODE"), "off")

    def test_per_group_update_and_reset_preserve_private_memory(self):
        self.preferences.set_private_memory_enabled(900010001, True)
        # Set defaults to off first, then keep 900010001 adaptive + disable vision/emotion + switch pack
        self.client.post(f"{self.base_url}/defaults", headers=self.headers, json={"attentionMode": "off"})
        res = self.client.post(
            f"{self.base_url}/900010001",
            headers=self.headers,
            json={
                "attentionMode": "adaptive",
                "visionEnabled": False,
                "emotionEnabled": False,
                "characterPackId": "cecilia",
            },
        )
        self.assertEqual(res.status_code, 200)
        group = res.json()["group"]
        self.assertEqual(group["attentionMode"], "adaptive")
        self.assertEqual(group["attentionModeOverride"], "adaptive")
        self.assertFalse(group["visionEnabled"])
        self.assertFalse(group["emotionEnabled"])
        self.assertEqual(group["characterPackId"], "cecilia")
        self.assertEqual(group["characterPackOverride"], "cecilia")
        self.assertTrue(group["privateMemoryEnabled"])
        self.assertTrue(group["hasCustomSettings"])

        # Reset clears group strategy overrides but keeps privateMemoryEnabled intact
        reset_res = self.client.post(f"{self.base_url}/900010001", headers=self.headers, json={"reset": True})
        self.assertEqual(reset_res.status_code, 200)
        reset_group = reset_res.json()["group"]
        self.assertEqual(reset_group["attentionMode"], "off")
        self.assertIsNone(reset_group["attentionModeOverride"])
        self.assertTrue(reset_group["visionEnabled"])
        self.assertTrue(reset_group["emotionEnabled"])
        self.assertEqual(reset_group["characterPackId"], "reimu")
        self.assertIsNone(reset_group["characterPackOverride"])
        self.assertTrue(reset_group["privateMemoryEnabled"])
        self.assertFalse(reset_group["hasCustomSettings"])

    def test_unknown_group_requires_explicit_allow_manual_and_validates_fields(self):
        missing = self.client.post(
            f"{self.base_url}/999888777",
            headers=self.headers,
            json={"attentionMode": "adaptive"},
        )
        self.assertEqual(missing.status_code, 404)

        manual = self.client.post(
            f"{self.base_url}/999888777",
            headers=self.headers,
            json={"attentionMode": "adaptive", "allowManual": True},
        )
        self.assertEqual(manual.status_code, 200)
        self.assertEqual(manual.json()["group"]["groupId"], "999888777")
        self.assertEqual(manual.json()["group"]["attentionModeOverride"], "adaptive")

        bad_pack = self.client.post(
            f"{self.base_url}/900010001",
            headers=self.headers,
            json={"characterPackId": "nonexistent_pack"},
        )
        self.assertEqual(bad_pack.status_code, 400)

        bad_id = self.client.post(
            f"{self.base_url}/abc",
            headers=self.headers,
            json={"attentionMode": "off"},
        )
        self.assertEqual(bad_id.status_code, 400)

        empty = self.client.post(f"{self.base_url}/900010001", headers=self.headers, json={})
        self.assertEqual(empty.status_code, 400)

    def test_persist_failure_rolls_back_all_fields_atomically(self):
        self.preferences.set_group_attention_mode(900010001, "adaptive", default="engaged")
        with patch.object(self.preferences, "_persist_gateway_state", return_value=False):
            res = self.client.post(
                f"{self.base_url}/900010001",
                headers=self.headers,
                json={"attentionMode": "off", "visionEnabled": False, "emotionEnabled": False},
            )
        self.assertEqual(res.status_code, 500)
        self.assertEqual(self.preferences.get_group_attention_mode_override(900010001), "adaptive")
        self.assertTrue(self.preferences.is_group_vision_enabled(900010001))
        self.assertTrue(self.preferences.is_group_emotion_enabled(900010001))

    def test_offline_gateway_still_lists_history_and_overrides_and_fresh_retries(self):
        self.preferences.set_group_attention_mode(555666, "adaptive", default="engaged")
        self.transport.call.side_effect = OSError("offline")
        first = self.client.get(self.base_url, headers=self.headers).json()
        self.assertFalse(first["groupNamesAvailable"])
        self.assertEqual({g["groupId"] for g in first["groups"]}, {"900010001", "555666"})
        self.assertEqual(self.transport.call.call_count, 1)

        # Cached backoff prevents repeated timeouts on normal visits
        self.client.get(self.base_url, headers=self.headers)
        self.assertEqual(self.transport.call.call_count, 1)

        # Explicit fresh=1 probes again once the gateway recovers
        self.transport.call.side_effect = None
        self.transport.call.return_value = SimpleNamespace(
            ok=True, data={"items": [{"group_id": 555666, "group_name": "回来的群"}]}
        )
        refreshed = self.client.get(f"{self.base_url}?fresh=1", headers=self.headers).json()
        self.assertTrue(refreshed["groupNamesAvailable"])
        by_id = {g["groupId"]: g for g in refreshed["groups"]}
        self.assertEqual(by_id["555666"]["name"], "回来的群")
        self.assertEqual(self.transport.call.call_count, 2)


if __name__ == "__main__":
    unittest.main()
