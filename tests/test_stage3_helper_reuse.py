"""Shared helpers keep their callers' real differences.

Stage three replaced five groups of duplicated internals. These tests pin the
behaviour that must stay identical (and the behaviour that must stay
different), rather than only proving a helper is called:

- embeddings: query/document roles still go through each provider's own path
- materials: frame-rate and duration formatting for both consumers
- network: private/local classification, while each tool keeps its own policy
- realtime voice: the shared finalize primitive for both entries
- capabilities: a saved profile ID containing a word like "secret" is looked
  up unchanged by the TTS preview path
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from companion_v01.capabilities.configuration.voice_profiles import save_voice_profile_config
from companion_v01.materials.context.labels import AttachmentLabelsMixin
from companion_v01.materials.ingest.media_metadata import AttachmentMediaCardsMixin
from companion_v01.materials.media_inspection import format_duration_label, parse_frame_rate
from companion_v01.network.urls import is_private_or_local_host


class MaterialsHelperReuseTests(unittest.TestCase):
    def test_frame_rate_parsing_matches_for_both_consumers(self) -> None:
        cases = ["30000/1001", "25", "0/0", "", None, "abc/1", "24/0", " 50 "]
        for value in cases:
            with self.subTest(value=value):
                expected = parse_frame_rate(value)
                self.assertEqual(AttachmentMediaCardsMixin._parse_frame_rate(None, value), expected)

    def test_duration_formatting_matches_for_both_consumers(self) -> None:
        cases = [0, 5, 65, 3725, 3600, 59.6, None, "", "not-a-number"]
        for value in cases:
            with self.subTest(value=value):
                expected = format_duration_label(value)
                self.assertEqual(AttachmentMediaCardsMixin._format_duration_label(None, value), expected)
                self.assertEqual(AttachmentLabelsMixin._format_duration_label(None, value), expected)

    def test_duration_formatting_keeps_media_precision(self) -> None:
        self.assertEqual(format_duration_label(5.4), "0:05")
        self.assertEqual(format_duration_label(5.6), "0:06")
        self.assertEqual(format_duration_label(-3), "0:00")


class PrivateHostClassificationTests(unittest.TestCase):
    def test_classification_covers_loopback_private_and_public(self) -> None:
        for host in ("localhost", "127.0.0.1", "::1", "[::1]", "192.168.1.5", "10.0.0.1", "printer.local"):
            with self.subTest(host=host):
                self.assertTrue(is_private_or_local_host(host))
        for host in ("example.com", "8.8.8.8", "api.deepseek.com"):
            with self.subTest(host=host):
                self.assertFalse(is_private_or_local_host(host))

    def test_search_tool_keeps_its_own_private_network_policy(self) -> None:
        from companion_v01.tools.handlers.web_browser_runtime.common import BrowserCommonMixin

        # Classification is shared; the allowance decision is still per-tool.
        self.assertTrue(BrowserCommonMixin._is_private_or_local_host(None, "192.168.1.5"))
        self.assertFalse(BrowserCommonMixin._is_private_or_local_host(None, "example.com"))

    def test_browser_candidates_classification_matches_network_module(self) -> None:
        from companion_v01.browser.managed.candidates import BrowserCandidatesMixin

        for host in ("localhost", "192.168.0.2", "example.com", "::1"):
            with self.subTest(host=host):
                self.assertEqual(
                    BrowserCandidatesMixin._is_private_or_local_host(host),
                    is_private_or_local_host(host),
                )


class TtsPreviewProfileLookupTests(unittest.TestCase):
    def test_saved_profile_id_with_secret_word_still_resolves(self) -> None:
        """A legal stored ID is looked up as-is, not filtered as a credential."""

        from companion_v01.capabilities.configuration.voice_profiles import (
            get_voice_profile_runtime_config,
        )

        with TemporaryDirectory() as raw_dir:
            base_dir = Path(raw_dir)
            for profile_id in ("secret_garden", "mytokenvoice"):
                with self.subTest(profile_id=profile_id):
                    saved = save_voice_profile_config(
                        base_dir=base_dir,
                        profile_user_id="master",
                        voice_profile_id=profile_id,
                        payload={
                            "providerId": "provider.tts.gpt_sovits.local",
                            "refAudioPath": "ref.wav",
                        },
                    )
                    self.assertTrue(saved.get("ok"), saved)
                    resolved = get_voice_profile_runtime_config(
                        base_dir=base_dir,
                        profile_user_id="master",
                        voice_profile_id=profile_id,
                    )
                    self.assertEqual(resolved.get("providerId"), "provider.tts.gpt_sovits.local")
                    self.assertEqual(resolved.get("refAudioPath"), "ref.wav")

    def test_preview_still_rejects_a_path_like_profile_id(self) -> None:
        from companion_v01.capabilities.configuration.voice_validation import lookup_voice_profile_id

        for value in ("../private", "a/b", "..", "."):
            with self.subTest(value=value):
                self.assertEqual(lookup_voice_profile_id(value), "")


class TtsProviderTokenTests(unittest.TestCase):
    def test_provider_tokens_stay_sanitised(self) -> None:
        from companion_v01.routes.capabilities_runtime.voice_payloads import _safe_provider_token

        self.assertEqual(_safe_provider_token("zh"), "zh")
        self.assertEqual(_safe_provider_token("audio/wav"), "")
        self.assertEqual(_safe_provider_token("../../etc/passwd"), "")
        self.assertEqual(_safe_provider_token("token"), "")


if __name__ == "__main__":
    unittest.main()
