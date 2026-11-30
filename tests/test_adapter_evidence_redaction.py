from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import config
from capcore import CapabilityResult

from companion_v01.credential_redaction import redact_evidence_credentials
from companion_v01.engine_services.tool_trace import ToolTraceMixin
from tests.test_capability_adapter_python_orchestration import build_python_handler, execution_context


class AdapterEvidenceRedactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = build_python_handler("python.akane.normalize_text")

    def invoke(self, content, *, is_error=False, reason=""):
        result = CapabilityResult(is_error=is_error, content=content, status="error" if is_error else "ok", reason=reason)
        with patch.object(self.handler, "_invoke_adapter", return_value=result):
            return self.handler._invoke(normalized_args={}, context=execution_context())

    def test_fixture_and_source_evidence_survive_model_receipt_and_trace_readback(self) -> None:
        source = "\n".join([
            "Token = LexToken", "password = fixture_password", "api_key=fake-example",
            "secret=fixture-secret; token=sample-token; cookie=sample-cookie",
            "bearer = ParserNode", "values = {'token': token, 'authorization': 'example'}",
            "中文证据" * 5000,
        ])
        for content in (source, {"content": [{"type": "text", "text": source}]}, {"source": source}):
            with self.subTest(shape=type(content).__name__):
                result = self.invoke(content)
                body = result.followup_context
                expected = json.dumps(content, ensure_ascii=False) if isinstance(content, dict) and "source" in content else source
                self.assertIn(expected, body)
                self.assertEqual(result.followup_envelope.content, body)
                self.assertEqual(ToolTraceMixin._sanitize_tool_trace_text(body), body)
                # The structured payload remains available to program consumers.
                self.assertEqual(result.capability_result.content, content)
                self.assertEqual(result.stream_events[0]["status"], "ok")

    def test_live_config_credentials_and_authorization_headers_are_masked_everywhere(self) -> None:
        secret = "deployment-credential-123456"
        source = f"token=fixture-token\nraw {secret}\nAuthorization: Bearer header-only-credential"
        with patch.object(config, "CHAT_API_KEY", secret):
            result = self.invoke(source, is_error=True, reason=f"failed {secret}")
            self.assertNotIn(secret, result.followup_context)
            self.assertNotIn("header-only-credential", result.followup_context)
            self.assertIn("token=fixture-token", result.followup_context)
            self.assertGreaterEqual(result.followup_context.count("[redacted]"), 2)
            self.assertEqual(result.followup_envelope.content, result.followup_context)
            self.assertEqual(ToolTraceMixin._sanitize_tool_trace_text(result.followup_context), result.followup_context)
            self.assertNotIn(secret, json.dumps(result.stream_events))
            self.assertNotIn(secret, json.dumps(result.state_updates))
            self.assertEqual(self.handler._safe_public_text(f"token=fixture {secret}", limit=200), "token=fixture [redacted]")

    def test_shared_policy_retains_trace_config_filters_and_longest_value_first(self) -> None:
        values = {
            "CHAT_API_KEY": "long-secret", "OTHER_ACCESS_TOKEN": "long-secret-suffix",
            "IGNORED_MODEL_NAME": "model-name", "INVALID_PASSWORD": 12,
            "SHORT_PASSWORD": "short", "PLACEHOLDER_API_KEY": "configured",
        }
        source = "long-secret-suffix long-secret model-name short configured password=fixture"
        self.assertEqual(
            redact_evidence_credentials(source, configured_values=values),
            "[redacted] [redacted] model-name short configured password=fixture",
        )

    def test_public_text_still_normalizes_and_limits_after_masking(self) -> None:
        self.assertEqual(self.handler._safe_public_text(" token=fixture\r\n password=fake ", limit=100), "token=fixture password=fake")
        self.assertEqual(self.handler._safe_public_text("token=fixture", limit=5), "token")


if __name__ == "__main__":
    unittest.main()
