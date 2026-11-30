import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from capcore import validate_tool_spec_args

from companion_v01.browser.personal.backend import PersonalBrowserBackend
from companion_v01.browser.personal.contracts import PERSONAL_BROWSER_SPEC, normalize_personal_call
from companion_v01.execution.desktop.context import dispatch_control, dispatch_scope, scope_key
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler
from companion_v01.tools.definitions.browser import BROWSER_PAGE_TOOL_SPEC
from companion_v01.tools.definitions.desktop import DESKTOP_SATELLITE_TOOL_SPECS, desktop_satellite_spec
from tests.test_computer_use import ComputerUseTests


class PersonalBrowserTests(unittest.TestCase):
    def context(self, **kwargs):
        return ToolExecutionContext(profile_user_id="owner",session_id="s",now_ts=1,visual_payload={},invocation_id="real-call",**kwargs)

    def test_private_transport_and_rust_contract_match(self):
        self.assertNotIn(PERSONAL_BROWSER_SPEC, DESKTOP_SATELLITE_TOOL_SPECS)
        self.assertIs(desktop_satellite_spec("browser_page_personal"), PERSONAL_BROWSER_SPEC)
        source=(Path(__file__).parents[1]/"desktop_pet_next/src-tauri/src/personal_browser/mod.rs").read_text(encoding="utf-8")
        self.assertIn(PERSONAL_BROWSER_SPEC.schema_hash,source)

    def test_facade_keeps_managed_default_and_rejects_cross_backend_targets(self):
        handler=BrowserPageToolHandler(browser_runner=SimpleNamespace())
        self.assertEqual(handler.normalize_call({"type":"browser_page","action":"current"})["action"],"current")
        self.assertEqual(handler.normalize_call({"type":"browser_page","session_source":"personal_chrome","action":"connect"})["session_source"],"personal_chrome")
        self.assertIsNone(handler.normalize_call({"type":"browser_page","session_source":"personal_chrome","action":"click","selector":"#send"}))
        base={"type":"browser_page","session_source":"personal_chrome","action":"fill","browser_session_id":"b","device_epoch":"e","observation_id":"o","ref":"1_1","text":"draft"}
        self.assertIsNotNone(normalize_personal_call(base))
        for field in ({"approved":True},{"text":"draft\n"},{"coordinate":[1,2]},{"_control_scope":"forged"}):
            self.assertIsNone(normalize_personal_call({**base,**field}))

    def test_owner_check_precedes_device_reads(self):
        backend=PersonalBrowserBackend(offer_source=SimpleNamespace(resolve_receipt=lambda _:self.fail("must not read device")))
        with patch("config.MASTER_QQ","12345"):
            result=backend.execute(call={"type":"browser_page","session_source":"personal_chrome","action":"connect"},
                context=self.context(request_context={"qq_delivery_context":{"user_id":"67890","is_group":True}}))
        self.assertIn("device_action_requires_owner",json.dumps(result.state_updates))

    def test_cursor_validation_and_public_facade_keep_personal_session(self):
        from companion_v01.browser.personal.contracts import ACTIONS
        handler = BrowserPageToolHandler(browser_runner=SimpleNamespace())
        base = {"type": "browser_page", "session_source": "personal_chrome",
                "browser_session_id": "session", "device_epoch": "epoch"}
        for action in ("snapshot", "elements", "read_text"):
            call = {**base, "action": action, "cursor": "页" * 160}
            self.assertEqual(handler.normalize_call(call), call)
            for cursor in ("", "x" * 161, None, False, 1, []):
                with self.subTest(action=action, cursor=cursor):
                    self.assertIsNone(handler.normalize_call({**call, "cursor": cursor}))
            for missing in ("action", "browser_session_id", "device_epoch"):
                with self.subTest(action=action, missing=missing):
                    self.assertIsNone(handler.normalize_call({k: v for k, v in call.items() if k != missing}))
        for action in set(ACTIONS) - {"snapshot", "elements", "read_text"}:
            call = {**base, "action": action, "cursor": "cursor", "observation_id": "obs",
                    "url": "https://example.com/", "ref": "1_1", "text": "draft", "key": "Enter", "tab_id": "tab"}
            if action == "new_tab":
                call["request_key"] = "tab-test-0001"
            with self.subTest(action=action):
                self.assertIsNone(handler.normalize_call(call))

    def test_personal_continuation_executes_device_not_managed_cursor_store(self):
        calls = []
        def execute(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(status="succeeded", reason="", data={"ok": True, "view": "snapshot", "elements": [{"ref": "later"}], "complete": False, "next_cursor": "next"})
        source = SimpleNamespace(resolve_receipt=lambda _: SimpleNamespace(as_dict=lambda: {"instance_id": "device", "lease_epoch": "epoch"}))
        handler = BrowserPageToolHandler(browser_runner=SimpleNamespace(),
            personal_offer_source=source, executor_broker=SimpleNamespace(execute=execute))
        call = {"type": "browser_page", "session_source": "personal_chrome", "action": "snapshot",
                "browser_session_id": "session", "device_epoch": "epoch", "cursor": "cursor"}
        result = handler.execute(call=handler.normalize_call(call), context=self.context())
        self.assertEqual(calls[0]["arguments"], {k: v for k, v in call.items() if k not in {"type", "session_source"}})
        self.assertEqual(calls[0]["timeout_seconds"], 30.0)
        self.assertEqual(json.loads(result.followup_context)["next_cursor"], "next")
        self.assertFalse(result.followup_envelope.complete)
        continuation = {**call, "cursor": "next"}
        self.assertEqual(result.followup_envelope.continuation, continuation)
        self.assertEqual(json.loads(result.followup_context)["continuation"], continuation)
        schema = validate_tool_spec_args(BROWSER_PAGE_TOOL_SPEC,
            {key: value for key, value in continuation.items() if key != "type"})
        self.assertTrue(schema.ok, schema.errors)
        self.assertEqual(handler.normalize_call(continuation), continuation)

    def test_effect_continuation_is_a_read_and_keeps_device_identity(self):
        call = {"action": "click", "browser_session_id": "session", "device_epoch": "epoch", "ref": "button"}
        result = PersonalBrowserBackend._result({"ok": True, "action_state": "executed",
            "observation_state": "partial", "view": "elements", "elements": [{"ref": "button"}],
            "total": 200, "complete": False, "next_cursor": "page-2"}, call=call)
        continuation = result.followup_envelope.continuation
        self.assertEqual(continuation, {"type": "browser_page", "session_source": "personal_chrome",
            "action": "elements", "browser_session_id": "session", "device_epoch": "epoch", "cursor": "page-2"})
        self.assertIsNotNone(normalize_personal_call(continuation))
        schema = validate_tool_spec_args(BROWSER_PAGE_TOOL_SPEC,
            {key: value for key, value in continuation.items() if key != "type"})
        self.assertTrue(schema.ok, schema.errors)
        self.assertNotIn("ref", continuation)
        self.assertFalse(result.followup_envelope.complete)
        self.assertEqual(result.followup_envelope.diagnostics["view"], "elements")

    def test_navigate_without_observation_remains_two_phase_effect_with_timeout(self):
        handler = BrowserPageToolHandler(browser_runner=SimpleNamespace())
        call = {"type": "browser_page", "session_source": "personal_chrome", "action": "navigate",
                "browser_session_id": "session", "device_epoch": "epoch", "url": "https://example.com/"}
        self.assertEqual(handler.normalize_call(call), call)
        for missing in ("browser_session_id", "device_epoch", "url"):
            self.assertIsNone(handler.normalize_call({k: v for k, v in call.items() if k != missing}))
        for action in ("scroll", "click", "fill", "press"):
            args = {**call, "action": action, "ref": "1_1", "text": "draft", "key": "Enter"}
            self.assertIsNone(handler.normalize_call(args))
        calls = []
        def execute(**kwargs):
            calls.append((dict(dispatch_control.get()), kwargs))
            return SimpleNamespace(status="succeeded", reason="", data={"ok": True,
                "authorization": {"required": False, "binding": "a" * 64}, "action_state": "executed"})
        source = SimpleNamespace(resolve_receipt=lambda _: SimpleNamespace(as_dict=lambda: {"instance_id": "device", "lease_epoch": "epoch"}))
        backend = PersonalBrowserBackend(offer_source=source, broker=SimpleNamespace(execute=execute))
        result = backend.execute(call=call, context=self.context())
        self.assertEqual([phase["phase"] for phase, _ in calls], ["prepare", "execute"])
        self.assertTrue(all(kwargs["timeout_seconds"] == 30.0 for _, kwargs in calls))
        self.assertTrue(all("observation_id" not in kwargs["arguments"] for _, kwargs in calls))
        self.assertEqual(json.loads(result.followup_context)["action_state"], "executed")

    def test_native_dispatch_scope_and_ephemeral_media(self):
        seen=[]
        def execute(**kwargs):
            seen.append((kwargs,dispatch_scope.get(),dispatch_control.get()))
            return SimpleNamespace(status="succeeded",reason="",data=ComputerUseTests.image_data())
        source=SimpleNamespace(resolve_receipt=lambda _:SimpleNamespace(as_dict=lambda:{"instance_id":"device","lease_epoch":"epoch"}))
        backend=PersonalBrowserBackend(offer_source=source,broker=SimpleNamespace(execute=execute))
        result=backend.execute(call={"type":"browser_page","session_source":"personal_chrome","action":"connect"},context=self.context())
        self.assertEqual(seen[0][0]["spec"],PERSONAL_BROWSER_SPEC)
        self.assertEqual(seen[0][0]["timeout_seconds"],30.0)
        self.assertEqual(seen[0][1],scope_key("owner","s"))
        self.assertEqual(dispatch_scope.get(),"")
        self.assertEqual(len(result.model_image_inputs),1)
        self.assertNotIn("imageBase64",result.followup_context)
        self.assertNotIn("data:image",result.followup_context)

    def test_effect_preflight_and_one_dispatch_keep_executed_on_observation_failure(self):
        phases=[]
        def execute(**kwargs):
            phase=dispatch_control.get();phases.append(phase)
            data={"authorization":{"required":False,"binding":"a"*64}} if phase["phase"]=="prepare" else {"ok":False,"action_state":"executed","observation_state":"failed","reason":"capture_failed"}
            return SimpleNamespace(status="succeeded" if phase["phase"]=="prepare" else "failed",reason="",data=data)
        source=SimpleNamespace(resolve_receipt=lambda _:SimpleNamespace(as_dict=lambda:{"instance_id":"device","lease_epoch":"epoch"}))
        backend=PersonalBrowserBackend(offer_source=source,broker=SimpleNamespace(execute=execute))
        result=backend.execute(call={"type":"browser_page","session_source":"personal_chrome","action":"fill","browser_session_id":"b","device_epoch":"e","observation_id":"o","ref":"1_1","text":"draft"},context=self.context())
        self.assertEqual([p["phase"] for p in phases],["prepare","execute"])
        self.assertEqual(json.loads(result.followup_context)["action_state"],"executed")
        self.assertIsNone(dispatch_control.get())

    def test_full_access_reaches_personal_browser_as_host_metadata(self):
        from companion_v01.capabilities.configuration.approval import save_capability_approval_mode
        phases=[]
        def execute(**kwargs):
            self.assertNotIn("permission_mode",kwargs["arguments"])
            phases.append(dict(dispatch_control.get()))
            return SimpleNamespace(status="succeeded",reason="",data={"ok":True,
                "authorization":{"required":False,"binding":"b"*64},"action_state":"executed"})
        source=SimpleNamespace(resolve_receipt=lambda _:SimpleNamespace(as_dict=lambda:{"instance_id":"device","lease_epoch":"epoch"}))
        with tempfile.TemporaryDirectory() as root:
            self.assertTrue(save_capability_approval_mode(base_dir=Path(root),profile_user_id="owner",capability_id="browser_page",mode="trusted_auto_allow")["ok"])
            backend=PersonalBrowserBackend(offer_source=source,broker=SimpleNamespace(execute=execute),config_base_dir=Path(root))
            result=backend.execute(call={"type":"browser_page","session_source":"personal_chrome","action":"click","browser_session_id":"b","device_epoch":"e","observation_id":"o","ref":"1_1"},context=self.context())
        self.assertEqual([p["permission_mode"] for p in phases],["trusted_auto_allow"]*2)
        self.assertEqual(json.loads(result.followup_context)["action_state"],"executed")

if __name__=="__main__":unittest.main()
