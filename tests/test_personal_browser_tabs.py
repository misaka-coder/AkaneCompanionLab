"""Public admission/dispatch for personal Chrome task tabs (no real browser)."""
import json
import re
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.browser.personal.backend import PersonalBrowserBackend
from companion_v01.browser.personal.contracts import EFFECT_ACTIONS, PERSONAL_BROWSER_SPEC, normalize_personal_call
from companion_v01.execution.desktop.context import dispatch_control
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.browser import BROWSER_PAGE_TOOL_SPEC
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler


class PersonalBrowserTabTests(unittest.TestCase):
    def setUp(self):
        self.handler = BrowserPageToolHandler(browser_runner=SimpleNamespace(), allow_private_network_urls=False)
        self.base = {"type": "browser_page", "session_source": "personal_chrome",
                     "browser_session_id": "session", "device_epoch": "epoch"}
        self.new = {**self.base, "action": "new_tab", "url": "https://example.com/", "request_key": "tab-test-0001"}
        self.context = ToolExecutionContext(profile_user_id="owner", session_id="s", now_ts=1,
                                            visual_payload={}, invocation_id="call-1")

    def test_new_tab_requires_no_unrelated_observation(self):
        self.assertEqual(self.handler.normalize_call(self.new), self.new)
        self.assertIn("new_tab", EFFECT_ACTIONS)
        self.assertIn("close_tab", EFFECT_ACTIONS)

    def test_new_tab_requires_explicit_session_url_and_stable_key(self):
        for missing in ("browser_session_id", "device_epoch", "url", "request_key"):
            with self.subTest(missing=missing):
                self.assertIsNone(normalize_personal_call({k: v for k, v in self.new.items() if k != missing}))
        for key in ("short", "x" * 65, "bad key 123", "标签12345678", "abcdefgh\n", False):
            with self.subTest(key=key):
                self.assertIsNone(normalize_personal_call({**self.new, "request_key": key}))
        self.assertIsNone(normalize_personal_call({**self.new, "url": " "}))

    def test_public_url_policy_applies_before_dispatch(self):
        for url in ("http://127.0.0.1/", "http://192.168.1.1/", "file:///C:/Windows/", "javascript:alert(1)",
                    "https://user:password@example.com/", "https://example.com/?api_key=private"):
            with self.subTest(url=url):
                self.assertIsNone(self.handler.normalize_call({**self.new, "url": url}))

    def test_close_tab_needs_explicit_reference_not_observation(self):
        call = {**self.base, "action": "close_tab", "tab_id": "task-tab"}
        self.assertEqual(normalize_personal_call(call), call)
        self.assertIsNone(normalize_personal_call({**self.base, "action": "close_tab"}))

    def test_status_can_query_create_receipt_without_input(self):
        call = {**self.base, "action": "status", "request_key": self.new["request_key"]}
        self.assertEqual(normalize_personal_call(call), call)
        for action in ("list_tabs", "close_tab", "select_tab", "connect"):
            self.assertIsNone(normalize_personal_call({**self.base, "action": action, "request_key": "tab-test-0001", "tab_id": "task-tab"}))

    def test_managed_backend_does_not_accept_personal_tab_options(self):
        for call in ({"type": "browser_page", "action": "new_tab", "url": "https://example.com/"},
                     {"type": "browser_page", "action": "close_tab", "tab_id": "task-tab"},
                     {"type": "browser_page", "action": "current", "request_key": "tab-test-0001"}):
            self.assertIsNone(self.handler.normalize_call(call))

    def test_model_cannot_supply_ownership_or_approval_metadata(self):
        for extras in ({"owned": True}, {"_phase": "execute"}, {"_approval_binding": "a" * 64}, {"_control_scope": "a" * 64}):
            self.assertIsNone(normalize_personal_call({**self.new, **extras}))

    def test_new_and_close_use_existing_two_phase_dispatch(self):
        for call in (self.new, {**self.base, "action": "close_tab", "tab_id": "task-tab"}):
            seen = []
            def execute(**kwargs):
                phase = dict(dispatch_control.get())
                seen.append((phase, kwargs["arguments"]))
                data = ({"authorization": {"required": False, "binding": "a" * 64}}
                        if phase["phase"] == "prepare" else {"ok": True, "action_state": "executed", "tab_id": "task-tab"})
                return SimpleNamespace(status="succeeded", reason="", data=data)
            backend = PersonalBrowserBackend(offer_source=self.source(), broker=SimpleNamespace(execute=execute))
            data = json.loads(backend.execute(call=call, context=self.context).followup_context)
            self.assertEqual([p[0]["phase"] for p in seen], ["prepare", "execute"])
            self.assertEqual(seen[1][0]["approval_binding"], "a" * 64)
            self.assertEqual(data["action_state"], "executed")
            self.assertIsNone(dispatch_control.get())

    def test_created_tab_survives_failed_observation_and_discovery_is_not_ownership(self):
        native = {"ok": False, "reason": "capture_failed", "action_state": "executed", "owned": True,
                  "tab_id": "task-tab", "observation_state": "failed",
                  "discovered_tabs": [{"tab_id": "user-tab", "owned": False}]}
        result = PersonalBrowserBackend._result(native)
        self.assertEqual(json.loads(result.followup_context)["owned"], True)
        self.assertEqual(json.loads(result.followup_context)["tab_id"], "task-tab")
        self.assertFalse(json.loads(result.followup_context)["discovered_tabs"][0]["owned"])

    def test_unknown_status_and_receipt_are_forwarded_without_replay(self):
        calls = []
        def execute(**kwargs):
            calls.append(kwargs)
            self.assertIsNone(dispatch_control.get())
            return SimpleNamespace(status="succeeded", reason="", data={"ok": True, "action_state": "unknown", "next_action": "observe_do_not_replay"})
        backend = PersonalBrowserBackend(offer_source=self.source(), broker=SimpleNamespace(execute=execute))
        call = {**self.base, "action": "status", "request_key": self.new["request_key"]}
        data = json.loads(backend.execute(call=call, context=self.context).followup_context)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["arguments"]["action"], "status")
        self.assertEqual(data["action_state"], "unknown")

    def test_owner_gate_blocks_new_tab_before_any_device_reads(self):
        backend = PersonalBrowserBackend(offer_source=SimpleNamespace(resolve_receipt=lambda _: self.fail("device must not be read")))
        context = ToolExecutionContext(profile_user_id="other", session_id="s", now_ts=1, visual_payload={},
            request_context={"qq_delivery_context": {"user_id": "67890", "is_group": True}})
        with patch("config.MASTER_QQ", "12345"):
            result = backend.execute(call=self.new, context=context)
        self.assertIn("device_action_requires_owner", json.dumps(result.state_updates))

    def test_tab_receipts_cross_real_satellite_websocket_and_broker(self):
        from fastapi.testclient import TestClient
        from companion_v01.channels.desktop.satellite.service import DesktopSatelliteService
        from companion_v01.execution.broker.service import ExecutorBroker
        from tests import test_desktop_satellite_local_capabilities as fixture
        service = DesktopSatelliteService(instance_id="device", token="fixture")
        backend = PersonalBrowserBackend(offer_source=service, broker=ExecutorBroker(service))
        with TestClient(fixture.DesktopSatelliteLocalCapabilitiesTests._app(service)) as client:
            with client.websocket_connect("/capabilities/satellite/ws", headers={"Authorization": "Bearer fixture"}) as ws:
                ws.receive_json()
                registration = fixture._registration("device")
                spec = PERSONAL_BROWSER_SPEC
                registration["offers"].append({"tool_id": spec.capability_id, "spec_version": spec.spec_version,
                    "schema_version": spec.schema_version, "schema_hash": spec.schema_hash})
                ws.send_json(registration)
                registered = ws.receive_json()
                receipts = (
                    ({**self.new}, {"ok": False, "owned": True, "tab_id": "task-tab", "action_state": "executed",
                        "observation_state": "failed", "request_key": "tab-test-0001", "reason": "capture_failed"}),
                    ({**self.base, "action": "status", "request_key": "tab-test-0001"},
                        {"ok": True, "receipt_only": True, "original_operation_id": "call-1", "request_key": "tab-test-0001",
                         "owned": True, "tab_id": "task-tab", "action_state": "executed"}),
                    ({**self.base, "action": "close_tab", "tab_id": "task-tab"},
                        {"ok": True, "closed_tab_id": "task-tab", "action_state": "executed"}),
                    ({**self.base, "action": "click", "observation_id": "obs", "ref": "1_1"},
                        {"ok": True, "discovered_tabs": [{"tab_id": "user-tab", "owned": False, "source": "unconfirmed"}],
                         "discovered_tabs_state": "complete", "discovered_tabs_reason": "", "action_state": "executed"}),
                    ({**self.base, "action": "navigate", "url": "https://example.com/"},
                        {"ok": True, "action_state": "executed", "input_ready": True}),
                    ({**self.base, "action": "snapshot"},
                        {"ok": True, "view": "read_text", "text": "page one", "complete": False, "next_cursor": "native-page-2", "input_ready": True}),
                    ({**self.base, "action": "snapshot", "cursor": "native-page-2"},
                        {"ok": True, "text": "page two", "complete": True, "input_ready": True}),
                    ({**self.base, "action": "current"},
                        {"ok": False, "reason": "connection_closed", "input_ready": False,
                         "connection_recovery": {"state": "reconnect_required", "next_action": "connect"}}),
                )
                for index, (call, receipt) in enumerate(receipts):
                    call["device_epoch"] = registered["lease_epoch"]
                    context = ToolExecutionContext(profile_user_id="owner", session_id="s", now_ts=1,
                        visual_payload={}, invocation_id=f"tab-wire-{index}")
                    results = {}
                    def run():
                        try:
                            results["value"] = backend.execute(call=call, context=context)
                        except BaseException as exc:
                            results["error"] = exc
                    worker = threading.Thread(target=run, daemon=True)
                    worker.start()
                    frame = ws.receive_json()
                    expected_arguments = {k: v for k, v in call.items() if k not in {"type", "session_source"}}
                    self.assertEqual(frame["arguments"], expected_arguments)
                    if call["action"] in EFFECT_ACTIONS:
                        self.assertEqual(frame["control_dispatch"]["phase"], "prepare")
                        ws.send_json(fixture._execution_message("result", registered, frame["invocation_id"], spec.capability_id,
                            status="succeeded", data={"ok": True, "authorization": {"required": False, "binding": "a" * 64}}))
                        frame = ws.receive_json()
                        self.assertEqual(frame["arguments"], expected_arguments)
                        self.assertEqual(frame["control_dispatch"]["phase"], "execute")
                    else:
                        self.assertNotIn("phase", frame.get("control_dispatch", {}))
                    ws.send_json(fixture._execution_message("result", registered, frame["invocation_id"], spec.capability_id,
                        status="succeeded" if receipt["ok"] else "failed", data={**receipt, "unrecognized_field": "must_drop"}))
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
                    self.assertNotIn("error", results)
                    data = json.loads(results["value"].followup_context)
                    for key, value in receipt.items():
                        self.assertEqual(data[key], value, key)
                    self.assertNotIn("unrecognized_field", data)
                    if receipt.get("next_cursor"):
                        continuation = results["value"].followup_envelope.continuation
                        self.assertEqual(continuation["action"], "read_text")
                        self.assertEqual(continuation["device_epoch"], registered["lease_epoch"])
                        self.assertIsNotNone(normalize_personal_call(continuation))

    def test_new_receipt_fields_keep_shared_bounded_redaction(self):
        from companion_v01.execution.desktop.media import sanitize_device_result
        native = {"discovered_tabs": [{"tab_id": "t", "title": "x" * 9000, "cookie": "private", "secret": "private"}] * 150,
                  "request_key": "tab-test-0001", "unknown_top_level": "private", "next_cursor": "cursor",
                  "input_ready": False, "connection_recovery": {"reason": "x" * 9000, "token": "private"}}
        cleaned = sanitize_device_result(native)
        self.assertEqual(len(cleaned["discovered_tabs"]), 128)
        self.assertEqual(len(cleaned["discovered_tabs"][0]["title"]), 8000)
        self.assertNotIn("cookie", cleaned["discovered_tabs"][0])
        self.assertNotIn("secret", cleaned["discovered_tabs"][0])
        self.assertNotIn("unknown_top_level", cleaned)
        self.assertEqual(cleaned["next_cursor"], "cursor")
        self.assertFalse(cleaned["input_ready"])
        self.assertEqual(len(cleaned["connection_recovery"]["reason"]), 8000)
        self.assertNotIn("token", cleaned["connection_recovery"])

    def test_old_device_offers_cannot_advertise_cursor_contract(self):
        from fastapi.testclient import TestClient
        from companion_v01.channels.desktop.satellite.service import DesktopSatelliteService
        from tests import test_desktop_satellite_local_capabilities as fixture
        for version, schema, digest in (
            ("1.0.0", 1, "sha256:cee066db252ae095cf766dc26624e680085820b079a3b5cce4bfc35ff5dd1363"),
            ("1.1.0", 2, "sha256:da7f05b4af394d6dc763e443e6127a49b4912d3486f5964645fff33787dd3113"),
            ("1.2.0", 3, PERSONAL_BROWSER_SPEC.schema_hash),
        ):
            with self.subTest(version=version):
                service = DesktopSatelliteService(instance_id="device", token="fixture")
                with TestClient(fixture.DesktopSatelliteLocalCapabilitiesTests._app(service)) as client:
                    with client.websocket_connect("/capabilities/satellite/ws", headers={"Authorization": "Bearer fixture"}) as ws:
                        ws.receive_json()
                        registration = fixture._registration("device")
                        registration["offers"].append({"tool_id": "browser_page_personal", "spec_version": version,
                            "schema_version": schema, "schema_hash": digest})
                        ws.send_json(registration)
                        ws.receive_json()
                        self.assertIsNone(service.resolve_receipt(PERSONAL_BROWSER_SPEC))

    def test_capabilities_and_transport_version_hash_match_native(self):
        facts = json.loads(self.handler.execute(call={"action": "capabilities", "session_source": "personal_chrome"}, context=self.context).followup_context)
        self.assertIn("new_tab", facts["actions"])
        self.assertIn("close_tab", facts["actions"])
        self.assertIn("not owned", facts["discovered_tabs"])
        self.assertIn("request_key", BROWSER_PAGE_TOOL_SPEC.input_schema["properties"])
        source = (Path(__file__).parents[1] / "desktop_pet_next/src-tauri/src/personal_browser/mod.rs").read_text(encoding="utf-8")
        self.assertIn(PERSONAL_BROWSER_SPEC.schema_hash, source)
        self.assertEqual(PERSONAL_BROWSER_SPEC.spec_version, "1.3.0")
        self.assertEqual(PERSONAL_BROWSER_SPEC.schema_version, 3)
        self.assertEqual(PERSONAL_BROWSER_SPEC.input_schema["properties"]["cursor"],
                         {"type": "string", "minLength": 1, "maxLength": 160})
        self.assertEqual(re.search(r'SPEC_VERSION: &str = "([^"]+)"', source)[1], PERSONAL_BROWSER_SPEC.spec_version)
        self.assertEqual(int(re.search(r'SCHEMA_VERSION: u64 = (\d+)', source)[1]), PERSONAL_BROWSER_SPEC.schema_version)

    @staticmethod
    def source():
        return SimpleNamespace(resolve_receipt=lambda _: SimpleNamespace(as_dict=lambda: {"instance_id": "device", "lease_epoch": "epoch"}))


if __name__ == "__main__":
    unittest.main()
