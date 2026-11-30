from __future__ import annotations

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from companion_v01.configuration.models.parsing import settings_from_mapping
from companion_v01.configuration.models.presets import ModelServicePresetStore
from companion_v01.configuration.models.storage import ModelServiceConfigStore
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.agent.subagents.model_route import resolve_subagent_route
from companion_v01.bots.runtime import BotRuntime
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.model_runtime.cooldown import RouteCooldownCoordinator
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.routes.model_services import build_model_services_router
from tests.test_model_service_config import StubEngine, build_config


BASE = "/control-center/model-service"


class ModelServicePresetTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = ModelServiceConfigStore(self.root / "model_service.json")
        self.store.save(settings_from_mapping({
            "providerId": "openai_compatible", "protocol": "responses", "baseUrl": "https://first.example/v1",
            "apiKey": "first-secret", "chatModel": "main-a", "chatReasoningEffort": "max",
            "chatThinkingMode": "enabled", "chatMaxOutputTokens": 8192,
            "standaloneVision": True, "visionBaseUrl": "https://vision.example/v1", "visionModel": "vision",
            "visionApiKey": "vision-secret", "visionApiProtocol": "openai",
            "useForImageGeneration": True, "imageGenerationApiKey": "image-secret",
            "imageGenerationBaseUrl": "https://image.example/v1", "imageGenerationModel": "image-model",
            "subagent": {"mode": "independent", "providerId": "openai_compatible", "protocol": "openai",
                         "baseUrl": "https://child.example/v1", "apiKey": "child-secret", "model": "child",
                         "reasoningEffort": "low"},
        }))
        self.engine = StubEngine()
        self.observed = []
        app = FastAPI()
        app.include_router(build_model_services_router(
            store=self.store, config_module=build_config(), engine=self.engine,
            reload_model_services=self.engine.reload_model_services,
            model_probe=lambda settings: self.observe(settings, ["model-1", "model-2"]),
            connection_tester=lambda settings: self.observe(settings, "OK"),
            vision_tester=lambda settings: self.observe(settings, "red"),
        ))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.presets = ModelServicePresetStore(self.root / "model_service_presets.json")

    def observe(self, settings, result):
        self.observed.append(settings)
        return result

    def save_second(self):
        result = self.client.post(BASE + "/presets-save", json={
            "presetName": "第二家中转", "providerId": "openai_compatible", "protocol": "openai",
            "baseUrl": "https://second.example/v1", "apiKey": "second-secret", "chatModel": "main-b",
            "chatReasoningEffort": "high", "chatThinkingMode": "disabled", "chatMaxOutputTokens": 4096,
            "timeoutSeconds": 80,
        }).json()
        self.assertTrue(result["ok"], result)
        return result["presetId"]

    def test_roundtrip_select_test_apply_and_delete_preserves_independent_services(self) -> None:
        before = self.store.path.read_bytes()
        first = self.client.post(BASE + "/presets-save", json={"presetName": "当前连接"}).json()
        self.assertTrue(first["ok"], first)
        second_id = self.save_second()
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.engine.reload_count, 0)
        read = self.client.get(BASE).json()
        self.assertEqual(len(read["presets"]), 2)
        self.assertEqual(read["activePresetId"], first["presetId"])
        for secret in ("first-secret", "second-secret", "vision-secret", "child-secret", "image-secret"):
            self.assertNotIn(secret, json.dumps(read))
        stored = self.presets.path.read_text(encoding="utf-8")
        for secret in ("vision-secret", "child-secret"):
            self.assertIn(secret, stored)
        self.assertNotIn("image-secret", stored)
        catalog_before = self.presets.path.read_bytes()
        for operation in ("models", "test"):
            result = self.client.post(BASE + "/" + operation, json={"presetId": second_id}).json()
            self.assertTrue(result["ok"], result)
            candidate = self.observed[-1]
            self.assertEqual((candidate.base_url, candidate.api_key, candidate.chat_model),
                             ("https://second.example/v1", "second-secret", "main-b"))
            self.assertEqual(candidate.chat_reasoning_effort, "high")
        self.assertEqual(self.presets.path.read_bytes(), catalog_before)
        self.assertEqual(self.store.path.read_bytes(), before)
        applied = self.client.post(BASE, json={"presetId": second_id}).json()
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["activePresetId"], second_id)
        active = self.store.load()
        self.assertEqual((active.api_key, active.chat_reasoning_effort, active.timeout_seconds), ("second-secret", "high", 80))
        self.assertEqual(active.subagent.api_key, "child-secret")
        self.assertEqual(active.subagent.reasoning_effort, "low")
        self.assertEqual(active.vision_api_key, "vision-secret")
        self.assertTrue(active.standalone_vision)
        self.assertEqual(active.image_generation_api_key, "image-secret")
        self.assertEqual(active.image_generation_base_url, "https://image.example/v1")
        self.assertEqual(self.engine.reload_count, 1)
        self.assertEqual(self.engine.last_settings, active)
        running = self.store.path.read_bytes()
        deleted = self.client.post(BASE + "/presets-delete", json={"presetId": second_id}).json()
        self.assertTrue(deleted["ok"], deleted)
        self.assertEqual(self.store.path.read_bytes(), running)
        self.assertEqual(self.engine.reload_count, 1)
        self.assertEqual(len(deleted["presets"]), 1)
        self.assertEqual(deleted["activePresetId"], "")

    def test_update_uses_selected_secret_and_model_override_does_not_edit_the_preset(self) -> None:
        preset_id = self.save_second()
        updated = self.client.post(BASE + "/presets-save", json={
            "presetId": preset_id, "presetName": "重命名", "chatModel": "model-c", "apiKey": "",
        }).json()
        self.assertTrue(updated["ok"], updated)
        self.assertEqual(len(updated["presets"]), 1)
        self.assertEqual(self.presets.get(preset_id).settings.api_key, "second-secret")
        result = self.client.post(BASE, json={"presetId": preset_id, "chatModel": "one-off", "chatReasoningEffort": "low"}).json()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["activePresetId"], "")
        self.assertEqual(self.store.load().chat_model, "one-off")
        self.assertEqual(self.presets.get(preset_id).settings.chat_model, "model-c")
        self.assertEqual(self.presets.get(preset_id).name, "重命名")

    def test_unknown_or_deleted_id_never_falls_back_to_current_credentials(self) -> None:
        preset_id = self.save_second()
        self.presets.delete(preset_id)
        before = self.store.path.read_bytes()
        for operation in ("", "/models", "/test", "/presets-save", "/presets-delete"):
            with self.subTest(operation=operation):
                result = self.client.post(BASE + operation, json={"presetId": preset_id, "presetName": "bad"}).json()
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["reason"], "model_service_preset_not_found")
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.engine.reload_count, 0)
        self.assertFalse(self.observed)

    def test_changed_url_cannot_reuse_a_key_while_protocol_change_on_same_endpoint_keeps_it(self) -> None:
        preset_id = self.save_second()
        before = self.presets.path.read_bytes()
        for reference in ("", preset_id):
            for operation in ("", "/test", "/models", "/presets-save"):
                with self.subTest(reference=reference, operation=operation):
                    result = self.client.post(BASE + operation, json={
                        "presetId": reference, "presetName": "new", "apiKey": "",
                        "baseUrl": "https://third.example/v1",
                    }).json()
                    self.assertFalse(result["ok"], result)
                    self.assertEqual(result["reason"], "model_service_api_key_missing")
        self.assertEqual(self.presets.path.read_bytes(), before)
        self.assertFalse(self.observed)
        for reference, expected_key in (("", "first-secret"), (preset_id, "second-secret")):
            with self.subTest(reference=reference):
                for operation in ("/test", "/models"):
                    result = self.client.post(BASE + operation, json={
                        "presetId": reference, "protocol": "responses", "apiKey": "",
                    }).json()
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(self.observed[-1].api_key, expected_key)
        same_url_proto_edit = self.client.post(BASE + "/presets-save", json={
            "presetId": preset_id, "presetName": "同址切协议", "protocol": "responses", "apiKey": "",
        }).json()
        self.assertTrue(same_url_proto_edit["ok"], same_url_proto_edit)
        self.assertEqual(self.presets.get(preset_id).settings.api_key, "second-secret")
        result = self.client.post(BASE + "/presets-save", json={
            "presetId": preset_id, "presetName": "换连接", "baseUrl": "https://third.example/v1",
            "apiKey": "third-secret",
        }).json()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.presets.get(preset_id).settings.api_key, "third-secret")

    def test_blank_names_clear_key_and_ollama_without_credentials(self) -> None:
        rejected = self.client.post(BASE + "/presets-save", json={"presetName": "  "}).json()
        self.assertEqual(rejected["reason"], "model_service_preset_name_missing")
        self.assertFalse(self.presets.path.exists())
        preset_id = self.save_second()
        rejected = self.client.post(BASE + "/presets-save", json={
            "presetId": preset_id, "presetName": "clear", "clearApiKey": True,
        }).json()
        self.assertEqual(rejected["reason"], "model_service_api_key_missing")
        local = self.client.post(BASE + "/presets-save", json={
            "presetName": "本地", "providerId": "ollama", "chatModel": "local-model",
            "chatThinkingMode": "", "chatReasoningEffort": "",
        }).json()
        self.assertTrue(local["ok"], local)
        self.assertFalse(next(p for p in local["presets"] if p["id"] == local["presetId"])["hasApiKey"])

    def test_same_endpoint_can_hold_multiple_keys_and_probe_errors_redact_the_selected_key(self) -> None:
        first = self.client.post(BASE + "/presets-save", json={"presetName": "first"}).json()["presetId"]
        second = self.client.post(BASE + "/presets-save", json={
            "presetName": "same endpoint, another account", "apiKey": "other-account-secret",
        }).json()["presetId"]
        for preset_id, key in ((first, "first-secret"), (second, "other-account-secret")):
            response = self.client.post(BASE + "/test", json={"presetId": preset_id}).json()
            self.assertTrue(response["ok"], response)
            self.assertEqual(self.observed[-1].api_key, key)

        def fail(settings):
            raise RuntimeError(f"provider rejected key {settings.api_key}")

        app = FastAPI()
        app.include_router(build_model_services_router(store=self.store, config_module=build_config(),
            engine=self.engine, model_probe=fail, connection_tester=fail))
        with TestClient(app) as client:
            for operation in ("models", "test"):
                for api_key in ("", "new-input-secret"):
                    result = client.post(BASE + "/" + operation, json={"presetId": second, "apiKey": api_key}).json()
                    self.assertFalse(result["ok"], result)
                    self.assertIn("<redacted>", result["reason"])
                    self.assertNotIn("other-account-secret", json.dumps(result))
                    self.assertNotIn("new-input-secret", json.dumps(result))

    def test_catalog_failure_is_visible_and_does_not_break_manual_configuration(self) -> None:
        self.presets.path.write_text('{"apiKey":"broken-file-secret",', encoding="utf-8")
        read = self.client.get(BASE).json()
        self.assertTrue(read["ok"])
        self.assertEqual(read["presetsLoadStatus"], "invalid_config")
        self.assertEqual(read["presets"], [])
        before = self.presets.path.read_bytes()
        for operation in ("/presets-save", "/presets-delete"):
            result = self.client.post(BASE + operation, json={"presetName": "bad", "presetId": "bad"}).json()
            self.assertFalse(result["ok"])
            self.assertNotIn("broken-file-secret", json.dumps(result))
        manual = self.client.post(BASE, json={"chatReasoningEffort": "high"}).json()
        self.assertTrue(manual["ok"], manual)
        self.assertEqual(manual["presetsLoadStatus"], "invalid_config")
        self.assertEqual(self.presets.path.read_bytes(), before)

    def test_invalid_keys_never_reach_probe_save_or_reload(self) -> None:
        preset_id = self.save_second()
        active_before, presets_before = self.store.path.read_bytes(), self.presets.path.read_bytes()
        for invalid in ("test-key-中文", "test-key embedded", "test-key\x00embedded"):
            for operation in ("", "/presets-save", "/models", "/test"):
                with self.subTest(operation=operation, invalid=repr(invalid)):
                    result = self.client.post(BASE + operation, json={
                        "presetId": preset_id, "presetName": "invalid", "apiKey": invalid,
                    }).json()
                    self.assertFalse(result["ok"], result)
                    self.assertIn("API Key", result["reason"])
                    self.assertNotIn(invalid, json.dumps(result, ensure_ascii=False))
            for target, fields in (
                ("vision", {"visionApiKey": invalid}),
                ("subagent", {"subagent": {"mode": "independent", "providerId": "deepseek",
                                             "model": "child", "apiKey": invalid}}),
            ):
                for operation in ("/models", "/test"):
                    with self.subTest(operation=operation, target=target):
                        result = self.client.post(BASE + operation, json={"target": target, **fields}).json()
                        self.assertFalse(result["ok"], result)
                        self.assertIn("API Key", result["reason"])
                        self.assertNotIn(invalid, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.observed, [])
        self.assertEqual(self.engine.reload_count, 0)
        self.assertEqual(self.store.path.read_bytes(), active_before)
        self.assertEqual(self.presets.path.read_bytes(), presets_before)

    def test_legacy_invalid_key_stays_visible_and_can_be_repaired(self) -> None:
        invalid_id = self.save_second()
        healthy = self.client.post(BASE + "/presets-save", json={"presetName": "healthy"}).json()
        self.assertTrue(healthy["ok"], healthy)
        catalog = json.loads(self.presets.path.read_text(encoding="utf-8"))
        invalid_key = "legacy-key-中文"
        next(item for item in catalog["presets"] if item["id"] == invalid_id)["apiKey"] = invalid_key
        self.presets.path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        active_before, presets_before = self.store.path.read_bytes(), self.presets.path.read_bytes()
        snapshot = self.client.get(BASE).json()
        self.assertEqual(snapshot["presetsLoadStatus"], "ok")
        self.assertEqual({p["id"] for p in snapshot["presets"]}, {invalid_id, healthy["presetId"]})
        self.assertNotIn(invalid_key, json.dumps(snapshot, ensure_ascii=False))
        for operation in ("", "/presets-save", "/models", "/test"):
            with self.subTest(operation=operation):
                result = self.client.post(BASE + operation, json={
                    "presetId": invalid_id, "presetName": "repair pending",
                }).json()
                self.assertFalse(result["ok"], result)
                self.assertIn("API Key", result["reason"])
                self.assertNotIn(invalid_key, json.dumps(result, ensure_ascii=False))
        self.assertEqual(self.observed, [])
        self.assertEqual(self.engine.reload_count, 0)
        self.assertEqual(self.store.path.read_bytes(), active_before)
        self.assertEqual(self.presets.path.read_bytes(), presets_before)
        repaired = self.client.post(BASE + "/presets-save", json={
            "presetId": invalid_id, "presetName": "repaired", "apiKey": "new-valid-key",
        }).json()
        self.assertTrue(repaired["ok"], repaired)
        self.assertEqual(self.presets.get(invalid_id).settings.api_key, "new-valid-key")
        self.assertEqual(self.store.path.read_bytes(), active_before)
        probe = self.client.post(BASE + "/test", json={"presetId": invalid_id}).json()
        self.assertTrue(probe["ok"], probe)
        self.assertEqual(self.observed[-1].api_key, "new-valid-key")
        applied = self.client.post(BASE, json={"presetId": invalid_id}).json()
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(self.store.load().api_key, "new-valid-key")
        self.assertEqual(self.engine.reload_count, 1)

    def test_bot_catalogs_are_separate_and_concurrent_saves_do_not_drop_entries(self) -> None:
        settings = self.store.load()
        other = ModelServicePresetStore(self.root / "other" / "model_service_presets.json")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda n: self.presets.save(preset_id="", name=f"route-{n}", settings=settings), range(10)))
        self.assertEqual(len(self.presets.load()), 10)
        self.assertEqual(other.load(), [])
        with self.assertRaisesRegex(ValueError, "preset_not_found"):
            other.get(self.presets.load()[0].id)

    def test_catalog_lists_by_name_while_the_file_keeps_save_order(self) -> None:
        for name in ("zeta", "Alpha", "beta"):
            self.presets.save(preset_id="", name=name, settings=settings_from_mapping({
                "providerId": "openai_compatible", "protocol": "openai",
                "baseUrl": f"https://{name.lower()}.example/v1",
                "apiKey": f"{name}-fixture-key", "chatModel": f"{name}-model",
            }))
        self.assertEqual([p.name for p in self.presets.load()], ["zeta", "Alpha", "beta"])
        read = self.client.get(BASE).json()
        self.assertEqual([p["name"] for p in read["presets"]], ["Alpha", "beta", "zeta"])
        self.assertEqual(read["activePresetId"], "")

    def test_matching_active_preset_keeps_its_marker_after_display_reordering(self) -> None:
        active = self.store.load()
        first = self.presets.save(preset_id="", name="同名甲", settings=active)
        self.presets.save(preset_id="", name="同名乙", settings=active)
        read = self.client.get(BASE).json()
        self.assertEqual([p["name"] for p in read["presets"]], ["同名乙", "同名甲"])
        self.assertEqual(read["activePresetId"], first.id)

    def test_failed_atomic_write_preserves_previous_catalog(self) -> None:
        self.save_second()
        before = self.presets.path.read_bytes()
        with patch("companion_v01.configuration.models.presets.os.replace", side_effect=OSError("fixture failure")):
            result = self.client.post(BASE + "/presets-save", json={"presetName": "no write"}).json()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "model_service_presets_write_failed")
        self.assertEqual(self.presets.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_preset_mutations_use_existing_admin_authorization(self) -> None:
        app = FastAPI()
        app.include_router(build_model_services_router(
            store=self.store, config_module=build_config(), engine=self.engine,
            admin_auth=AdminWriteAuth(token="admin-secret", require_token=True, allow_loopback_without_token=False),
        ))
        with TestClient(app) as client:
            for operation in ("presets-save", "presets-delete"):
                response = client.post(BASE + "/" + operation, json={"presetName": "bad"})
                self.assertEqual(response.status_code, 401)
        self.assertFalse(self.presets.path.exists())

    def save_bundle(self) -> str:
        result = self.client.post(BASE + "/presets-save", json={
            "presetName": "独立组合", "presetSource": "new", "providerId": "openai_compatible",
            "protocol": "openai", "baseUrl": "https://bundle.example/v1", "apiKey": "bundle-main-key",
            "chatModel": "bundle-main", "chatReasoningEffort": "high", "useForVision": True,
            "standaloneVision": True, "visionBaseUrl": "https://bundle-vision.example/v1",
            "visionApiProtocol": "responses", "visionApiKey": "bundle-vision-key", "visionModel": "bundle-vision",
            "subagent": {"mode": "independent", "providerId": "openai_compatible", "protocol": "responses",
                         "baseUrl": "https://bundle-child.example/v1", "apiKey": "bundle-child-key",
                         "model": "bundle-child", "reasoningEffort": "low", "timeoutSeconds": 50},
        }).json()
        self.assertTrue(result["ok"], result)
        return result["presetId"]

    def test_full_combinations_probe_without_applying_and_restore_all_three_connections(self) -> None:
        original = self.store.load()
        first = self.client.post(BASE + "/presets-save", json={"presetName": "原组合", "presetSource": "current"}).json()["presetId"]
        before = self.store.path.read_bytes()
        second = self.save_bundle()
        saved = self.presets.get(second).settings
        self.assertEqual(self.store.path.read_bytes(), before)
        for target, model, key in (("", "bundle-main", "bundle-main-key"),
                                  ("vision", "bundle-vision", "bundle-vision-key"),
                                  ("subagent", "bundle-child", "bundle-child-key")):
            for operation in ("models", "test"):
                result = self.client.post(BASE + "/" + operation, json={"presetId": second, "target": target}).json()
                self.assertTrue(result["ok"], result)
                self.assertEqual((self.observed[-1].chat_model, self.observed[-1].api_key), (model, key))
        self.assertEqual(self.store.path.read_bytes(), before)
        for preset_id, expected in ((second, saved), (first, original), (second, saved), (first, original)):
            result = self.client.post(BASE, json={"presetId": preset_id}).json()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["activePresetId"], preset_id)
            current = self.store.load()
            self.assertEqual((current.chat_model, current.api_key, current.chat_reasoning_effort),
                             (expected.chat_model, expected.api_key, expected.chat_reasoning_effort))
            self.assertEqual((current.vision_base_url, current.vision_api_key, current.vision_model),
                             (expected.vision_base_url, expected.vision_api_key, expected.vision_model))
            self.assertEqual(current.subagent, expected.subagent)
            self.assertEqual(current.image_generation_api_key, "image-secret")
            for secret in ("bundle-main-key", "bundle-vision-key", "bundle-child-key", "vision-secret", "child-secret"):
                self.assertNotIn(secret, json.dumps(result))

    def test_new_blank_form_never_borrows_current_keys_and_incomplete_children_cannot_be_saved(self) -> None:
        current = self.store.load()
        main = {"presetName": "new", "presetSource": "new", "providerId": current.provider_id,
                "protocol": current.protocol, "baseUrl": current.base_url, "chatModel": current.chat_model}
        for operation in ("presets-save", "test", "models"):
            result = self.client.post(BASE + "/" + operation, json=main).json()
            self.assertEqual(result["reason"], "model_service_api_key_missing")
        main["apiKey"] = "new-main-key"
        vision = {"standaloneVision": True, "visionBaseUrl": current.vision_base_url,
                  "visionApiProtocol": current.vision_api_protocol, "visionModel": current.vision_model}
        result = self.client.post(BASE + "/presets-save", json={**main, **vision}).json()
        self.assertEqual(result["reason"], "model_service_api_key_missing")
        child = {"mode": "independent", "providerId": current.subagent.provider_id,
                 "protocol": current.subagent.protocol, "baseUrl": current.subagent.base_url, "model": current.subagent.model}
        result = self.client.post(BASE + "/presets-save", json={**main, "subagent": child}).json()
        self.assertEqual(result["reason"], "model_service_api_key_missing")
        self.assertFalse(self.presets.path.exists())
        self.assertEqual(self.store.load(), current)
        self.assertEqual(self.engine.reload_count, 0)

    def test_edit_uses_selected_vision_and_child_keys_across_protocols_and_rejects_changed_urls(self) -> None:
        preset_id = self.save_bundle()
        for changes in ({"visionApiKey": "", "visionModel": "edited-vision"},
                        {"visionApiProtocol": "openai", "visionApiKey": ""},
                        {"subagent": {"mode": "independent", "baseUrl": "https://bundle-child.example/v1",
                                      "protocol": "responses", "model": "edited-child", "apiKey": ""}},
                        {"subagent": {"mode": "independent", "baseUrl": "https://bundle-child.example/v1",
                                      "protocol": "openai", "model": "edited-child", "apiKey": ""}}):
            result = self.client.post(BASE + "/presets-save", json={"presetId": preset_id, "presetName": "edited", **changes}).json()
            self.assertTrue(result["ok"], result)
            self.assertEqual(self.presets.get(preset_id).settings.vision_api_key, "bundle-vision-key")
            self.assertEqual(self.presets.get(preset_id).settings.subagent.api_key, "bundle-child-key")
        before = self.presets.path.read_bytes()
        for changes in ({"visionBaseUrl": "https://changed.example/v1"},
                        {"subagent": {"mode": "independent", "baseUrl": "https://changed-child.example/v1",
                                      "protocol": "responses", "model": "child"}}):
            result = self.client.post(BASE + "/presets-save", json={"presetId": preset_id, "presetName": "bad", **changes}).json()
            self.assertEqual(result["reason"], "model_service_api_key_missing")
        self.assertEqual(self.presets.path.read_bytes(), before)

    def test_legacy_main_only_presets_remain_explicit_and_upgrade_on_edit(self) -> None:
        self.presets.path.write_text(json.dumps({"schemaVersion": 1, "presets": [
            {"id": "old", "name": "旧连接", "providerId": "openai_compatible", "protocol": "openai",
             "baseUrl": "https://old.example/v1", "apiKey": "old-key", "chatModel": "old-model"}]}), encoding="utf-8")
        self.assertEqual(self.client.get(BASE).json()["presets"][0]["scope"], "main")
        before = self.presets.path.read_bytes()
        result = self.client.post(BASE, json={"presetId": "old"}).json()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.store.load().vision_api_key, "vision-secret")
        self.assertEqual(self.store.load().subagent.api_key, "child-secret")
        self.assertEqual(self.presets.path.read_bytes(), before)
        self.save_bundle()
        self.assertEqual(self.presets.get("old").scope, "main")
        result = self.client.post(BASE + "/presets-save", json={"presetId": "old", "presetName": "升级组合"}).json()
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.presets.get("old").scope, "bundle")
        self.assertEqual(self.presets.get("old").settings.subagent.api_key, "child-secret")

    def test_active_bundle_marker_includes_vision_and_child_settings(self) -> None:
        preset_id = self.save_bundle()
        self.client.post(BASE, json={"presetId": preset_id})
        changed = self.client.post(BASE, json={"visionModel": "different"}).json()
        self.assertTrue(changed["ok"], changed)
        self.assertEqual(changed["activePresetId"], "")
        restored = self.client.post(BASE, json={"presetId": preset_id}).json()
        self.assertEqual(restored["activePresetId"], preset_id)
        changed = self.client.post(BASE, json={"subagent": {"mode": "inherit"}}).json()
        self.assertTrue(changed["ok"], changed)
        self.assertEqual(changed["activePresetId"], "")

    def test_combinations_can_disable_vision_and_follow_or_share_the_new_primary(self) -> None:
        for mode in ("inherit", "shared_service"):
            result = self.client.post(BASE + "/presets-save", json={
                "presetName": mode, "presetSource": "new", "providerId": "openai_compatible",
                "protocol": "openai", "baseUrl": "https://shared.example/v1", "apiKey": "shared-key",
                "chatModel": "primary", "chatReasoningEffort": "high", "useForVision": False,
                "subagent": {"mode": mode, "model": "light-child", "reasoningEffort": "low"},
            }).json()
            self.assertTrue(result["ok"], result)
            preset_id = result["presetId"]
            applied = self.client.post(BASE, json={"presetId": preset_id}).json()
            self.assertTrue(applied["ok"], applied)
            self.assertEqual(applied["activePresetId"], preset_id)
            active = self.store.load()
            self.assertFalse(active.use_for_vision)
            self.assertEqual(active.vision_api_key, "")
            self.assertEqual(active.subagent.api_key, "shared-key")
            self.assertEqual(active.subagent.model, "primary" if mode == "inherit" else "light-child")
            self.assertEqual(active.subagent.reasoning_effort, "high" if mode == "inherit" else "low")
            self.assertFalse(next(p for p in applied["presets"] if p["id"] == preset_id)["subagent"]["hasApiKey"])

    def test_shared_service_preset_reaches_runtime_only_after_apply(self) -> None:
        config = build_config()
        initial = BotSettingsView.from_config(config).with_model_service(self.store.load())

        # Keep the real Bot -> engine -> LLM reload and child-route resolver.
        # Only transport creation is replaced; no external requests are made.
        def transport(**kwargs):
            return SimpleNamespace(base_url=kwargs["base_url"], api_key=kwargs["api_key"],
                                   _akane_protocol=kwargs["protocol"])

        with patch.object(LLMRuntime, "_build_llm_client", side_effect=transport):
            llm = LLMRuntime(settings=initial, config_module=SimpleNamespace(), log_dir=self.root,
                             route_coordinator=RouteCooldownCoordinator())
            engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
            engine.llm, engine.settings, engine.vision_service = llm, initial, None
            runtime = BotRuntime.__new__(BotRuntime)
            runtime.engine, runtime.settings = engine, initial
            runtime.config_module, runtime.qq_gateway = config, None
            app = FastAPI()
            app.include_router(build_model_services_router(
                store=self.store, config_module=config, engine=engine,
                reload_model_services=runtime.reload_model_services))

            with TestClient(app) as client:
                before = self.store.path.read_bytes()
                saved = client.post(BASE + "/presets-save", json={
                    "presetName": "共享服务不同模型", "presetSource": "new",
                    "providerId": "openai_compatible", "protocol": "openai",
                    "baseUrl": "https://shared.example/v1", "apiKey": "shared-fixture-key",
                    "chatModel": "main-model", "useForVision": False,
                    "subagent": {"mode": "shared_service", "model": "different-child",
                                 "thinkingMode": "enabled", "reasoningEffort": "low",
                                 "maxOutputTokens": 2048, "timeoutSeconds": 45},
                }).json()
                self.assertTrue(saved["ok"], saved)
                preset_id = saved["presetId"]
                self.assertEqual(self.store.path.read_bytes(), before)
                self.assertIs(llm.settings, initial)
                self.assertEqual(resolve_subagent_route(engine).mode, "independent")
                catalog = client.get(BASE).json()
                self.assertEqual(catalog["subagent"]["mode"], "independent")
                self.assertEqual(catalog["presets"][0]["subagent"]["mode"], "shared_service")
                entry = json.loads(self.presets.path.read_text(encoding="utf-8"))["presets"][0]
                self.assertEqual(entry["subagent"]["mode"], "shared_service")

                # Repeated application, partial primary edits, switching away and
                # returning must all read the saved child intent, not inherit it.
                for payload in ({"presetId": preset_id}, {"presetId": preset_id},
                                {"chatModel": "edited-main"}, {"presetId": preset_id}):
                    applied = client.post(BASE, json=payload).json()
                    self.assertTrue(applied["ok"], applied)
                    self.assertEqual(applied["runtime"]["llm"]["status"], "reloaded")
                    self.assertEqual(applied["subagent"]["mode"], "shared_service")
                    self.assertEqual(client.get(BASE).json()["subagent"]["mode"], "shared_service")
                    persisted = ModelServiceConfigStore(self.store.path).load()
                    self.assertEqual(persisted.subagent.mode, "shared_service")
                    self.assertEqual(persisted.subagent.model, "different-child")
                    self.assertEqual(runtime.settings.subagent, persisted.subagent)
                    self.assertIs(engine.settings, runtime.settings)
                    self.assertIs(llm.settings, runtime.settings)
                    route = resolve_subagent_route(engine)
                    self.assertEqual((route.mode, route.target.model), ("shared_service", "different-child"))
                    self.assertEqual(route.target.bundle.client.base_url, persisted.base_url)
                    self.assertEqual(route.target.bundle.client.api_key, persisted.api_key)
                    self.assertEqual((route.thinking_mode, route.reasoning_effort,
                                      route.max_output_tokens, route.timeout_seconds),
                                     ("enabled", "low", 2048, 45))
                    self.assertEqual(llm.chat.model, persisted.chat_model)

                switched = client.post(BASE, json={"subagent": {"mode": "inherit"}}).json()
                self.assertTrue(switched["ok"], switched)
                self.assertEqual(resolve_subagent_route(engine).target.model, "main-model")
                restored = client.post(BASE, json={"presetId": preset_id}).json()
                self.assertTrue(restored["ok"], restored)
                self.assertEqual(restored["activePresetId"], preset_id)
                self.assertEqual(resolve_subagent_route(engine).target.model, "different-child")

    def test_probe_failures_redact_each_selected_combination_key(self) -> None:
        preset_id = self.save_bundle()

        def fail(settings):
            raise RuntimeError(f"provider rejected {settings.api_key}")

        app = FastAPI()
        app.include_router(build_model_services_router(store=self.store, config_module=build_config(),
            engine=self.engine, model_probe=fail, connection_tester=fail, vision_tester=fail))
        with TestClient(app) as client:
            for target in ("", "vision", "subagent"):
                result = client.post(BASE + "/test", json={"presetId": preset_id, "target": target}).json()
                self.assertFalse(result["ok"], result)
                self.assertIn("<redacted>", result["reason"])
                for secret in ("bundle-main-key", "bundle-vision-key", "bundle-child-key"):
                    self.assertNotIn(secret, json.dumps(result))
if __name__ == "__main__":
    unittest.main()
