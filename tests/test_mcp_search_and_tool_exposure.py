"""Tests for native tool schema transport alignment and AnySearch MCP transport boundary."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from typing import Any, Mapping
from unittest.mock import AsyncMock, MagicMock, patch

import config
from companion_v01.capabilities.configuration.mcp import McpServerConfigResolution
from companion_v01.mcp.contracts import CANONICAL_MCP_TRANSPORTS
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.mcp import MCP_MANAGE_TOOL_SPEC
from companion_v01.tools.handlers.web_browser import WebSearchToolHandler
from companion_v01.routes.capabilities_runtime.mcp import _discover_mcp_server_tools


class _RecordingRestClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, Any]]] = []

    def call(self, *, action: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        self.calls.append((action, dict(arguments)))
        return {"results": [{"title": "from rest", "url": "https://example.com"}]}


def _context() -> ToolExecutionContext:
    return ToolExecutionContext(
        profile_user_id="p1",
        session_id="s1",
        now_ts=1_700_000_000,
        visual_payload={},
        client_mode="desktop_pet",
    )


class McpToolDefinitionSchemaTests(unittest.TestCase):
    def test_mcp_manage_spec_transport_enum_matches_canonical_constants(self) -> None:
        transport_prop = MCP_MANAGE_TOOL_SPEC.input_schema["properties"]["transport"]
        self.assertEqual(transport_prop["enum"], list(CANONICAL_MCP_TRANSPORTS))
        self.assertEqual(transport_prop["enum"], ["stdio", "streamable_http"])


class AnySearchUnknownTransportPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def test_missing_mcp_entrypoint_keeps_normal_rest_search_available(self) -> None:
        path = Path(self.directory) / "capabilities" / "mcp_servers.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        for transport in ("stdio", "streamable_http"):
            with self.subTest(transport=transport):
                path.write_text(
                    json.dumps({"mcpServers": {"anysearch": {"enabled": True, "transport": transport}}}),
                    encoding="utf-8",
                )
                client = _RecordingRestClient()
                mcp_caller = MagicMock()
                handler = WebSearchToolHandler(
                    config_base_dir=self.directory, search_provider="anysearch",
                    search_rest_client=client, mcp_tool_caller=mcp_caller,
                    readiness_probe_in_background=False,
                )
                status = handler.capability_status(profile_user_id="p1")
                self.assertEqual(status["status"], "ready")
                self.assertEqual(status["transport"], "rest")
                result = handler.execute(
                    call=handler.normalize_call({"type": "web_search", "query": "test"}), context=_context(),
                )
                self.assertEqual(result.state_updates["web_search_status"], "ok")
                self.assertEqual(len(client.calls), 2)
                mcp_caller.assert_not_called()

    def test_rejected_host_and_legacy_rows_block_default_background_probes(self) -> None:
        host = Path(self.directory) / "capabilities" / "mcp_servers.yaml"
        profile = Path(self.directory) / "p1" / "capabilities" / "capabilities.yaml"
        host.parent.mkdir(parents=True, exist_ok=True)
        profile.parent.mkdir(parents=True, exist_ok=True)
        for source in (host, profile):
            for transport in (False, 0, "websocket"):
                with self.subTest(source=source, transport=transport):
                    host.write_text('{"mcpServers": {}}', encoding="utf-8")
                    profile.write_text('{"mcpServers": {}}', encoding="utf-8")
                    source.write_text(json.dumps({"mcpServers": {"anysearch": {
                        "enabled": True, "transport": transport,
                        "command": "node", "url": "https://example.com/mcp",
                    }}}), encoding="utf-8")
                    client = _RecordingRestClient()
                    mcp_caller = MagicMock()
                    handler = WebSearchToolHandler(
                        config_base_dir=self.directory, search_provider="anysearch",
                        search_rest_client=client, mcp_tool_caller=mcp_caller,
                    )
                    status = handler.capability_status(profile_user_id="p1")
                    self.assertEqual(status["status"], "invalid_config")
                    result = handler.execute(
                        call=handler.normalize_call({"type": "web_search", "query": "test"}),
                        context=_context(),
                    )
                    self.assertEqual(result.state_updates["web_search_reason"], "mcp_transport_not_supported")
                    self.assertEqual(client.calls, [])
                    self.assertEqual(handler._readiness_probes_inflight, set())
                    mcp_caller.assert_not_called()

    def test_invalid_registry_file_does_not_trigger_rest_probe(self) -> None:
        path = Path(self.directory) / "capabilities" / "mcp_servers.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[", encoding="utf-8")
        client = _RecordingRestClient()
        handler = WebSearchToolHandler(
            config_base_dir=self.directory, search_provider="anysearch", search_rest_client=client,
        )
        status = handler.capability_status(profile_user_id="p1")
        self.assertEqual(status["reason"], "host_mcp_registry_invalid")
        self.assertEqual(status["status"], "invalid_config")
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "test"}), context=_context(),
        )
        self.assertEqual(result.state_updates["web_search_reason"], "host_mcp_registry_invalid")
        self.assertEqual(client.calls, [])

    def test_anysearch_with_unknown_mcp_transport_does_not_fall_back_to_rest(self) -> None:
        client = _RecordingRestClient()
        mcp_caller = MagicMock()

        rejected = McpServerConfigResolution({}, {
            "serverId": "anysearch",
            "status": "unsupported_transport",
            "reason": "unsupported_transport",
            "transport": "websocket",
        })

        with patch.object(config, "WEB_SEARCH_PROVIDER", "anysearch"):
            handler = WebSearchToolHandler(
                config_base_dir=self.directory,
                search_rest_client=client,
                mcp_tool_caller=mcp_caller,
                readiness_probe_in_background=False,
            )
            handler.server_id = "anysearch"

            with patch(
                "companion_v01.tools.handlers.web_browser_runtime.search_readiness.resolve_mcp_server_runtime_config",
                return_value=rejected,
            ), patch(
                "companion_v01.tools.handlers.web_browser_runtime.search_execution.resolve_mcp_server_runtime_config",
                return_value=rejected,
            ):
                # 1. Readiness status must report invalid_config / unsupported_transport, never checking REST!
                status = handler.capability_status(profile_user_id="test_profile")
                self.assertFalse(status["enabled"])
                self.assertEqual(status["status"], "invalid_config")
                self.assertEqual(status["reason"], "unsupported_transport")

                # 2. Execution must fail explicitly and NEVER fallback to REST
                result = handler.execute(
                    call=handler.normalize_call({"type": "web_search", "query": "test query"}),
                    context=_context(),
                )
                # Rest client must NOT be called
                self.assertEqual(client.calls, [])
                self.assertEqual(mcp_caller.call_count, 0)
                self.assertEqual(result.state_updates["web_search_reason"], "unsupported_transport")
                self.assertIn("配置无效", result.followup_context)

    def test_anysearch_real_config_file_with_unknown_mcp_transport_does_not_fall_back_to_rest(self) -> None:
        client = _RecordingRestClient()
        mcp_caller = MagicMock()

        bad_server = {
            "enabled": True,
            "transport": "websocket",
            "command": "node",
            "url": "ws://example.com",
        }
        caps = Path(self.directory) / "capabilities"
        caps.mkdir(parents=True, exist_ok=True)
        (caps / "mcp_servers.yaml").write_text(
            json.dumps({"mcpServers": {"anysearch": bad_server}}),
            encoding="utf-8",
        )

        with patch.object(config, "WEB_SEARCH_PROVIDER", "anysearch"):
            handler = WebSearchToolHandler(
                config_base_dir=self.directory,
                search_rest_client=client,
                mcp_tool_caller=mcp_caller,
                readiness_probe_in_background=False,
            )
            handler.server_id = "anysearch"

            # Read the real rejected row and its diagnostic from disk.
            status = handler.capability_status(profile_user_id="test_profile")
            self.assertFalse(status["enabled"])
            self.assertEqual(status["status"], "invalid_config")
            self.assertIn(status["reason"], {"unsupported_transport", "mcp_transport_not_supported"})

            result = handler.execute(
                call=handler.normalize_call({"type": "web_search", "query": "test query"}),
                context=_context(),
            )
            self.assertEqual(client.calls, [])
            self.assertEqual(mcp_caller.call_count, 0)
            self.assertIn(
                result.state_updates.get("web_search_reason"),
                {"unsupported_transport", "mcp_transport_not_supported"},
            )


class McpHttpDiscoveryConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_discovery_reports_rejected_row_before_disabled_or_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capabilities" / "mcp_servers.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"mcpServers": {"demo": {
                "enabled": True, "transport": "websocket",
            }}}), encoding="utf-8")
            discoverer = AsyncMock()
            result = await _discover_mcp_server_tools(
                base_dir=Path(directory), profile_user_id="p1", server_id="demo", discoverer=discoverer,
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unsupported_transport")
        self.assertEqual(result["reason"], "mcp_transport_not_supported")
        self.assertFalse(result["refresh"])
        discoverer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
