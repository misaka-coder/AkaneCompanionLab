"""Routing checks: the spoken contract is chosen by the turn's real voice mode."""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from xml.etree import ElementTree

from companion_v01.channels.modes import ModeProfileRegistry
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.prompts.context.output_protocol import resolve_output_protocol
from companion_v01.prompts.context.speech import configure_speech_prompt
from companion_v01.prompts.profiles import PromptProfileRegistry


class VoiceOutputDeclarationTests(unittest.TestCase):
    def test_capability_never_turns_voice_on(self):
        context = ModeProfileRegistry().resolve_from_payload({
            "client_mode": "desktop_pet",
            "client_capabilities": ["speech_segments", "speech_units_v1"],
        })
        self.assertTrue(context.has_capability("speech_units_v1"))
        self.assertFalse(context.voice_output,
                         "Declaring the utterance capability is not a request to speak")

    def test_explicit_switch_is_read_from_the_payload(self):
        cases = ((True, True), ("voice", True), ("both", True), ("on", True),
                 (False, False), ("text", False), ("", False))
        for raw, expected in cases:
            payload = {"client_mode": "qq_text",
                       "client_capabilities": ["speech_units_v1"],
                       "voice_output_enabled": raw}
            context = ModeProfileRegistry().resolve_from_payload(payload)
            self.assertIs(context.voice_output, expected, raw)
        absent = ModeProfileRegistry().resolve_from_payload(
            {"client_mode": "qq_text", "client_capabilities": ["speech_units_v1"]}
        )
        self.assertFalse(absent.voice_output)

    def test_qq_turn_payload_follows_the_frozen_reply_mode(self):
        cases = (("voice", True), ("both", True), ("text", False), ("", False))
        for reply_mode, expected in cases:
            context = QQMessageContext(
                should_respond=True,
                reason="test",
                session_id="qq-session",
                profile_user_id="profile",
                clean_message="你好",
                reply_mode=reply_mode,
            )
            payload = context.to_turn_payload()
            self.assertEqual(payload.get("voice_output_enabled", False), expected, reply_mode)
            self.assertIs(ModeProfileRegistry().resolve_from_payload(payload).voice_output, expected, reply_mode)


class SpeechContractModeTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / "cecilia").mkdir()
        (root / "cecilia" / "character.json").write_text(json.dumps({"speech_output": {
            "enabled": True, "language": "日语", "default_style": "calm",
            "styles": {"calm": {"profile_id": "cecilia_calm", "description": "平静"}},
        }}), encoding="utf-8")
        self.engine = SimpleNamespace(desktop_pet_character_resources=SimpleNamespace(characters_dir=root))

    def _protocol(self, *, voice_output=False, mode=ClientMode.QQ_TEXT,
                  capabilities=("speech_units_v1",), pack="cecilia"):
        return resolve_output_protocol(
            self.engine,
            SimpleNamespace(character_pack_id=pack),
            SimpleNamespace(client_context=ClientProtocolContext(
                effective_mode=mode, capabilities=capabilities, voice_output=voice_output,
            )),
        )

    @staticmethod
    def _examples(snapshot: str) -> list[ElementTree.Element]:
        return [ElementTree.fromstring(line) for line in snapshot.splitlines() if line.startswith("<line ")]

    def test_display_only_contract_has_no_voice_fields(self):
        spec = self._protocol()
        self.assertEqual(spec.mode, "text")
        self.assertFalse(spec.expect_voice)
        self.assertIn("纯文字模式", spec.snapshot_text)
        self.assertIn("<silent/>", spec.snapshot_text)
        units = self._examples(spec.snapshot_text)
        self.assertGreaterEqual(len(units), 2)
        for unit in units:
            self.assertEqual(set(unit.attrib), {"emotion"})
            self.assertTrue((unit.text or "").strip())
            self.assertEqual(list(unit), [])

    def test_voice_contract_requires_complete_spoken_lines(self):
        spec = self._protocol(voice_output=True)
        self.assertEqual(spec.mode, "speech")
        self.assertTrue(spec.expect_voice)
        self.assertIn("语音双文本模式（日语配音）", spec.snapshot_text)
        self.assertIn("不可省略", spec.snapshot_text)
        self.assertNotIn("纯文字模式", spec.snapshot_text)
        units = self._examples(spec.snapshot_text)
        self.assertGreaterEqual(len(units), 2)
        for unit in units:
            self.assertEqual(set(unit.attrib), {"emotion", "style"})
            self.assertEqual(unit.attrib["style"], "calm")
            self.assertTrue((unit.text or "").strip())
            self.assertRegex(unit.findtext("say", ""), r"[ぁ-んァ-ン]")

    def test_explicit_voice_does_not_depend_on_transport_capability(self):
        text = self._protocol()
        speech = self._protocol(voice_output=True)
        self.assertNotEqual(text.fingerprint, speech.fingerprint)
        self.assertEqual(speech, self._protocol(voice_output=True, capabilities=()))

    def test_explicit_voice_requires_a_character_speech_policy(self):
        self.assertEqual(self._protocol(voice_output=True, pack="missing"), self._protocol())

    def test_scene_presentation_takes_precedence_over_voice(self):
        capabilities = ("scene_presentation_v1", "speech_units_v1")
        spec = self._protocol(mode=ClientMode.DESKTOP_PET, capabilities=capabilities, voice_output=True)
        self.assertEqual(spec, self._protocol(mode=ClientMode.DESKTOP_PET, capabilities=capabilities))
        self.assertEqual(spec.mode, "scene_presentation")
        self.assertFalse(spec.expect_voice)
        self.assertIn('advance="click"', spec.snapshot_text)

    def test_configuring_speech_does_not_change_static_profiles(self):
        for mode in (ClientMode.QQ_TEXT, ClientMode.DESKTOP_PET):
            profile = PromptProfileRegistry().get(mode)
            for voice_output in (False, True):
                with self.subTest(mode=mode, voice_output=voice_output):
                    context = ClientProtocolContext(effective_mode=mode, capabilities=("speech_units_v1",),
                                                    voice_output=voice_output)
                    self.assertEqual(configure_speech_prompt(self.engine, "cecilia", context, profile), profile)


if __name__ == "__main__":
    unittest.main()
