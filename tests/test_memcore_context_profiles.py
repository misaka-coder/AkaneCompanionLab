"""Tests for independent character (incl. QQ group) vs work MemCore profiles."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import config
from companion_v01.configuration.memcore_profiles import (
    MemcoreContextProfile,
    MemcoreContextProfiles,
    MemcoreProfilesError,
    MemcoreProfilesStore,
    baseline_memcore_profiles,
    build_context_profiles_snapshot,
)
from companion_v01.memcore_integration.runtime import MemcoreManager


class MemcoreContextProfilesStoreTests(unittest.TestCase):
    def test_baseline_follows_work_when_character_overrides_unset(self):
        cfg = SimpleNamespace(
            MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER=200_000,
            MEMCORE_HISTORY_COMPACTION_RATIO=0.9,
            EPISODIC_VISIBLE_MAX=10,
            EPISODIC_COMPACT_TRIGGER_COUNT=10,
            EPISODIC_COMPACT_BATCH_SIZE=5,
            SEMANTIC_VISIBLE_LIMIT=3,
            MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER=None,
            MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO=None,
            MEMCORE_CHARACTER_EPISODIC_VISIBLE_MAX=None,
            MEMCORE_CHARACTER_EPISODIC_COMPACT_TRIGGER_COUNT=None,
            MEMCORE_CHARACTER_EPISODIC_COMPACT_BATCH_SIZE=None,
            MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT=None,
        )
        profiles = baseline_memcore_profiles(cfg)
        self.assertTrue(profiles.character_inherit_work)
        self.assertEqual(profiles.work, profiles.effective_character())
        self.assertEqual(profiles.for_session(is_subagent=True).tool_card_input_token_trigger, 200_000)
        self.assertEqual(profiles.for_session(is_subagent=False).tool_card_input_token_trigger, 200_000)

    def test_baseline_uses_character_env_overrides_when_present(self):
        cfg = SimpleNamespace(
            MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER=200_000,
            MEMCORE_HISTORY_COMPACTION_RATIO=0.9,
            EPISODIC_VISIBLE_MAX=12,
            EPISODIC_COMPACT_TRIGGER_COUNT=12,
            EPISODIC_COMPACT_BATCH_SIZE=6,
            SEMANTIC_VISIBLE_LIMIT=4,
            MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER=80_000,
            MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO=0.85,
            MEMCORE_CHARACTER_EPISODIC_VISIBLE_MAX=6,
            MEMCORE_CHARACTER_EPISODIC_COMPACT_TRIGGER_COUNT=8,
            MEMCORE_CHARACTER_EPISODIC_COMPACT_BATCH_SIZE=4,
            MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT=2,
        )
        profiles = baseline_memcore_profiles(cfg)
        self.assertFalse(profiles.character_inherit_work)
        self.assertEqual(profiles.work.tool_card_input_token_trigger, 200_000)
        self.assertEqual(profiles.effective_character().tool_card_input_token_trigger, 80_000)
        self.assertEqual(profiles.effective_character().history_compaction_token_trigger, 68_000)
        self.assertEqual(profiles.effective_character().episodic_visible_max, 6)
        self.assertEqual(profiles.effective_character().semantic_visible_limit, 2)

    def test_store_atomic_save_validation_corrupt_recovery_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory_profiles.json"
            store = MemcoreProfilesStore(path)
            cfg = SimpleNamespace(
                MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER=200_000,
                MEMCORE_HISTORY_COMPACTION_RATIO=0.9,
                EPISODIC_VISIBLE_MAX=10,
                EPISODIC_COMPACT_TRIGGER_COUNT=10,
                EPISODIC_COMPACT_BATCH_SIZE=5,
                SEMANTIC_VISIBLE_LIMIT=3,
            )
            loaded, status = store.load(cfg)
            self.assertEqual(status, "missing")
            self.assertTrue(loaded.character_inherit_work)

            saved = store.save(
                {
                    "work": {"toolCardInputTokenTrigger": 220_000, "historyCompactionRatio": 0.9},
                    "character": {
                        "inheritWork": False,
                        "toolCardInputTokenTrigger": 75_000,
                        "historyCompactionRatio": 0.85,
                        "episodicVisibleMax": 7,
                        "episodicCompactTriggerCount": 8,
                        "episodicCompactBatchSize": 4,
                        "semanticVisibleLimit": 2,
                    },
                },
                config_source=cfg,
            )
            self.assertEqual(saved.work.tool_card_input_token_trigger, 220_000)
            self.assertFalse(saved.character_inherit_work)
            self.assertEqual(saved.effective_character().tool_card_input_token_trigger, 75_000)

            reloaded, status = store.load(cfg)
            self.assertEqual(status, "ok")
            self.assertEqual(reloaded, saved)

            snap = build_context_profiles_snapshot(current=loaded, store=store, config_source=cfg)
            self.assertTrue(snap["pendingRestart"])
            self.assertEqual(snap["current"]["work"]["toolCardInputTokenTrigger"], 200_000)
            self.assertEqual(snap["desired"]["character"]["toolCardInputTokenTrigger"], 75_000)

            # Out-of-range write must raise and leave file untouched.
            with self.assertRaises(MemcoreProfilesError):
                store.save({"character": {"inheritWork": False, "toolCardInputTokenTrigger": 500}}, config_source=cfg)
            still_saved, _ = store.load(cfg)
            self.assertEqual(still_saved.effective_character().tool_card_input_token_trigger, 75_000)

            # Corrupt file safely falls back to baseline with invalid_config status.
            path.write_text("{corrupt", encoding="utf-8")
            fallback, bad_status = store.load(cfg)
            self.assertEqual(bad_status, "invalid_config")
            self.assertEqual(fallback.work.tool_card_input_token_trigger, 200_000)

            reset_profiles = store.reset(config_source=cfg)
            self.assertFalse(path.exists())
            self.assertTrue(reset_profiles.character_inherit_work)

    def test_settings_empty_string_optional_character_fields_parse_as_none(self):
        settings = config.Settings(
            MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER="",
            MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO="",
            MEMCORE_CHARACTER_EPISODIC_VISIBLE_MAX="",
            MEMCORE_CHARACTER_EPISODIC_COMPACT_TRIGGER_COUNT="",
            MEMCORE_CHARACTER_EPISODIC_COMPACT_BATCH_SIZE="",
            MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT="",
        )
        self.assertIsNone(settings.MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER)
        self.assertIsNone(settings.MEMCORE_CHARACTER_HISTORY_COMPACTION_RATIO)
        self.assertIsNone(settings.MEMCORE_CHARACTER_SEMANTIC_VISIBLE_LIMIT)


class MemcoreManagerProfileRoutingTests(unittest.TestCase):
    def test_character_qq_group_and_subagent_sessions_receive_distinct_memory_configs(self):
        work = MemcoreContextProfile(
            tool_card_input_token_trigger=200_000,
            history_compaction_ratio=0.9,
            episodic_visible_max=12,
            episodic_compact_trigger_count=12,
            episodic_compact_batch_size=6,
            semantic_visible_limit=4,
        )
        character = MemcoreContextProfile(
            tool_card_input_token_trigger=70_000,
            history_compaction_ratio=0.8,
            episodic_visible_max=6,
            episodic_compact_trigger_count=8,
            episodic_compact_batch_size=4,
            semantic_visible_limit=2,
        )
        profiles = MemcoreContextProfiles(work=work, character=character, character_inherit_work=False)

        with tempfile.TemporaryDirectory() as tmp:
            manager = MemcoreManager(
                backend="memcore",
                storage_path=Path(tmp) / "memcore.db",
                visible_scope="user",
                enable_flavor=True,
                shadow_compare=False,
                llm=SimpleNamespace(),
                embedding_provider=None,
                retrieval_mode="navigation",
                context_profiles=profiles,
            )
            try:
                self.assertTrue(manager.available)

                char_system = manager._get_system(
                    profile_user_id="master",
                    session_id="master",
                    character_pack_id="cecilia",
                )
                qq_group_system = manager._get_system(
                    profile_user_id="qq_group_shared_900010001",
                    session_id="qq_group_shared_900010001",
                    character_pack_id="cecilia",
                )
                work_system = manager._get_system(
                    profile_user_id="subagent_worker_001",
                    session_id="subagent_worker_001",
                    character_pack_id="cecilia",
                )

                # Character private/desktop session uses character profile.
                self.assertEqual(char_system.config.tool_card_input_token_trigger, 70_000)
                self.assertAlmostEqual(char_system.config.history_compaction_ratio, 0.8)
                self.assertEqual(char_system.config.episodic_visible_max, 6)
                self.assertEqual(char_system.config.episodic_compact_trigger_count, 8)
                self.assertEqual(char_system.config.episodic_compact_batch_size, 4)
                self.assertEqual(char_system.config.semantic_visible_limit, 2)

                # QQ group session follows character profile.
                self.assertEqual(qq_group_system.config.tool_card_input_token_trigger, 70_000)
                self.assertAlmostEqual(qq_group_system.config.history_compaction_ratio, 0.8)
                self.assertEqual(qq_group_system.config.episodic_visible_max, 6)
                self.assertEqual(qq_group_system.config.semantic_visible_limit, 2)

                # Work session (subagent_*) uses work profile + conversation scope.
                self.assertEqual(work_system.config.tool_card_input_token_trigger, 200_000)
                self.assertAlmostEqual(work_system.config.history_compaction_ratio, 0.9)
                self.assertEqual(work_system.config.episodic_visible_max, 12)
                self.assertEqual(work_system.config.episodic_compact_trigger_count, 12)
                self.assertEqual(work_system.config.episodic_compact_batch_size, 6)
                self.assertEqual(work_system.config.semantic_visible_limit, 4)
                self.assertEqual(work_system.config.visible_memory_scope, "conversation")
            finally:
                manager.close()

    def test_manager_without_explicit_profiles_respects_config_character_override(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(config, "MEMCORE_TOOL_CARD_INPUT_TOKEN_TRIGGER", 180_000),
            patch.object(config, "MEMCORE_CHARACTER_TOOL_CARD_INPUT_TOKEN_TRIGGER", 65_000),
        ):
            manager = MemcoreManager(
                backend="memcore",
                storage_path=Path(tmp) / "memcore.db",
                visible_scope="user",
                enable_flavor=True,
                shadow_compare=False,
                llm=SimpleNamespace(),
                embedding_provider=None,
                retrieval_mode="navigation",
            )
            try:
                self.assertTrue(manager.available)
                char_sys = manager._get_system(
                    profile_user_id="master", session_id="master", character_pack_id="cecilia"
                )
                work_sys = manager._get_system(
                    profile_user_id="subagent_abc", session_id="subagent_abc", character_pack_id="cecilia"
                )
                self.assertEqual(char_sys.config.tool_card_input_token_trigger, 65_000)
                self.assertEqual(work_sys.config.tool_card_input_token_trigger, 180_000)
            finally:
                manager.close()


if __name__ == "__main__":
    unittest.main()
