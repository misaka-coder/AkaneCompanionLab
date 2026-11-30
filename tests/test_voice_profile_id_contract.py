"""Voice profile ID contract: entry normalisation vs. stored-ID lookup.

The two rules have different jobs and used to disagree: saving sanitised a
value into a storable ID while runtime selection dropped the whole value when it
contained a word such as ``secret`` or ``token``. These tests pin both halves
and the round trip between them.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from companion_v01.capabilities.configuration.voice_profiles import (
    get_voice_profile_runtime_config,
    list_voice_profile_configs,
    save_voice_profile_config,
)
from companion_v01.capabilities.configuration.voice_validation import (
    PROFILE_ID_SAFE_CHARS,
    lookup_voice_profile_id,
    normalize_voice_profile_id,
)
from companion_v01.voice.tts.selection import select_tts_provider

LEGAL_NAMES = (
    "akane",
    "secret_garden",
    "mytokenvoice",
    "password_vault",
    "api_key_preset",
    "voice-01",
    "voice.01",
)


class VoiceProfileIdNormalizationTests(unittest.TestCase):
    def test_ordinary_ids_pass_through_both_boundaries_unchanged(self) -> None:
        for name in LEGAL_NAMES:
            with self.subTest(name=name):
                self.assertEqual(normalize_voice_profile_id(name), name)
                self.assertEqual(lookup_voice_profile_id(name), name)

    def test_names_containing_credential_words_are_not_rejected(self) -> None:
        """A substring is not a credential; the ID itself is a plain name."""

        for name in ("secret_garden", "mytokenvoice", "password_vault", "api_key_preset"):
            with self.subTest(name=name):
                self.assertEqual(lookup_voice_profile_id(name), name)
                selection = select_tts_provider(
                    {"provider": "gpt_sovits", "profileId": name}
                )
                self.assertEqual(selection.voice_profile_id, name)
                self.assertEqual(selection.reason, "")

    def test_entry_normalisation_replaces_unsafe_characters(self) -> None:
        self.assertEqual(normalize_voice_profile_id("my token!"), "my_token")
        self.assertEqual(normalize_voice_profile_id(""), "")
        self.assertEqual(normalize_voice_profile_id("..."), "")
        # A value whose every character is outside the safe set has no storable
        # form at all; saving must fail rather than invent a name.
        self.assertEqual(normalize_voice_profile_id("飘"), "")
        self.assertEqual(len(normalize_voice_profile_id("a" * 200)), 120)

    def test_lookup_rejects_values_that_could_never_be_stored(self) -> None:
        for value in ("", "  ", "../private", "a/b", "a\\b", "voice name", "x" * 121, ".hidden", "trailing."):
            with self.subTest(value=value):
                self.assertEqual(lookup_voice_profile_id(value), "")
                selection = select_tts_provider(
                    {"provider": "gpt_sovits", "profileId": value}
                )
                self.assertEqual(selection.voice_profile_id, "")
                self.assertEqual(selection.reason, "requested_voice_profile_missing")

    def test_every_normalised_id_is_also_accepted_by_lookup(self) -> None:
        """An ID that can be saved must be usable afterwards."""

        for raw in ("secret_garden", "my token!", "voice 01", "a.b.c", "Voice-01"):
            with self.subTest(raw=raw):
                stored = normalize_voice_profile_id(raw)
                if not stored:
                    continue
                self.assertTrue(set(stored) <= PROFILE_ID_SAFE_CHARS)
                self.assertEqual(lookup_voice_profile_id(stored), stored)

    def test_truncation_keeps_the_id_stable_and_usable_for_lookup(self) -> None:
        for ending in (".", "_", "-", "..", "_-."):
            with self.subTest(ending=ending):
                raw = "a" * (120 - len(ending)) + ending + "suffix"
                stored = normalize_voice_profile_id(raw)
                self.assertEqual(stored, "a" * (120 - len(ending)))
                self.assertEqual(normalize_voice_profile_id(stored), stored)
                self.assertEqual(lookup_voice_profile_id(stored), stored)


class VoiceProfileRoundTripTests(unittest.TestCase):
    def test_truncated_id_is_the_same_in_save_list_selection_and_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            raw = "a" * 119 + ".suffix"
            stored = normalize_voice_profile_id(raw)
            saved = save_voice_profile_config(
                base_dir=directory, profile_user_id="master", voice_profile_id=raw,
                payload={"enabled": True, "refAudioPath": r"C:\voices\base.wav"},
            )
            self.assertTrue(saved["ok"], saved)
            self.assertEqual(saved["voiceProfile"]["voiceProfileId"], stored)
            listed = list_voice_profile_configs(base_dir=directory, profile_user_id="master")
            self.assertEqual([item["voiceProfileId"] for item in listed["voiceProfiles"]], [stored])
            self.assertEqual(
                select_tts_provider({"provider": "gpt_sovits", "profileId": stored}).voice_profile_id,
                stored,
            )
            self.assertTrue(get_voice_profile_runtime_config(
                base_dir=directory, profile_user_id="master", voice_profile_id=stored,
            ))

    def test_saved_id_is_listed_and_selected_after_reload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for name in ("secret_garden", "mytokenvoice"):
                with self.subTest(name=name):
                    saved = save_voice_profile_config(
                        base_dir=directory,
                        profile_user_id="master",
                        voice_profile_id=name,
                        payload={"enabled": True, "refAudioPath": r"C:\voices\base.wav"},
                    )
                    self.assertTrue(saved["ok"], saved)
                    self.assertEqual(saved["voiceProfile"]["voiceProfileId"], name)

                    listed = list_voice_profile_configs(
                        base_dir=directory, profile_user_id="master"
                    )
                    listed_ids = [
                        item["voiceProfileId"]
                        for item in listed["voiceProfiles"]
                    ]
                    self.assertIn(name, listed_ids)

                    runtime = get_voice_profile_runtime_config(
                        base_dir=directory,
                        profile_user_id="master",
                        voice_profile_id=name,
                    )
                    self.assertTrue(runtime, f"{name} must resolve after saving")

                    selection = select_tts_provider(
                        {"provider": "gpt_sovits", "profileId": name}
                    )
                    self.assertEqual(selection.voice_profile_id, name)
                    self.assertEqual(selection.reason, "")

    def test_missing_profile_is_reported_as_missing_not_as_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            save_voice_profile_config(
                base_dir=directory,
                profile_user_id="master",
                voice_profile_id="akane",
                payload={"enabled": True},
            )
            self.assertEqual(
                get_voice_profile_runtime_config(
                    base_dir=directory,
                    profile_user_id="master",
                    voice_profile_id="secret_garden",
                ),
                {},
            )
            unresolved = select_tts_provider(
                {"provider": "gpt_sovits", "profileId": "secret_garden"}
            )
            self.assertEqual(unresolved.voice_profile_id, "secret_garden")
            self.assertEqual(unresolved.reason, "")

    def test_legacy_config_key_keeps_working_after_reload(self) -> None:
        """A stored key with characters outside the safe set still reads back."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / "master" / "capabilities"
            config_dir.mkdir(parents=True)
            (config_dir / "capabilities.yaml").write_text(
                "voiceProfiles:\n"
                "  legacy voice:\n"
                "    enabled: true\n"
                "  secret_garden:\n"
                "    enabled: true\n",
                encoding="utf-8",
            )

            listed = list_voice_profile_configs(
                base_dir=directory, profile_user_id="master"
            )
            listed_ids = [item["voiceProfileId"] for item in listed["voiceProfiles"]]
            self.assertIn("legacy_voice", listed_ids)
            for profile_id in listed_ids:
                self.assertEqual(lookup_voice_profile_id(profile_id), profile_id)

            resolved = get_voice_profile_runtime_config(
                base_dir=directory,
                profile_user_id="master",
                voice_profile_id="legacy_voice",
            )
            self.assertTrue(resolved)


if __name__ == "__main__":
    unittest.main()
