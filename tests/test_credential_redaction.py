from __future__ import annotations

import unittest

from companion_v01.credential_redaction import redact_credentials
from companion_v01.configuration.models.views import redact_provider_error
from companion_v01.model_runtime.redaction import sanitize_error_text


class CredentialRedactionTests(unittest.TestCase):
    def test_known_keys_cover_short_overlapping_and_repeated_literals(self):
        self.assertEqual(
            redact_credentials("echo abcd, cde and abcde; aba and ababa", known_secrets=["abcd", "cde", "aba"]),
            "echo [redacted], [redacted] and [redacted]; [redacted] and [redacted]",
        )
        self.assertEqual(redact_credentials("echo xy xy", known_secrets="xy"), "echo [redacted] [redacted]")

    def test_empty_duplicate_and_non_string_known_values_do_not_mask_diagnostics(self):
        self.assertEqual(
            redact_credentials("echo opaque / status=503", known_secrets=iter(["", None, 17, "opaque", "opaque"])),
            "echo [redacted] / status=503",
        )

    def test_short_key_cannot_corrupt_new_markers_or_other_credential_rules(self):
        self.assertEqual(
            redact_credentials("echo red; api_key=other-value", known_secrets=["red", "key"]),
            "echo [redacted]; api_[redacted]=[redacted]",
        )

    def test_generic_credentials_mask_unrelated_keys_without_known_values(self):
        cases = (
            ("Bearer xy", "Bearer [redacted]"),
            ("Authorization: Bearer short", "Authorization: Bearer [redacted]"),
            ("authorization=Basic dXNlcjpwYXNz", "authorization=Basic [redacted]"),
            ("x-api-key: z", "x-api-key: [redacted]"),
            ("api_key=opaque-token; status=401", "api_key=[redacted]; status=401"),
            ("echo sk-fixture-12345678", "echo [redacted]"),
            ('{"apiKey": "two words", "status": 401}', '{"apiKey": [redacted], "status": 401}'),
            ("{'Authorization': 'Bearer tiny'}", "{'Authorization': [redacted]}"),
        )
        for original, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(redact_credentials(original), expected)

    def test_ordinary_diagnostics_and_empty_text_are_unchanged_and_not_truncated(self):
        text = "provider timeout status=503; api key missing; /models unavailable. " * 100
        self.assertEqual(redact_credentials(text), text)
        self.assertEqual(redact_credentials(""), "")

    def test_configuration_wrapper_keeps_fallback_marker_and_600_character_cap(self):
        self.assertEqual(redact_provider_error(RuntimeError("  ")), "RuntimeError")
        self.assertEqual(redact_provider_error(RuntimeError("  echo tiny  "), api_key="tiny"), "echo <redacted>")
        message = "Bearer xy; " + "diagnostic " * 200
        self.assertEqual(redact_provider_error(RuntimeError(message)), redact_credentials(message, replacement="<redacted>")[:600])
        self.assertEqual(len(redact_provider_error(RuntimeError(message))), 600)

    def test_runtime_wrapper_keeps_1000_character_ellipsis_policy(self):
        message = "Bearer xy; " + "diagnostic " * 200
        redacted = redact_credentials(message)
        self.assertEqual(sanitize_error_text(message), redacted[:997].rstrip() + "...")
        self.assertLessEqual(len(sanitize_error_text(message)), 1000)
        self.assertEqual(sanitize_error_text(message, max_chars=0), redacted)
        self.assertEqual(sanitize_error_text(""), "")


if __name__ == "__main__":
    unittest.main()
