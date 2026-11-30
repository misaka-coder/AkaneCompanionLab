"""MCP load/invoke across actual context, MemCore and provider request boundaries."""
from __future__ import annotations

import json
import sys
import unittest

from companion_v01.capabilities.configuration.approval import save_capability_approval_mode
from companion_v01.mcp.management import McpManagementService
from companion_v01.mcp.runtime import McpHostManager
from companion_v01.tools.exposure.projection import catalog_state
from tests.test_tool_exposure_mcp import SERVER
from tests.test_tool_exposure_provider_wire import ProviderWireFixture
from tests.test_tool_exposure_wire import TOOL_CAPABILITY_SELECTION_FIELD


class McpCatalogRequestBoundaryTests(ProviderWireFixture, unittest.TestCase):
    def test_truncated_whitespace_does_not_append_false_updates_to_provider_history(self):
        self.provider("openai")
        self.engine.tool_handlers = {}
        description = "A" * 239 + " " + "Complete public contract after the truncation boundary."
        server, state, log = self.root / "server.py", self.root / "state.json", self.root / "calls.jsonl"
        server.write_text(SERVER.replace('"Amount unit: " + state["unit"]', 'state["description"]'), encoding="utf-8")
        state.write_text(json.dumps({"unit": "yuan", "description": description}), encoding="utf-8")
        manager = McpHostManager(timeout_seconds=8)
        self.engine.mcp_host_manager = manager
        service = McpManagementService(base_dir=self.root, manager=manager)
        try:
            configured = service.configure(profile_user_id=self.scope["profile_user_id"], server_id="demo", payload={
                "enabled": True, "transport": "stdio", "command": sys.executable,
                "args": [str(server), str(state), str(log)]})
            self.assertTrue(configured["ok"], configured)
            for name in ("mcp.family", "mcp.demo.resident"):
                self.assertTrue(save_capability_approval_mode(base_dir=self.root,
                    profile_user_id=self.scope["profile_user_id"], capability_id=name, mode="trusted_auto_allow")["ok"])
            self.begin(1)

            def act(name, arguments):
                self.request(action=(name, arguments))
                result, _ = self.execute_response()
                if name == "capability_invoke":
                    self.assertIsNotNone(result.capability_result, result.followup_context)
                    self.assertFalse(result.capability_result.is_error, result.followup_context)
                return result

            fingerprints, revisions, update_counts = [], [], []
            for _ in range(4):
                loaded = act("capability_load", {"capability_ids": ["mcp.demo.resident"]})
                bundle = loaded.tool_instruction_documents[0]
                self.assertEqual(bundle["kind"], "capability_bundle")
                self.assertEqual(bundle["members"][0]["id"], "mcp.demo.resident")
                self.assertIn(description, bundle["members"][0]["content"])
                act("capability_invoke", {"capability_id": "mcp.demo.resident", "arguments": {"amount": 10}})
                context, payload = self.request()
                selection = context[TOOL_CAPABILITY_SELECTION_FIELD]
                fingerprints.append(catalog_state(selection)["tools"]["mcp.demo.resident"]["fingerprint"])
                revisions.append(selection.capability_catalog.revision)
                update_counts.append(json.dumps(payload["messages"], ensure_ascii=False).count("【能力目录更新】"))
            self.assertEqual(len(set(fingerprints)), 1)
            self.assertEqual(len(set(revisions)), 1)
            self.assertEqual(update_counts, [update_counts[0]] * 4)
            self.assertEqual(len(log.read_text().splitlines()), 4)
            # Same persisted summary, real contract suffix change: it must still be visible.
            state.write_text(json.dumps({"unit": "yuan", "description": description + " New final rule."}), encoding="utf-8")
            self.assertTrue(service.discover(profile_user_id=self.scope["profile_user_id"], server_id="demo")["ok"])
            changed, changed_payload = self.request()
            selection = changed[TOOL_CAPABILITY_SELECTION_FIELD]
            self.assertNotEqual(selection.capability_catalog.revision, revisions[-1])
            self.assertGreater(json.dumps(changed_payload["messages"], ensure_ascii=False).count("【能力目录更新】"), update_counts[-1])
        finally:
            self.assertTrue(manager.close())
