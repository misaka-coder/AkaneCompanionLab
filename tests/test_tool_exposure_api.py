from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from companion_v01.tools.exposure.service import read_exposure_state
from companion_v01.routes.capabilities import build_capabilities_router
from tests import test_tool_exposure_wire as wire


class ToolExposureApiTests(unittest.TestCase):
    # Reuse fixture methods without inheriting and repeating all wire cases.
    setUp = wire.ToolExposureWireTests.setUp
    provider = wire.ToolExposureWireTests.provider
    begin = wire.ToolExposureWireTests.begin
    request = wire.ToolExposureWireTests.request

    def test_session_http_save_revision_and_reset_do_not_modify_siblings(self):
        from companion_v01.tools.exposure.session_preferences import update_session_preferences, read_session_preferences
        app=FastAPI();app.include_router(build_capabilities_router(engine=self.engine,config_module=config,capability_config_base_dir=self.root))
        args={"base_dir":self.root,"profile_user_id":self.scope["profile_user_id"],"memory_coordinates":{**self.scope,"session_id":"sibling"}}
        update_session_preferences(**args,action="set",capability_ids=["demo.alpha"],mode="catalog_only")
        with TestClient(app) as client:
            url="/capabilities/tool-exposure?user_id=wire-session&real_user_id=wire-user&character_pack_id=wire-character"
            initial=client.get(url).json();self.assertTrue(initial["ok"],initial)
            self.assertEqual(initial["status"],"awaiting_baseline")
            self.provider("openai");self.begin(1);self.request()
            payload={"revision":initial["preferences"]["revision"],"action":"set","capability_ids":["demo.alpha"],"mode":"resident"}
            saved=client.post(url,json=payload).json();self.assertTrue(saved["ok"],saved)
            row=next(t for t in saved["state"]["tools"] if t["id"]=="demo.alpha")
            self.assertEqual((row["targetMode"],row["currentMode"],row["pendingReason"]),("resident","on_demand","next_rebuild"))
            self.request()
            self.assertEqual(client.get(url).json()["tools"][0]["currentMode"],"on_demand")
            self.assertEqual(client.post(url,json=payload).json()["reason"],"tool_exposure_revision_conflict")
            reset=client.post(url,json={"revision":saved["state"]["preferences"]["revision"],"action":"reset"}).json()
            self.assertTrue(reset["ok"],reset)
            self.assertEqual(read_session_preferences(**args),{"demo.alpha":"catalog_only"})
            other=client.get(url.replace("wire-session","new-session")).json()
            self.assertEqual(other["tools"][0]["targetMode"],"on_demand")
            rejected=client.post(url,json={"defaultMode":"resident","revision":reset["state"]["preferences"]["revision"]}).json()
            self.assertEqual(rejected["reason"],"tool_exposure_profile_retired")
            self.assertEqual(client.get("/capabilities/tool-exposure?real_user_id=wire-user").json()["reason"],"tool_exposure_scope_required")

    def test_unsupported_modes_and_projection_failure_are_explicit(self):
        for backend in ("legacy", "dual"):
            state = read_exposure_state(self.engine, base_dir=self.root, **self.scope,
                config_module=SimpleNamespace(MEMORY_BACKEND=backend))
            self.assertTrue(state["ok"])
            self.assertFalse(state["boundarySupported"])
            self.assertEqual(state["status"], "immediate")
        with patch.object(self.manager, "build_context_projection", return_value={"ok": False}):
            state = read_exposure_state(self.engine, base_dir=self.root, **self.scope)
        self.assertFalse(state["boundarySupported"])
        self.assertEqual(state["reason"], "memcore_projection_unavailable")

    def test_http_client_mode_reaches_selection_and_invalid_mode_does_not_fallback(self):
        app = FastAPI()
        app.include_router(build_capabilities_router(engine=self.engine, config_module=config, capability_config_base_dir=self.root))
        url = "/capabilities/tool-exposure?user_id=wire-session&real_user_id=wire-user&character_pack_id=wire-character"
        with TestClient(app) as client, patch.object(self.engine, "_resolve_client_protocol_context",
                wraps=self.engine._resolve_client_protocol_context) as resolve:
            result = client.get(url + "&client_mode=qq_text").json()
            self.assertTrue(result["ok"], result)
            self.assertEqual(resolve.call_args.args[0], {"client_mode": "qq_text"})
            resolve.reset_mock()
            rejected = client.get(url + "&client_mode=unknown").json()
            self.assertEqual(rejected["reason"], "tool_exposure_client_mode_invalid")
            resolve.assert_not_called()

    def test_plugin_group_uses_host_owner_when_worker_binding_has_no_provider_id(self):
        handler = self.engine.tool_handlers["demo.alpha"]
        handler.plugin_id = "demo.plugin"
        handler.adapter = SimpleNamespace()
        state = read_exposure_state(self.engine, base_dir=self.root, **self.scope)
        row = next(tool for tool in state["tools"] if tool["id"] == "demo.alpha")
        self.assertEqual(row["source"], "插件 · demo.plugin")
        handler.adapter = SimpleNamespace(server_id="demo-mcp", provider_id="irrelevant")
        state = read_exposure_state(self.engine, base_dir=self.root, **self.scope)
        self.assertEqual(next(tool for tool in state["tools"] if tool["id"] == "demo.alpha")["source"], "MCP · demo-mcp")

    def test_semantic_upgrade_reports_inventory_pending_without_global_preferences(self):
        self.provider("openai"); self.begin(1); self.request()
        self.engine.tool_handlers["demo.alpha"].contract_revision="2"
        state=read_exposure_state(self.engine,base_dir=self.root,**self.scope,config_module=config)
        self.assertTrue(state["inventoryPending"])
        self.request()
        state=read_exposure_state(self.engine,base_dir=self.root,**self.scope,config_module=config)
        self.assertFalse(state["inventoryPending"])
        other=read_exposure_state(self.engine,base_dir=self.root,**{**self.scope,"profile_user_id":"other"},config_module=config)
        self.assertEqual(other["preferences"]["toolModes"],{})
        self.assertEqual(other["status"],"awaiting_baseline")
