"""Broker business values survive model projection and real capability_exec dispatch."""
from __future__ import annotations

import base64
from copy import deepcopy
import io
import json
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from capcore import validate_tool_spec_result
from PIL import Image

from companion_v01.execution.broker.contracts import BrokerExecutionResult, ExecutionReceipt
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.tools.definitions.browser import OPEN_BROWSER_TOOL_SPEC
from companion_v01.tools.definitions.desktop import DESKTOP_SATELLITE_TOOL_SPECS_BY_ID
from companion_v01.tools.execution.desktop import _execute_open_browser_with_broker, _satellite_result
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.orchestration.host import OrchestrationHostExecutor
from companion_v01.tools.protocol.invocation import ToolInvocation
from companion_v01.tools.results.envelopes import broker_capability_result
from tests.test_orchestration_host import _build_real_engine, _desktop_client, _dispatch_model_call


CONTEXT = {
    "ok": True, "enabled": True, "capturedAt": 123, "platform": "synthetic",
    "foreground": {"processName": "editor", "title": "test window"},
}


class _OfferSource:
    """Implement the real offer port without touching a user's desktop."""
    instance_id = "program-result-test"

    def __init__(self):
        self.calls = []

    def resolve_receipt(self, spec):
        return ExecutionReceipt(
            instance_id=self.instance_id, tool_id=spec.capability_id,
            offer_id="test-offer", lease_epoch="test-epoch", offer_expires_at=time.time() + 300,
            spec_version=spec.spec_version, schema_version=spec.schema_version, schema_hash=spec.schema_hash,
        )

    def validate_receipt(self, spec, receipt):
        return "" if receipt.tool_id == spec.capability_id else "receipt_schema_mismatch"

    def dispatch(self, *, spec, receipt, invocation_id, arguments, timeout_seconds):
        self.calls.append((spec.capability_id, invocation_id))
        if spec.capability_id == "desktop_context_snapshot":
            return BrokerExecutionResult(status="succeeded", data=deepcopy(CONTEXT))
        if spec.capability_id == "system_volume":
            return BrokerExecutionResult(status="execution_unknown", reason="volume_read_failed", data={"ok": False})
        raise AssertionError(f"unexpected desktop action: {spec.capability_id}")


class DesktopProgramResultTests(unittest.TestCase):
    def _project(self, tool_id, data, *, status="succeeded", reason="", engine=None):
        return _satellite_result(
            engine or SimpleNamespace(), spec=DESKTOP_SATELLITE_TOOL_SPECS_BY_ID[tool_id],
            invocation=ToolInvocation(name=tool_id, id="device-result"),
            broker_result=BrokerExecutionResult(status=status, reason=reason, data=data),
            profile_user_id="alice", session_id="program-results",
        )

    def _program_outcome(self, tool_id, result, envelope):
        return OrchestrationHostExecutor._normalize_dispatch_outcome(
            result, envelope, spec=DESKTOP_SATELLITE_TOOL_SPECS_BY_ID[tool_id],
        )

    def test_shared_broker_factory_copies_payload_and_publishes_only_success_value(self):
        data = deepcopy(CONTEXT)
        cap = broker_capability_result(status="succeeded", data=data)
        data["foreground"]["title"] = "mutated model projection"
        self.assertEqual(cap.value, CONTEXT)
        for status in ("failed", "cancelled", "timed_out", "execution_unknown", "unavailable_before_dispatch"):
            with self.subTest(status=status):
                failure = broker_capability_result(status=status, reason="device_reason", data={"ok": False})
                self.assertTrue(failure.is_error)
                self.assertEqual(failure.status, status)
                self.assertFalse(failure.has_value)
                self.assertEqual(failure.content, {"ok": False})

    def test_all_regular_satellite_values_match_the_declared_business_schema(self):
        examples = {
            "desktop_context_snapshot": CONTEXT,
            "system_media_snapshot": {"ok": True, "status": "ready", "title": "Song"},
            "system_media_control": {"ok": True, "status": "confirmed", "action": "pause"},
            "system_process_snapshot": {"ok": True, "status": "ready", "capturedAt": 123,
                                        "platform": "synthetic", "processes": [{"pid": 42, "name": "editor"}]},
            "system_process_terminate": {"ok": True, "status": "terminated", "pid": 42},
            "system_volume": {"ok": True, "status": "ready", "action": "get", "volume": 30},
        }
        for tool_id, data in examples.items():
            with self.subTest(tool_id=tool_id):
                result, envelope = self._project(tool_id, deepcopy(data))
                cap = result.capability_result
                self.assertFalse(cap.is_error)
                self.assertEqual(cap.value, data)
                validation = validate_tool_spec_result(DESKTOP_SATELLITE_TOOL_SPECS_BY_ID[tool_id], cap.value)
                self.assertTrue(validation.ok, validation.errors)
                outcome = self._program_outcome(tool_id, result, envelope)
                self.assertEqual(outcome.status, "succeeded", outcome)
                self.assertEqual(outcome.data, data)

    def test_failed_or_unconfirmed_device_result_never_becomes_text_success(self):
        for status in ("failed", "execution_unknown", "unavailable_before_dispatch"):
            with self.subTest(status=status):
                result, envelope = self._project("system_volume", {"ok": False, "status": status},
                                                  status=status, reason="device_unconfirmed")
                self.assertTrue(result.capability_result.is_error)
                self.assertFalse(result.capability_result.has_value)
                self.assertEqual(envelope.status, "error")
                outcome = self._program_outcome("system_volume", result, envelope)
                self.assertEqual(outcome.status, status)
                self.assertEqual(outcome.error_code, "device_unconfirmed")

    def test_schema_mismatch_remains_a_contract_error(self):
        result, envelope = self._project("desktop_context_snapshot", {"unexpected": "not a context"})
        outcome = self._program_outcome("desktop_context_snapshot", result, envelope)
        self.assertEqual(outcome.error_code, "output_contract_violation")

    def test_screenshot_registration_keeps_raw_program_value_and_public_artifact_separate(self):
        buffer = io.BytesIO()
        Image.new("RGB", (2, 2), "blue").save(buffer, format="PNG")
        data = {"ok": True, "width": 2, "height": 2, "capturedAt": 123,
                "mimeType": "image/png", "imageBase64": base64.b64encode(buffer.getvalue()).decode("ascii")}
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                result, envelope = self._project("desktop_screenshot", deepcopy(data), engine=engine)
                self.assertEqual(envelope.status, "ok", result.followup_context)
                self.assertEqual(result.capability_result.value, data)
                self.assertNotIn("imageBase64", envelope.data["result"])
                self.assertNotIn(data["imageBase64"], result.followup_context)
                self.assertTrue(envelope.data["result"]["generated_handle"].startswith("gen_"))
                outcome = self._program_outcome("desktop_screenshot", result, envelope)
                self.assertEqual(outcome.status, "succeeded", outcome)
                self.assertTrue(outcome.artifacts)
            finally:
                engine.close()

    def test_screenshot_registration_failure_is_not_a_successful_raw_image(self):
        with patch("companion_v01.channels.desktop.inbound.screenshots.register_desktop_screenshot",
                   side_effect=ValueError("invalid synthetic image")):
            result, envelope = self._project("desktop_screenshot", {"imageBase64": "invalid"})
        self.assertEqual(envelope.status, "error")
        self.assertTrue(result.capability_result.is_error)
        self.assertFalse(result.capability_result.has_value)
        self.assertEqual(result.capability_result.reason, "screenshot_registration_failed")

    def test_open_browser_returns_declared_status_value_and_keeps_unknown_an_error(self):
        for status in ("succeeded", "execution_unknown", "failed"):
            with self.subTest(status=status):
                broker = SimpleNamespace(execute=lambda **kwargs: BrokerExecutionResult(
                    status=status, reason="" if status == "succeeded" else "executor_unconfirmed",
                    data={"ok": status == "succeeded"},
                ))
                result, envelope = _execute_open_browser_with_broker(
                    SimpleNamespace(executor_broker=broker), invocation=ToolInvocation(name="open_browser"),
                    profile_user_id="alice", session_id="program-results",
                )
                outcome = OrchestrationHostExecutor._normalize_dispatch_outcome(result, envelope, spec=OPEN_BROWSER_TOOL_SPEC)
                if status == "succeeded":
                    self.assertEqual(outcome.data, {"status": "succeeded"})
                    self.assertEqual(outcome.status, status)
                else:
                    self.assertTrue(result.capability_result.is_error)
                    self.assertFalse(result.capability_result.has_value)
                    self.assertEqual(outcome.status, status)

    def test_real_host_script_mixes_serial_parallel_device_calls_and_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch("config.DATA_DIR", temp_dir):
            engine = _build_real_engine(temp_dir)
            try:
                source = _OfferSource()
                engine.capability_offer_source = source
                engine.capability_registry = CapabilityRegistry(offer_source=source)
                engine.executor_broker = ExecutorBroker(source)
                for tool_id in ("desktop_context_snapshot", "system_volume"):
                    engine.tool_handlers[tool_id]._offer_source = source
                result, envelope = _dispatch_model_call(
                    engine,
                    {"type": "capability_invoke", "capability_id": "capability_exec", "arguments": {"code": """
                        const first = await tools.call('desktop_context_snapshot', {});
                        if (first.kind !== 'ok') return first;
                        const pair = await Promise.all([
                            tools.call('desktop_context_snapshot', {}),
                            tools.call('system_volume', {action: 'get'})
                        ]);
                        return {first: first.data.foreground.processName,
                                parallel: pair[0].data.foreground.title,
                                failureKind: pair[1].kind, failureStatus: pair[1].status,
                                failureReason: pair[1].error.code};
                    """}},
                    profile_user_id="alice", session_id="program-results", now_ts=1712400000,
                    client_context=_desktop_client(),
                )
                self.assertEqual(envelope.status, "ok", result.followup_context)
                body = result.capability_result.value
                self.assertTrue(body["ok"], body)
                self.assertEqual(body["value"], {"first": "editor", "parallel": "test window",
                                 "failureKind": "error", "failureStatus": "execution_unknown",
                                 "failureReason": "volume_read_failed"})
                self.assertIn("system_volume · call · execution_unknown · volume_read_failed", result.followup_context)
                self.assertEqual(len(source.calls), 3)
                self.assertEqual(len({call_id for _, call_id in source.calls}), 3)
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
