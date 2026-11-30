"""Exact saved MCP projections must not replace or oscillate confirmed contracts."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from capcore_adapter_mcp import McpClientError

from companion_v01.capabilities.configuration.mcp_validation import normalize_mcp_tool_discovery_payload
from companion_v01.mcp.contracts import _tool_record_from_config
from companion_v01.mcp.management import McpManagementService
from companion_v01.mcp.runtime import McpHostManager


def tool(description: str) -> dict:
    return {
        "name": "search",
        "description": description,
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    }


def projected(tools: list[dict]) -> list[dict]:
    result = normalize_mcp_tool_discovery_payload("demo", {"tools": tools})
    if not result.get("ok"):
        raise AssertionError(result)
    return result["tools"]


def config(tools: list[dict]) -> dict:
    return {
        "enabled": True,
        "transport": "stdio",
        "command": "controlled-mcp-never-executed",
        "args": [],
        "tools": deepcopy(tools),
    }


class MemoryTransport:
    """Only transport I/O is replaced; manager confirmation and sink stay real."""

    def __init__(self) -> None:
        self.tools: list[dict] = []
        self.list_calls = 0
        self.call_calls = 0

    async def list_tools(self, _server):
        self.list_calls += 1
        return self.confirmed_tools(_server)

    async def call_tool(self, _server, _name, _arguments, *, expected_tool=None):
        self.call_calls += 1
        return {"content": [{"type": "text", "text": "controlled result"}]}

    def confirmed_tools(self, _server):
        return tuple(_tool_record_from_config(item) for item in self.tools)


class McpCatalogProjectionIdentityTests(unittest.TestCase):
    def test_public_text_truncation_is_stable_across_repeated_save_load_projection(self):
        for boundary in (' ', '\n', '\t', '\u3000'):
            with self.subTest(boundary=repr(boundary)):
                declarations = [tool('A' * 239 + boundary + 'Complete suffix.')]
                first = projected(declarations)
                self.assertEqual(first, projected(first))
                self.assertEqual(first[0]['description'], 'A' * 239)

    def setUp(self):
        self.manager = McpHostManager()
        self.transport = MemoryTransport()
        self.manager._stdio = self.transport
        # No SDK connection, process, environment resolution or network access.
        self.manager._runtime_server = lambda *_args: object()
        self.addCleanup(self.manager.close)

    def revision(self):
        return self.manager.contract_revision(profile_user_id="alice", server_id="demo")

    def confirm(self, captured: dict, declarations: list[dict], *, revision=None):
        self.transport.tools = deepcopy(declarations)
        return asyncio.run(self.manager._discover_once(
            profile_user_id="alice", server_id="demo", server_config=captured,
            expected_revision=self.revision() if revision is None else revision,
        ))

    def confirmed(self, saved: dict, *, profile="alice"):
        return self.manager.confirmed_tools(
            profile_user_id=profile, server_id="demo", server_config=saved,
        )

    def service(self):
        with patch("companion_v01.mcp.management.migrate_legacy_profile_mcp_servers",
                   return_value={"ok": True}):
            return McpManagementService(base_dir=Path("controlled-no-io"), manager=self.manager)

    def call(self, captured: dict, *, revision=""):
        return asyncio.run(self.manager._call_tool(
            profile_user_id="alice", server_id="demo", server_config=captured,
            tool_name="search", arguments={"query": "example"}, expected_revision=revision,
        ))

    def test_all_description_normalizations_keep_the_complete_confirmed_declaration(self):
        cases = (
            ("length", "Public guidance. " * 40, ("Public guidance. " * 40)[:240]),
            ("whitespace", "First line.\n\n   Second\tline.", "First line. Second line."),
            ("secret_marker", "Use token pagination to read subsequent results.", ""),
            ("local_path", "Read C:\\local\\usage.txt for public guidance.",
             "Read [local_path] for public guidance."),
        )
        for label, description, expected_saved_description in cases:
            with self.subTest(normalization=label):
                declaration = tool(description)
                saved_tools = projected([declaration])
                self.assertEqual(saved_tools[0]["description"], expected_saved_description)
                self.assertNotEqual(saved_tools[0]["description"], description)
                self.confirm(config([declaration]), [declaration])
                confirmed = self.confirmed(config(saved_tools))
                self.assertIsNotNone(confirmed)
                self.assertEqual(confirmed[0]["description"], description)
                self.assertEqual(confirmed[0]["inputSchema"], declaration["inputSchema"])

    def test_schema_and_annotations_use_the_formal_projection_without_losing_full_contract(self):
        declaration = tool("Complete public contract.")
        declaration["inputSchema"]["properties"]["query"]["description"] = "First line.\n Second line."
        declaration["inputSchema"]["properties"]["api_key"] = {"type": "string"}
        declaration["outputSchema"] = {"type": "object", "title": "Output\n  result"}
        declaration["annotations"].update({"title": "Search\n  tool", "customHint": "extension"})
        saved_tools = projected([declaration])
        self.assertNotIn("api_key", saved_tools[0]["inputSchema"]["properties"])
        self.assertNotIn("customHint", saved_tools[0]["annotations"])
        self.assertNotEqual(saved_tools[0]["outputSchema"], declaration["outputSchema"])
        self.confirm(config([declaration]), [declaration])
        confirmed = self.confirmed(config(saved_tools))
        self.assertIsNotNone(confirmed)
        for key in ("description", "inputSchema", "outputSchema", "annotations"):
            self.assertEqual(confirmed[0][key], declaration[key])

    def test_captured_and_new_confirmed_catalogs_recognize_only_their_exact_projections(self):
        before = tool("Original complete guidance. " * 30)
        after = tool("Changed complete guidance. " * 30)
        self.confirm(config([before]), [after])
        for declarations in ([before], projected([before]), [after], projected([after])):
            with self.subTest(description=declarations[0]["description"][:30]):
                confirmed = self.confirmed(config(declarations))
                self.assertIsNotNone(confirmed)
                self.assertEqual(confirmed[0]["description"], after["description"])

    def test_unrelated_new_shared_metadata_is_not_overridden(self):
        declaration = tool("Original complete guidance. " * 30)
        self.confirm(config([declaration]), [declaration])
        baseline = config(projected([declaration]))
        changed_tools = []
        changed = deepcopy(baseline)
        changed["tools"][0]["description"] = "Shared newer public guidance."
        changed_tools.append(("description", changed))
        changed = deepcopy(baseline)
        changed["tools"][0]["inputSchema"]["properties"]["new_required_input"] = {"type": "integer"}
        changed_tools.append(("input_schema", changed))
        changed = deepcopy(baseline)
        changed["tools"][0]["outputSchema"] = {"type": "string"}
        changed_tools.append(("output_schema", changed))
        changed = deepcopy(baseline)
        changed["tools"][0]["annotations"]["destructiveHint"] = True
        changed_tools.append(("annotation", changed))
        for label, saved in changed_tools:
            with self.subTest(metadata=label):
                self.assertIsNone(self.confirmed(saved))

    def test_changed_endpoint_and_other_profile_cannot_reuse_confirmed_metadata(self):
        declaration = tool("Original complete guidance. " * 30)
        self.confirm(config([declaration]), [declaration])
        saved = config(projected([declaration]))
        for field, value in (("command", "another-controlled-command"), ("args", ["changed"])):
            with self.subTest(field=field):
                self.assertIsNone(self.confirmed({**saved, field: value}))
        self.assertIsNone(self.confirmed(saved, profile="bob"))

    def test_stale_revision_discovery_is_rejected_before_transport_or_confirmation(self):
        declaration = tool("Original complete guidance. " * 30)
        captured = config([declaration])
        old_revision = self.revision()
        self.manager.stop_server(profile_user_id="alice", server_id="demo", server_config=captured)
        with self.assertRaisesRegex(McpClientError, "mcp_config_changed_during_discovery"):
            self.confirm(captured, [declaration], revision=old_revision)
        self.assertEqual(self.transport.list_calls, 0)
        self.assertIsNone(self.confirmed(config(projected([declaration]))))

    def test_sink_persists_changed_confirmation_from_the_captured_full_catalog(self):
        before = tool("Original complete guidance. " * 30)
        after = tool("Changed complete guidance. " * 30)
        saved = config(projected([before]))
        saved["tools"][0].update({"risk": "high", "confirm": "always", "modelVisible": False,
                                  "promptExposed": False, "effects": ["network_read"]})
        self.service()
        self.transport.tools = [after]

        def save(**kwargs):
            saved["tools"] = deepcopy(kwargs["payload"]["tools"])
            return {"ok": True}

        with patch("companion_v01.mcp.management.get_mcp_server_runtime_config",
                   side_effect=lambda **_kwargs: deepcopy(saved)), \
             patch("companion_v01.mcp.management.save_mcp_server_discovery", side_effect=save) as writer:
            self.call(config([before]))
        writer.assert_called_once()
        persisted = saved["tools"][0]
        self.assertEqual(persisted["description"], projected([after])[0]["description"])
        self.assertEqual(persisted["risk"], "high")
        self.assertEqual(persisted["confirm"], "always")
        self.assertEqual(persisted["effects"], ["network_read"])
        self.assertFalse(persisted["modelVisible"])
        self.assertFalse(persisted["promptExposed"])
        confirmed = self.confirmed(saved)
        self.assertIsNotNone(confirmed)
        self.assertEqual(confirmed[0]["description"], after["description"])

    def test_sink_cannot_overwrite_an_unrelated_newer_shared_catalog(self):
        before = tool("Original complete guidance. " * 30)
        after = tool("Changed complete guidance. " * 30)
        newer = config(projected([tool("Shared newer public declaration.")]))
        self.service()
        self.transport.tools = [after]
        with patch("companion_v01.mcp.management.get_mcp_server_runtime_config", return_value=newer), \
             patch("companion_v01.mcp.management.save_mcp_server_discovery") as writer:
            self.call(config([before]))
        writer.assert_not_called()
        self.assertIsNone(self.confirmed(newer))

    def test_sink_rejects_disabled_or_changed_endpoint_and_stale_revision(self):
        before = tool("Original complete guidance. " * 30)
        after = tool("Changed complete guidance. " * 30)
        captured = config([before])
        saved = config(projected([before]))
        service = self.service()
        current_revision = self.revision()
        for current in ({**saved, "enabled": False}, {**saved, "command": "changed-command"}):
            with self.subTest(current=current["command"], enabled=current["enabled"]), \
                 patch("companion_v01.mcp.management.get_mcp_server_runtime_config", return_value=current), \
                 patch("companion_v01.mcp.management.save_mcp_server_discovery") as writer:
                service._persist_invocation_catalog("alice", "demo", captured, [after], current_revision)
                writer.assert_not_called()
        self.manager.stop_server(profile_user_id="alice", server_id="demo", server_config=captured)
        with patch("companion_v01.mcp.management.get_mcp_server_runtime_config", return_value=saved), \
             patch("companion_v01.mcp.management.save_mcp_server_discovery") as writer:
            service._persist_invocation_catalog("alice", "demo", captured, [after], current_revision)
            writer.assert_not_called()

    def test_call_rejects_stale_revision_before_dispatch_or_sink(self):
        declaration = tool("Original complete guidance. " * 30)
        captured = config([declaration])
        old_revision = self.revision()
        self.service()
        self.manager.stop_server(profile_user_id="alice", server_id="demo", server_config=captured)
        with patch("companion_v01.mcp.management.get_mcp_server_runtime_config") as reader, \
             patch("companion_v01.mcp.management.save_mcp_server_discovery") as writer:
            with self.assertRaisesRegex(McpClientError, "executor_runtime_changed"):
                self.call(captured, revision=old_revision)
            reader.assert_not_called()
            writer.assert_not_called()
        self.assertEqual(self.transport.call_calls, 0)

    def test_unchanged_confirmation_does_not_rewrite_the_saved_projection(self):
        declaration = tool("Original complete guidance. " * 30)
        saved = config(projected([declaration]))
        self.service()
        self.transport.tools = [declaration]
        with patch("companion_v01.mcp.management.get_mcp_server_runtime_config", return_value=saved), \
             patch("companion_v01.mcp.management.save_mcp_server_discovery") as writer:
            self.call(config([declaration]))
        writer.assert_not_called()
        confirmed = self.confirmed(saved)
        self.assertIsNotNone(confirmed)
        self.assertEqual(confirmed[0]["description"], declaration["description"])
