"""Voice switches leave the character prefix stable without legacy tail reminders."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from charpack_core.character_resources import DesktopPetCharacterResourceService
from companion_v01.prompts import assembly as response_builder
from companion_v01.characters.profiles import load_persona_config
from companion_v01.prompts.builder import PromptBuilder
from companion_v01.prompts.context.output_protocol import resolve_output_protocol
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.prompts.profiles import PromptProfileRegistry
from companion_v01.replies.streaming.markup import parse_character_markup
from tests.support.memcore import _PromptContextEngine, _PromptContextMemcoreManager


class SpeechFormatTailTests(unittest.TestCase):
    def test_real_context_pipeline_keeps_static_prefix_and_only_the_required_switch(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            character = root / "cecilia" / "character.json"
            character.parent.mkdir()
            character.write_text(json.dumps({"voice": {"provider": "irodori"},
                "speech_output": {"enabled": True, "language": "日语"}}), encoding="utf-8")
            manager = _PromptContextMemcoreManager({})
            manager.enabled = manager.available = False
            engine = _PromptContextEngine(memcore_manager=manager)
            engine.prompt_builder = PromptBuilder(load_persona_config())
            engine._get_prompt_profile_registry = PromptProfileRegistry
            engine._build_current_visual_context = lambda **_kwargs: ""
            engine.desktop_pet_character_resources = DesktopPetCharacterResourceService(characters_dir=root)
            for mode, session in ((ClientMode.DESKTOP_PET, "desktop"), (ClientMode.QQ_TEXT, "master"),
                                  (ClientMode.QQ_TEXT, "qq_group_example")):
                with self.subTest(mode=mode, session=session):
                    baseline = None
                    for voice_output in (False, True):
                        client = ClientProtocolContext(
                            requested_mode=mode, effective_mode=mode, capabilities=("speech_units_v1",),
                            voice_output=voice_output,
                        )
                        with patch("config.MEMORY_BACKEND", "legacy"), patch("config.LLM_AUTO_COMPACT_TOKEN_LIMIT", 0):
                            first, second = (
                                response_builder.prepare_context(engine, request=ContextRequest(
                                    session_id=session, profile_user_id="owner", character_pack_id="cecilia",
                                    user_message="Current question", recent_raw=[], confirmed_snippets=[], now_ts=100,
                                    client_context=client, request_projection_state={},
                                ))
                                for _ in range(2)
                            )
                        for result in (first, second):
                            self.assertFalse(any(section.get("name") in
                                {"user.speech_format_tail", "user.final_reply_format_reminder"}
                                for section in result.get("prompt_audit_sections", [])))
                            tail = "\n".join(turn["content"] for turn in result["ephemeral_turns"])
                            self.assertNotIn("准备最终回复时", tail)
                            self.assertEqual(tail.count("[输出协议切换｜"), int(voice_output))
                            self.assertEqual("</say></line>" in tail, voice_output)
                            self.assertNotIn("[输出协议切换｜语音双文本模式", result["system_prompt"])
                            self.assertIn('<line emotion="emotion_id">display text</line>', result["system_prompt"])
                            if baseline is None:
                                baseline = result["system_prompt"]
                            self.assertEqual(result["system_prompt"], baseline)
                        self.assertEqual(first["ephemeral_turns"], second["ephemeral_turns"])

    def test_voice_switch_snapshots_have_complete_live_examples(self):
        client = ClientProtocolContext(effective_mode=ClientMode.DESKTOP_PET, voice_output=True)
        request = SimpleNamespace(character_pack_id="cecilia")
        environment = SimpleNamespace(client_context=client)
        policies = [{"language": language, "style_mode": "description"}
                    for language in ("日语", "日本語", "ja", "英语")]
        policies.append({"language": "日语", "default_style": "calm",
            "styles": {"calm": {"profile_id": "reference", "description": "平静"}}})
        for policy in policies:
            with self.subTest(policy=policy), patch(
                "companion_v01.prompts.context.output_protocol.character_speech_policy", return_value=policy,
            ):
                spec = resolve_output_protocol(None, request, environment)
                self.assertTrue(spec.expect_voice)
                snapshot = spec.snapshot_text
                examples = "\n".join(line for line in snapshot.splitlines() if line.startswith("<line "))
                parsed = parse_character_markup(examples, expect_voice=True)
                self.assertIsNotNone(parsed)
                self.assertGreaterEqual(len(parsed["utterances"]), 2)
                for unit in parsed["utterances"]:
                    for key in ("text", "say", "style"):
                        self.assertTrue(unit[key].strip(), (key, unit))
                self.assertNotIn("[archived]", snapshot)
                self.assertNotIn("[hidden]", snapshot)
                self.assertIn(f"适合朗读的{policy['language']}台词", snapshot)
                self.assertIn("不可省略", snapshot)


if __name__ == "__main__":
    unittest.main()
