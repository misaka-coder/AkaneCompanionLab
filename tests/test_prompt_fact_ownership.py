from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import MethodType
from unittest.mock import patch

from charpack_core.character_resources import DesktopPetCharacterResourceService
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.characters.profiles import load_persona_config
from companion_v01.prompts import assembly
from companion_v01.prompts.builder import PromptBuilder
from companion_v01.prompts.context.desktop import build_desktop_care_prompt
from companion_v01.prompts.context.persona import PersonaContextMixin
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.prompts.profiles import PromptProfileRegistry
from tests.support.memcore import _PromptContextEngine, _PromptContextMemcoreManager


class PromptFactOwnershipTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for pack, outfit, emotion in (
            ("alpha", "default", "alpha_smile"),
            ("alpha", "evening", "alpha_sleepy"),
            ("beta", "default", "beta_happy"),
        ):
            asset = self.root / pack / "assets" / "characters" / outfit / f"{emotion}.png"
            asset.parent.mkdir(parents=True, exist_ok=True)
            asset.write_bytes(b"manifest-only fixture")
        self.resources = DesktopPetCharacterResourceService(characters_dir=self.root)
        manager = _PromptContextMemcoreManager({})
        manager.enabled = manager.available = False
        self.engine = _PromptContextEngine(memcore_manager=manager)
        self.engine.prompt_builder = PromptBuilder(load_persona_config())
        self.engine._get_prompt_profile_registry = PromptProfileRegistry
        self.engine._build_current_visual_context = lambda **_kwargs: ""
        self.engine.desktop_pet_character_resources = self.resources
        self.engine._build_desktop_pet_character_pack_prompt_context = MethodType(
            PersonaContextMixin._build_desktop_pet_character_pack_prompt_context, self.engine,
        )
        self.engine._merge_prompt_persona_contexts = PersonaContextMixin._merge_prompt_persona_contexts
        self.addCleanup(patch.stopall)
        patch("config.MEMORY_BACKEND", "legacy").start()
        patch("config.LLM_AUTO_COMPACT_TOKEN_LIMIT", 0).start()

    def render(self, *, pack="alpha", outfit="default", mode=ClientMode.DESKTOP_PET, care=None):
        client = ClientProtocolContext(effective_mode=mode, capabilities=())
        manifest = self.resources.get_manifest(pack)
        self.engine.resource_manifest = manifest
        self.engine._resolve_current_visual_payload = lambda **_kwargs: {"character": {"outfit": outfit}}
        result = assembly.prepare_context(self.engine, request=ContextRequest(
            session_id="master", profile_user_id="owner", character_pack_id=pack,
            user_message="你好", recent_raw=[], confirmed_snippets=[], now_ts=1790966030,
            allow_tool_call=False, client_context=client, resource_manifest=manifest,
            extra_user_context=build_desktop_care_prompt(care, client),
        ))
        turns = [*result["history_turns"], *result["ephemeral_turns"], *result["post_user_turns"]]
        return "\n".join([
            result["system_prompt"], *result["system_extra_blocks"],
            *(str(turn["content"]) for turn in turns), result["user_prompt"],
        ])

    def test_character_catalog_has_one_owner_across_pack_outfit_and_channel_changes(self):
        for mode, pack, outfit, emotion in (
            (ClientMode.DESKTOP_PET, "alpha", "default", "alpha_smile"),
            (ClientMode.DESKTOP_PET, "alpha", "evening", "alpha_sleepy"),
            (ClientMode.DESKTOP_PET, "beta", "default", "beta_happy"),
            (ClientMode.QQ_TEXT, "beta", "default", "beta_happy"),
            (ClientMode.DESKTOP_PET, "alpha", "default", "alpha_smile"),
        ):
            with self.subTest(mode=mode, pack=pack, outfit=outfit):
                expected = self.resources.build_persona_prompt_context(
                    pack, client_mode=mode.value, preferred_outfit=outfit,
                    resource_manifest=self.resources.get_manifest(pack),
                )["resource_context"]
                rendered = self.render(pack=pack, outfit=outfit, mode=mode)
                self.assertTrue(expected)
                self.assertIn(emotion, expected)
                self.assertEqual(rendered.count(expected), 1)
                self.assertNotIn("可用服装与表情：", rendered)
                self.assertNotIn("beta_happy" if pack == "alpha" else "alpha_smile", rendered)

    def test_missing_role_catalog_keeps_manifest_fallback(self):
        original = self.engine._build_desktop_pet_character_pack_prompt_context
        self.engine._build_desktop_pet_character_pack_prompt_context = lambda **kwargs: {
            **original(**kwargs), "resource_context": "",
        }
        rendered = self.render()
        catalog = self.resources.get_manifest("alpha").build_character_catalog_prompt_context()
        self.assertEqual(rendered.count(catalog), 1)
        self.assertIn("alpha_smile", rendered)

    def test_missing_pack_does_not_retain_previous_catalog(self):
        self.render()
        rendered = self.render(pack="missing")
        self.assertNotIn("alpha_smile", rendered)
        self.assertNotIn("beta_happy", rendered)

    def test_acquaintance_fact_comes_only_from_memory_and_care_keeps_its_own_facts(self):
        memory_note = "你们是从 2026-09-07 开始认识的，今天是认识第 27 天。"
        self.engine._build_memory_relationship_context = lambda **_kwargs: memory_note
        care = {"hunger": 70, "energy": 80, "affection": 45, "now": 1790966030,
                "anchors": {"first_seen_ms": 1790966030000, "total_turns": 3432,
                            "first_fed": {"name": "温热玄米茶"}, "late_night_turns": 1306}}
        original = deepcopy(care)
        for mode in (ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT):
            with self.subTest(mode=mode):
                rendered = self.render(mode=mode, care=care)
                self.assertEqual(rendered.count(memory_note), 1)
                self.assertNotIn("今天刚认识", rendered)
                self.assertNotIn("认识已经", rendered)
                self.assertIn("聊过 3432 轮", rendered)
                self.assertIn("温热玄米茶", rendered)
                self.assertIn("深夜聊天 1306 轮", rendered)
        self.assertEqual(care, original)
        self.engine._build_memory_relationship_context = lambda **_kwargs: ""
        rendered = self.render(care=care)
        self.assertNotIn(memory_note, rendered)
        self.assertNotIn("认识已经", rendered)


if __name__ == "__main__":
    unittest.main()
