from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from companion_v01.configuration import catalog as sc
from companion_v01.routes.control_center import build_control_center_router


class SettingsCatalogDriftTests(unittest.TestCase):
    """The drift guard: this is what makes a new feature's switch auto-surface.
    Add a Settings field without a catalog entry and this test goes red."""

    def test_every_settings_field_is_catalogued_or_excluded(self) -> None:
        fields = set(config.Settings.model_fields.keys())
        missing = fields - sc.declared_keys() - sc.EXCLUDED_KEYS
        self.assertEqual(missing, set(), f"new Settings fields not in catalog: {sorted(missing)}")

    def test_catalog_has_no_stale_keys(self) -> None:
        fields = set(config.Settings.model_fields.keys())
        stale = sc.declared_keys() - fields
        self.assertEqual(stale, set(), f"catalog declares fields that no longer exist: {sorted(stale)}")

    def test_fixed_memory_backend_is_not_advertised_as_a_setting(self) -> None:
        self.assertEqual(config.MEMORY_BACKEND, "memcore")
        self.assertNotIn("MEMORY_BACKEND", config.Settings.model_fields)
        self.assertNotIn("MEMORY_BACKEND", sc.declared_keys())
        catalog = sc.build_settings_catalog()
        self.assertNotIn("MEMORY_BACKEND", {
            entry["key"] for group in catalog["categories"] for entry in group["settings"]
        })

    def test_scopes_are_valid(self) -> None:
        catalog = sc.build_settings_catalog()
        for group in catalog["categories"]:
            for entry in group["settings"]:
                self.assertIn(entry["scope"], sc.VALID_SCOPES, entry["key"])

    def test_categories_carry_valid_tier_with_both_present(self) -> None:
        catalog = sc.build_settings_catalog()
        tiers = {group["tier"] for group in catalog["categories"]}
        self.assertTrue(tiers.issubset(sc.VALID_TIERS), tiers)
        self.assertIn(sc.TIER_COMMON, tiers)
        self.assertIn(sc.TIER_ADVANCED, tiers)
        # 1b feedback: the experimental multi-access group folds into advanced,
        # while QQ (the user relies on it) stays common.
        by_cat = {group["category"]: group["tier"] for group in catalog["categories"]}
        pub = next(name for name in by_cat if "公开访问" in name)
        self.assertEqual(by_cat[pub], sc.TIER_ADVANCED)
        qq = next(name for name in by_cat if name.startswith("QQ"))
        self.assertEqual(by_cat[qq], sc.TIER_COMMON)

    def test_sensitive_entries_never_expose_value_or_default(self) -> None:
        catalog = sc.build_settings_catalog()
        sensitive = [e for g in catalog["categories"] for e in g["settings"] if e["sensitive"]]
        self.assertTrue(sensitive, "expected API keys / cookie fields to be flagged sensitive")
        for entry in sensitive:
            self.assertNotIn("current", entry)
            self.assertNotIn("default", entry)
            self.assertIn("isSet", entry)

    def test_embedding_api_key_is_catalogued_as_sensitive(self) -> None:
        catalog = sc.build_settings_catalog()
        entries = {
            entry["key"]: entry
            for group in catalog["categories"]
            for entry in group["settings"]
        }
        self.assertTrue(entries["EMBEDDING_API_KEY"]["sensitive"])
        self.assertNotIn("default", entries["EMBEDDING_API_KEY"])

    def test_managed_entries_are_read_only_and_named(self) -> None:
        catalog = sc.build_settings_catalog()
        entries = {
            e["key"]: e
            for group in catalog["categories"]
            for e in group["settings"]
        }
        self.assertEqual(entries["STREAMING_TTS_ENABLED"]["managedIn"], sc.MANAGED_CAPABILITIES)
        self.assertFalse(entries["STREAMING_TTS_ENABLED"]["editable"])
        self.assertEqual(entries["VISION_BASE_URL"]["managedIn"], sc.MANAGED_MODEL_SERVICE)
        self.assertFalse(entries["VISION_BASE_URL"]["editable"])

    def test_memcore_compaction_settings_catalog_entries(self) -> None:
        for mode, trigger, ratio in (("chat_prefix", 123456, 0.83), ("independent", 200000, 0.9)):
            with self.subTest(mode=mode, trigger=trigger):
                catalog = sc.build_settings_catalog(
                    SimpleNamespace(
                        MEMCORE_COMPACTION_REQUEST_MODE=mode,
                        MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER=trigger,
                        MEMCORE_HISTORY_COMPACTION_RATIO=ratio,
                    )
                )
                entries = {e["key"]: e for group in catalog["categories"] for e in group["settings"]}
                req_mode = entries["MEMCORE_COMPACTION_REQUEST_MODE"]
                token_trig = entries["MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER"]
                history_ratio = entries["MEMCORE_HISTORY_COMPACTION_RATIO"]
                self.assertEqual(req_mode["current"], mode)
                self.assertIs(type(req_mode["current"]), str)
                self.assertEqual(token_trig["current"], trigger)
                self.assertIs(type(token_trig["current"]), int)
                self.assertEqual(history_ratio["current"], ratio)
                self.assertIs(type(history_ratio["current"]), float)
                for old_key in ("MEMCORE_WORKING_TOKEN_TRIGGER", "MEMCORE_RAW_TOKEN_TRIGGER", "MEMCORE_OPERATION_PROJECTION_POLICY"):
                    self.assertNotIn(old_key, entries)
        for key in (
            "MEMCORE_COMPACTION_REQUEST_MODE",
            "MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER",
            "MEMCORE_HISTORY_COMPACTION_RATIO",
            "MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER",
            "MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO",
            "MEMCORE_CHARACTER_EPISODIC_VISIBLE_MAX",
            "MEMCORE_CHARACTER_EPISODIC_COMPACT_TRIGGER_COUNT",
            "MEMCORE_CHARACTER_EPISODIC_COMPACT_BATCH_SIZE",
            "MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT",
        ):
                    self.assertEqual(entries[key]["scope"], sc.SCOPE_RESTART_CLIENT)
                    self.assertFalse(entries[key]["editable"])
                    self.assertFalse(entries[key]["sensitive"])
                    self.assertNotIn(key, sc.MEMORY_RESTART_KEYS)

    def test_external_huggingface_and_current_attention_keys_are_recognized(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            env_path.write_text(
                "HF_ENDPOINT=https://example.invalid\n"
                "QQ_GROUP_ATTENTION_TTL_SECONDS=120\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"AKANE_ENV_FILE": str(env_path)}),
                patch.object(config.logger, "warning") as warning,
            ):
                config._warn_unknown_env_keys(config.Settings(_env_file=None))
            warning.assert_not_called()

    def test_retired_and_renamed_keys_receive_migration_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            env_path = Path(temp_dir) / ".env"
            env_path.write_text(
                "FINANCE_ASSISTANT_ENABLED=false\n"
                "MAX_TASK_WORKER_ROUNDS=3\n"
                "WEB_IDENTITY_MODE=owner\n"
                "MEMORY_BACKEND=legacy\n"
                "QQ_GROUP_FOLLOW_TTL_SECONDS=120\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"AKANE_ENV_FILE": str(env_path)}),
                patch.object(config.logger, "warning") as warning,
            ):
                config._warn_unknown_env_keys(config.Settings(_env_file=None))
            rendered = "\n".join(
                str(call.args[0]) % tuple(call.args[1:]) for call in warning.call_args_list
            )
            self.assertIn("FINANCE_ASSISTANT_ENABLED", rendered)
            self.assertIn("MAX_TASK_WORKER_ROUNDS", rendered)
            self.assertIn("WEB_IDENTITY_MODE", rendered)
            self.assertIn("MEMORY_BACKEND", rendered)
            self.assertIn(
                "QQ_GROUP_FOLLOW_TTL_SECONDS->QQ_GROUP_ATTENTION_TTL_SECONDS",
                rendered,
            )


class SettingsCatalogEndpointTests(unittest.TestCase):
    def _client(self) -> TestClient:
        app = FastAPI()
        app.include_router(build_control_center_router())
        return TestClient(app)

    def test_endpoint_returns_catalog(self) -> None:
        resp = self._client().get("/control-center/settings-catalog")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "available")
        self.assertTrue(body["categories"])
        self.assertIn("scopeLegend", body)

    def test_endpoint_does_not_leak_secret_values(self) -> None:
        original = config.TEXT_API_KEY
        try:
            config.TEXT_API_KEY = "fake-key-leaktest-DEADBEEF-must-not-appear"
            resp = self._client().get("/control-center/settings-catalog")
            self.assertEqual(resp.status_code, 200)
            self.assertNotIn("fake-key-leaktest-DEADBEEF-must-not-appear", resp.text)
        finally:
            config.TEXT_API_KEY = original


if __name__ == "__main__":
    unittest.main()
