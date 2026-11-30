from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from companion_v01.configuration.models.candidates import prepare_model_probe_settings
from companion_v01.configuration.models.editing import reusable_main_secret, reusable_vision_secret
from companion_v01.configuration.models.parsing import settings_from_mapping
from companion_v01.configuration.models.providers import normalize_model_connection, same_credential_endpoint
from companion_v01.configuration.models.service import ModelServiceConfiguration
from companion_v01.configuration.models.storage import ModelServiceConfigStore


def profile():
    return settings_from_mapping({
        "providerId": "openai_compatible", "protocol": "openai", "baseUrl": "https://main.example/v1",
        "apiKey": "audit-main-fake", "chatModel": "main-model", "standaloneVision": True,
        "visionApiProtocol": "openai", "visionBaseUrl": "https://vision.example/v1",
        "visionApiKey": "audit-vision-fake", "visionModel": "vision-model",
        "subagent": {"mode": "independent", "providerId": "openai_compatible", "protocol": "openai",
            "baseUrl": "https://child.example/v1", "apiKey": "audit-child-fake", "model": "child-model"},
    })


class ModelConnectionIdentityTests(unittest.TestCase):
    def test_identity_normalization_is_idempotent_and_does_not_widen_endpoints(self):
        for suffix in ("", "/", "/models", "/chat/completions"):
            identity = normalize_model_connection(provider_id="openai_compatible", protocol="OPENAI",
                base_url="https://service.example/v1" + suffix)
            self.assertEqual(identity.base_url, "https://service.example/v1")
            self.assertEqual(normalize_model_connection(provider_id=identity.provider_id,
                protocol=identity.protocol, base_url=identity.base_url), identity)
            for changed in ({"provider_id": "openai"}, {"protocol": "responses"},
                            {"base_url": "https://other.example/v1"}, {"base_url": "https://service.example/other"}):
                args = {"provider_id": identity.provider_id, "protocol": identity.protocol, "base_url": identity.base_url}
                args.update(changed)
                self.assertNotEqual(normalize_model_connection(**args), identity)

    def test_main_vision_child_retain_only_their_own_equivalent_connection_key(self):
        existing = profile()
        for suffix in ("/", "/models", "/chat/completions"):
            with self.subTest(suffix=suffix):
                self.assertEqual(reusable_main_secret({"providerId": existing.provider_id, "protocol": "OPENAI",
                    "baseUrl": existing.base_url + suffix}, existing), existing.api_key)
                self.assertEqual(reusable_vision_secret({"visionApiProtocol": "OPENAI",
                    "visionBaseUrl": existing.vision_base_url + suffix}, existing), existing.vision_api_key)
                parsed = settings_from_mapping({"subagent": {"mode": "independent", "providerId": "openai_compatible",
                    "protocol": "OPENAI", "baseUrl": existing.subagent.base_url + suffix, "model": "child-model"}},
                    existing_subagent=existing.subagent, validate_primary=False)
                self.assertEqual(parsed.subagent.api_key, existing.subagent.api_key)

    def test_same_endpoint_retains_key_across_protocol_or_provider_changes_but_different_url_cannot(self):
        existing = profile()
        for changed in ({"providerId": "openai"}, {"protocol": "responses"}):
            main = {"providerId": existing.provider_id, "protocol": existing.protocol, "baseUrl": existing.base_url}
            main.update(changed)
            self.assertEqual(reusable_main_secret(main, existing), existing.api_key)
            child = {"mode": "independent", "providerId": existing.subagent.provider_id,
                "protocol": existing.subagent.protocol, "baseUrl": existing.subagent.base_url, "model": "child-model"}
            child.update(changed)
            parsed = settings_from_mapping({"subagent": child}, existing_subagent=existing.subagent, validate_primary=False)
            self.assertEqual(parsed.subagent.api_key, existing.subagent.api_key)
        self.assertEqual(reusable_vision_secret({"visionApiProtocol": "responses"}, existing), existing.vision_api_key)

        main_other = {"providerId": existing.provider_id, "protocol": existing.protocol, "baseUrl": "https://other.example/v1"}
        self.assertEqual(reusable_main_secret(main_other, existing), "")
        child_other = {"mode": "independent", "providerId": existing.subagent.provider_id,
            "protocol": existing.subagent.protocol, "baseUrl": "https://other.example/v1", "model": "child-model"}
        parsed_other = settings_from_mapping({"subagent": child_other}, existing_subagent=existing.subagent, validate_primary=False)
        self.assertEqual(parsed_other.subagent.api_key, "")
        self.assertEqual(reusable_vision_secret({"visionBaseUrl": "https://other.example/v1"}, existing), "")

    def test_explicit_clear_is_not_undone_by_equivalent_identity(self):
        existing = profile()
        parsed = settings_from_mapping({"clearApiKey": True, "clearVisionApiKey": True,
            "subagent": {"mode": "independent", "providerId": existing.subagent.provider_id,
                "protocol": existing.subagent.protocol, "baseUrl": existing.subagent.base_url,
                "model": "child-model", "clearApiKey": True}}, existing_api_key=existing.api_key,
            existing_vision_api_key=existing.vision_api_key, existing_subagent=existing.subagent, validate_primary=False)
        self.assertEqual((parsed.api_key, parsed.vision_api_key, parsed.subagent.api_key), ("", "", ""))

    def test_unchanged_raw_endpoint_keeps_each_own_key_when_protocol_normalization_changes(self):
        existing = replace(profile(), protocol="anthropic", base_url="https://main.example/v1/messages",
            vision_api_protocol="anthropic", vision_base_url="https://vision.example/v1/messages")
        existing = replace(existing, subagent=replace(existing.subagent, protocol="anthropic",
            base_url="https://child.example/v1/messages"))
        self.assertEqual(reusable_main_secret({"protocol": "responses", "baseUrl": existing.base_url}, existing), existing.api_key)
        self.assertEqual(reusable_vision_secret({"visionApiProtocol": "responses"}, existing), existing.vision_api_key)
        parsed = settings_from_mapping({"subagent": {"mode": "independent", "protocol": "responses",
            "baseUrl": existing.subagent.base_url, "model": "child-model"}},
            existing_subagent=existing.subagent, validate_primary=False)
        self.assertEqual(parsed.subagent.api_key, existing.subagent.api_key)

    def test_raw_endpoint_equivalence_does_not_widen_to_other_destinations(self):
        original = "https://gateway.example/v1/messages"
        self.assertTrue(same_credential_endpoint(original + "/", "responses", original, "anthropic"))
        self.assertTrue(same_credential_endpoint("https://gateway.example/v1", "responses", original, "anthropic"))
        self.assertFalse(same_credential_endpoint(original, "responses", "https://gateway.example/v1", "responses"))
        for changed in ("http://gateway.example/v1/messages", "https://other.example/v1/messages",
                "https://gateway.example:8443/v1/messages", "https://gateway.example/other/messages",
                original + "?route=other", ""):
            with self.subTest(changed=changed):
                self.assertFalse(same_credential_endpoint(changed, "responses", original, "anthropic"))

    def test_service_prepares_protocol_only_edit_from_environment_full_endpoints_without_writes(self):
        config = SimpleNamespace(CHAT_API_PROTOCOL="anthropic", CHAT_BASE_URL="https://main.example/v1/messages",
            CHAT_API_KEY="env-main-fixture", CHAT_MODEL_NAME="main-model", VISION_MODEL_NAME="vision-model",
            VISION_API_PROTOCOL="anthropic", VISION_BASE_URL="https://vision.example/v1/messages",
            VISION_API_KEY="env-vision-fixture", VISION_ENABLED=True)
        with tempfile.TemporaryDirectory() as directory:
            store = ModelServiceConfigStore(Path(directory) / "models.json")
            service = ModelServiceConfiguration(store=store, config_module=config, reload_model_services=lambda _s: {})
            effective = service.prepare({})
            self.assertTrue(effective.standalone_vision)
            self.assertTrue(effective.use_for_vision)
            for changes in ({"protocol": "responses"}, {"visionApiProtocol": "responses"},
                    {"protocol": "responses", "visionApiProtocol": "responses"}):
                with self.subTest(changes=changes):
                    prepared = service.prepare(changes)
                    self.assertEqual(prepared.api_key, "env-main-fixture")
                    self.assertEqual(prepared.vision_api_key, "env-vision-fixture")
            self.assertFalse(store.path.exists())

    def test_vision_save_and_probe_share_normalized_connection_identity_without_saving_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ModelServiceConfigStore(Path(directory) / "models.json")
            existing = profile()
            store.save(existing)
            service = ModelServiceConfiguration(store=store, config_module=SimpleNamespace(),
                reload_model_services=lambda _settings: {"status": "reloaded"})
            edit = {"visionBaseUrl": existing.vision_base_url + "/models", "visionApiProtocol": "OPENAI"}
            prepared = service.prepare(dict(edit))
            before = store.path.read_bytes()
            _, target = prepare_model_probe_settings(payload={**edit, "visionModel": "vision-model", "standaloneVision": True},
                target="vision", existing_settings=existing, existing=existing.api_key, require_model=True)
            self.assertEqual((prepared.vision_base_url, prepared.vision_api_key), (target.base_url, target.api_key))
            self.assertEqual(target.api_key, existing.vision_api_key)
            self.assertEqual(store.path.read_bytes(), before)

    def test_new_preset_does_not_borrow_current_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ModelServiceConfigStore(Path(directory) / "models.json")
            existing = profile()
            store.save(existing)
            service = ModelServiceConfiguration(store=store, config_module=SimpleNamespace(), reload_model_services=lambda _s: {})
            with self.assertRaisesRegex(ValueError, "model_service_api_key_missing"):
                service.prepare({"presetSource": "new", "providerId": existing.provider_id,
                    "protocol": existing.protocol, "baseUrl": existing.base_url + "/models", "chatModel": "main-model"})

    def test_auto_vision_protocol_is_resolved_before_endpoint_identity(self):
        parsed = settings_from_mapping({"visionApiProtocol": "auto", "visionBaseUrl": "https://api.anthropic.com/v1/messages"},
            validate_primary=False)
        self.assertEqual((parsed.vision_api_protocol, parsed.vision_base_url), ("anthropic", "https://api.anthropic.com/v1"))


if __name__ == "__main__":
    unittest.main()
