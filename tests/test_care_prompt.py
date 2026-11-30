"""Care declares its blocks; only legacy free-text settings use compatibility matching."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.care.prompt import CARE_SYSTEM_BLOCKS, CARE_SYSTEM_BLOCK_IDS, strip_care_prompt_contract
from companion_v01.characters.profiles import load_persona_config
from companion_v01.channels.protocol import ClientMode
from companion_v01.prompts.blocks import PromptBlockRegistry
from companion_v01.prompts.context import materials
from companion_v01.prompts.profiles import PromptProfileRegistry


def _materials(profile, *, enabled=False, debug=False, persona=None):
    environment = SimpleNamespace(
        prompt_profile=profile, care_enabled=enabled, debug_enabled=debug,
        prompt_builder=SimpleNamespace(persona=persona or load_persona_config()),
    )
    request = SimpleNamespace(confirmed_snippets=[])
    visual = SimpleNamespace(persona_context={})
    with (
        patch.object(materials, "_prepare_visual_inputs", return_value=visual),
        patch.object(materials, "_prepare_extra_context", return_value=None),
        patch.object(materials, "_prepare_visual_resources", return_value=("", "", {})),
    ):
        return materials.prepare_materials(None, request, environment, None)


class CarePromptTests(unittest.TestCase):
    def test_care_owns_exact_registered_blocks(self):
        registry = PromptBlockRegistry()
        self.assertEqual(CARE_SYSTEM_BLOCK_IDS, {"state_request", "care_runtime"})
        for block in CARE_SYSTEM_BLOCKS:
            self.assertEqual(registry.compose(block.id), block.text)

    def test_default_profiles_select_blocks_without_compatibility_matcher(self):
        # If default declarations regress to keyword cleanup, this fails even
        # when today's words happen to survive the legacy regular expressions.
        with patch.object(materials, "strip_care_prompt_contract", side_effect=AssertionError("legacy matcher")):
            registry = PromptProfileRegistry()
            for mode in ClientMode:
                for enabled in (False, True):
                    profile = registry.get(mode, care_enabled=enabled)
                    self.assertEqual(len(profile.system_block_ids), len(set(profile.system_block_ids)))
                    if not enabled:
                        self.assertTrue(CARE_SYSTEM_BLOCK_IDS.isdisjoint(profile.system_block_ids))
                        self.assertNotIn("care.state", profile.system_prompt_override)
                        self.assertNotIn("state_request", profile.system_prompt_override)
                    for debug in (False, True):
                        # Scene profiles intentionally use the historical persona
                        # mode setting; test its compatibility separately below.
                        if profile.mode_prompt_override(debug_enabled=debug):
                            view = _materials(profile, enabled=enabled, debug=debug)
                            self.assertEqual(view.system_prompt_override, profile.system_prompt_override)
                            self.assertEqual(view.mode_prompt_override, profile.mode_prompt_override(debug_enabled=debug))

    def test_legacy_persona_mode_is_the_only_matching_boundary(self):
        profile = PromptProfileRegistry().get(ClientMode.SCENE_STATIC, care_enabled=False)
        legacy = '字段固定为 emotion, speech, state_request，禁止输出 scene。\n{"speech":"hi","state_request":null}\nstate_request 用于修改养成状态。'
        persona = replace(load_persona_config(), final_fast_mode_prompt=legacy, final_debug_mode_prompt=legacy)
        for debug in (False, True):
            with patch.object(materials, "strip_care_prompt_contract", wraps=strip_care_prompt_contract) as matcher:
                view = _materials(profile, debug=debug, persona=persona)
                matcher.assert_called_once_with(legacy)
                self.assertEqual(view.mode_prompt_override, '字段固定为 emotion, speech，禁止输出 scene。\n{"speech":"hi"}')
        with patch.object(materials, "strip_care_prompt_contract", side_effect=AssertionError("enabled legacy altered")):
            self.assertEqual(_materials(profile, enabled=True, persona=persona).mode_prompt_override, "")

    def test_declared_and_worker_free_text_is_not_keyword_sanitized(self):
        # This is opaque Agent guidance, not a legacy character output setting.
        # Mentioning a token in quoted instructions must not delete that line.
        profile = replace(
            PromptProfileRegistry().get(ClientMode.QQ_TEXT, care_enabled=False),
            system_block_ids=(),
            system_prompt_override="Explain care.state and pending_tier_event as source text.\nKeep this rule.",
            fast_mode_prompt="Return a short explanation of care.state, not a state mutation.",
            debug_mode_prompt="Return a short explanation of care.state, not a state mutation.",
        )
        with patch.object(materials, "strip_care_prompt_contract", side_effect=AssertionError("opaque prompt altered")):
            for debug in (False, True):
                view = _materials(profile, debug=debug)
                self.assertEqual(view.system_prompt_override, profile.system_prompt_override)
                self.assertEqual(view.mode_prompt_override, profile.mode_prompt_override(debug_enabled=debug))

    def test_disabled_keeps_line_markup_and_active_profile_is_unchanged(self):
        registry = PromptProfileRegistry()
        for mode in ClientMode:
            active = registry.get(mode)
            disabled = registry.get(mode, care_enabled=False)
            self.assertEqual(disabled.fast_mode_prompt, active.fast_mode_prompt)
            self.assertEqual(disabled.debug_mode_prompt, active.debug_mode_prompt)
            self.assertEqual(disabled.system_block_ids, tuple(key for key in active.system_block_ids if key not in CARE_SYSTEM_BLOCK_IDS))
            self.assertEqual(registry.get(mode), active)
            self.assertIn("memory_metadata", disabled.system_prompt_override)
            self.assertIn('<line emotion="emotion_id">display text</line>', disabled.system_prompt_override)
            self.assertIn("<meta>...</meta>", disabled.system_prompt_override)


class CareReplyFieldTests(unittest.TestCase):
    def test_state_request_only_normalizes_original_affinity_and_bounds(self):
        from companion_v01.care.prompt import normalize_state_request
        samples = ((None, None), ([], None), ({}, None), ({"hunger": 50}, None),
                   ({"affinity": None}, None), ({"affinity": "bad"}, None),
                   ({"affinity": "3", "energy": 50}, {"affinity": 3}),
                   ({"affinity": 100}, {"affinity": 5}), ({"affinity": -100}, {"affinity": -5}),
                   ({"affinity": 0}, {"affinity": 0}), ({"affinity": True}, {"affinity": 1}))
        for value, expected in samples:
            with self.subTest(value=value):
                self.assertEqual(normalize_state_request(value), expected)


if __name__ == "__main__":
    unittest.main()
