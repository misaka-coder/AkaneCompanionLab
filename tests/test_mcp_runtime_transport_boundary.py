"""Tests for MCP runtime dispatch, host manager and adapter boundary behavior under unknown transports."""

from __future__ import annotations

import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from capcore_adapter_mcp import McpClientError
from companion_v01.capabilities.adapters.mcp import McpStdioCapabilityAdapter
from companion_v01.mcp.contracts import McpStdioDiscoveryError
from companion_v01.mcp.runtime import McpHostManager
from companion_v01.mcp.management import McpManagementService
from companion_v01.mcp.transport.dispatch import McpToolCaller, McpToolDiscoverer
from companion_v01.mcp.transport.stdio import McpStdioToolCaller, McpStdioToolDiscoverer
from companion_v01.tools.exposure.providers import build_mcp_adapter_tool_handlers


class McpDispatchTransportBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_discoverer_rejects_unknown_transport_with_zero_dispatch(self) -> None:
        discoverer = McpToolDiscoverer()
        discoverer._stdio = AsyncMock()
        discoverer._streamable_http = MagicMock()
        discoverer._streamable_http.list_tools = AsyncMock()

        bad_server = {
            "transport": "websocket",
            "command": "node",
            "url": "ws://127.0.0.1:8080",
        }
        with self.assertRaises(McpStdioDiscoveryError) as ctx:
            await discoverer(server=bad_server)

        self.assertIn("unsupported_transport", str(ctx.exception))
        self.assertEqual(discoverer._stdio.call_count, 0)
        self.assertEqual(discoverer._streamable_http.list_tools.call_count, 0)

    async def test_caller_rejects_unknown_transport_with_zero_dispatch(self) -> None:
        caller = McpToolCaller()
        caller._stdio = AsyncMock()
        caller._streamable_http = MagicMock()
        caller._streamable_http.call_tool = AsyncMock()
        caller._streamable_http_worker = MagicMock()
        caller._streamable_http_worker.call_tool = AsyncMock()

        bad_server = {
            "transport": "grpc",
            "command": "python",
            "url": "grpc://127.0.0.1:9090",
        }
        with self.assertRaises(McpStdioDiscoveryError) as ctx:
            await caller(server=bad_server, tool_name="dummy_tool", arguments={})

        self.assertIn("unsupported_transport", str(ctx.exception))
        self.assertEqual(caller._stdio.call_count, 0)
        self.assertEqual(caller._streamable_http.call_tool.call_count, 0)
        self.assertEqual(caller._streamable_http_worker.call_tool.call_count, 0)


class McpAdapterBoundaryTests(unittest.TestCase):
    def test_adapter_constructor_rejects_unknown_transport(self) -> None:
        bad_server = {
            "enabled": True,
            "transport": "websocket",
            "command": "node",
            "url": "ws://example.com",
        }
        with self.assertRaises(ValueError) as ctx:
            McpStdioCapabilityAdapter(
                provider_id="provider.mcp.test",
                server_id="test",
                server_config=bad_server,
                tool_configs=(),
            )
        self.assertIn("unsupported_transport", str(ctx.exception))


class McpHostManagerTransportBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.manager = McpHostManager(timeout_seconds=5.0)

    async def asyncTearDown(self) -> None:
        self.manager.close()

    def test_discover_unknown_transport_records_error_and_dispatches_zero(self) -> None:
        self.manager._ensure_started()
        mock_stdio = MagicMock()
        mock_stdio.list_tools = AsyncMock()
        mock_http = MagicMock()
        mock_http.list_tools = AsyncMock()
        self.manager._stdio = mock_stdio
        self.manager._http = mock_http

        bad_server = {
            "enabled": True,
            "transport": "websocket",
            "command": "node",
            "url": "ws://127.0.0.1:8000",
        }

        with self.assertRaises(McpClientError) as ctx:
            self.manager.discover(
                profile_user_id="user1",
                server_id="bad_srv",
                server_config=bad_server,
            )
        self.assertIn("unsupported_transport", str(ctx.exception))

        status = self.manager.status(profile_user_id="user1", server_id="bad_srv")
        self.assertEqual(status["status"], "error")
        self.assertEqual(status["reason"], "unsupported_transport")

        # Verify zero subprocess or HTTP dispatch occurred
        self.assertEqual(mock_stdio.list_tools.call_count, 0)
        self.assertEqual(mock_http.list_tools.call_count, 0)

    async def test_call_tool_unknown_transport_records_error_and_does_not_crash_finally(self) -> None:
        self.manager._ensure_started()
        mock_stdio = MagicMock()
        mock_stdio.call_tool = AsyncMock()
        mock_stdio.confirmed_tools = MagicMock(return_value=())
        self.manager._stdio = mock_stdio

        bad_server = {
            "enabled": True,
            "transport": "custom_rpc",
            "command": "python",
            "url": "rpc://127.0.0.1:8000",
        }

        with self.assertRaises(McpClientError) as ctx:
            await self.manager.acall_tool(
                profile_user_id="user1",
                server_id="bad_srv",
                server_config=bad_server,
                tool_name="echo",
                arguments={},
            )
        self.assertIn("unsupported_transport", str(ctx.exception))

        status = self.manager.status(profile_user_id="user1", server_id="bad_srv")
        self.assertEqual(status["status"], "error")
        self.assertEqual(status["reason"], "unsupported_transport")
        self.assertEqual(mock_stdio.call_tool.call_count, 0)

    def test_revision_protection_preserves_valid_state_against_stale_or_invalid_update(self) -> None:
        self.manager._mark("u1", "s1", status="configured", reason="")
        rev1 = self.manager.contract_revision(profile_user_id="u1", server_id="s1")
        with self.manager._lock:
            self.manager._contract_epochs[("u1", "s1")] = self.manager._contract_epochs.get(("u1", "s1"), 0) + 1
        rev2 = self.manager.contract_revision(profile_user_id="u1", server_id="s1")
        self.assertNotEqual(rev1, rev2)

        # Mark current with stale revision should not mutate the status
        self.manager._mark_current("u1", "s1", rev1, status="error", reason="stale_error")
        self.assertEqual(self.manager.status(profile_user_id="u1", server_id="s1")["status"], "configured")

    def test_stop_server_with_invalid_env_fails_cleanly(self) -> None:
        self.manager._ensure_started()
        bad_env_server = {
            "enabled": True,
            "transport": "stdio",
            "command": "python",
            "env": {"FOO": "${DEFINITELY_NONEXISTENT_ENV_VAR_12345}"},
        }
        result = self.manager.stop_server(
            profile_user_id="user1",
            server_id="bad_env_srv",
            server_config=bad_env_server,
            disabled=True,
        )
        self.assertFalse(result.get("ok"))
        self.assertEqual(result.get("status"), "error")
        self.assertEqual(result.get("reason"), "mcp_server_stop_failed")
        status = self.manager.status(profile_user_id="user1", server_id="bad_env_srv")
        self.assertEqual(status["status"], "error")
        self.assertEqual(status["reason"], "mcp_server_stop_failed")

    def test_repair_invalid_registration_keeps_new_manager_session_ready(self) -> None:
        self.manager._ensure_started()
        http = MagicMock()
        http.list_tools = AsyncMock(return_value=())
        http.aclose_server = AsyncMock()
        http.aclose = AsyncMock()
        self.manager._http = http
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capabilities" / "mcp_servers.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"mcpServers": {"demo": {
                "enabled": True, "transport": "websocket",
            }}}), encoding="utf-8")
            service = McpManagementService(base_dir=directory, manager=self.manager)
            revision = self.manager.contract_revision(profile_user_id="p1", server_id="demo")
            result = service.configure(
                profile_user_id="p1", server_id="demo",
                payload={"enabled": True, "transport": "http", "url": "https://example.com/mcp"},
            )
            self.assertTrue(result["ok"])
            self.assertEqual(self.manager.status(profile_user_id="p1", server_id="demo")["status"], "ready")
            self.assertEqual(self.manager.contract_revision(profile_user_id="p1", server_id="demo"), revision)
            http.list_tools.assert_awaited_once()
            http.aclose_server.assert_not_called()


class McpStdioDirectEntrypointTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_direct_rejects_non_stdio_and_false_zero_without_subprocess(self) -> None:
        discoverer = McpStdioToolDiscoverer()
        caller = McpStdioToolCaller()

        with patch("asyncio.create_subprocess_exec") as mock_exec:
            for bad_transport in (False, 0, "websocket", "streamable_http"):
                bad_srv = {"transport": bad_transport, "command": "python"}
                with self.assertRaises(McpStdioDiscoveryError) as ctx:
                    await discoverer(server=bad_srv)
                self.assertIn("unsupported_transport", str(ctx.exception))

                with self.assertRaises(McpStdioDiscoveryError) as ctx:
                    await caller(server=bad_srv, tool_name="echo", arguments={})
                self.assertIn("unsupported_transport", str(ctx.exception))

            self.assertEqual(mock_exec.call_count, 0)

    async def test_stdio_direct_accepts_canonical_and_uppercase_stdio(self) -> None:
        discoverer = McpStdioToolDiscoverer()
        caller = McpStdioToolCaller()

        for good_transport in ("stdio", "STDIO", "  stdio  ", None, "", "   "):
            srv = {"transport": good_transport}
            with self.assertRaises(McpStdioDiscoveryError) as ctx:
                await discoverer(server=srv)
            self.assertIn("missing_command", str(ctx.exception))

            with self.assertRaises(McpStdioDiscoveryError) as ctx:
                await caller(server=srv, tool_name="echo")
            self.assertIn("missing_command", str(ctx.exception))


class McpToolExposureBoundaryTests(unittest.TestCase):
    def test_exposure_skips_unsupported_transport_server(self) -> None:
        configs = {
            "valid_stdio": {
                "enabled": True,
                "transport": "stdio",
                "command": "python",
                "tools": [{"name": "tool1", "description": "desc1"}],
            },
            "unsupported_srv": {
                "enabled": True,
                "transport": "websocket",
                "command": "node",
                "url": "ws://example.com",
                "tools": [{"name": "tool2", "description": "desc2"}],
            },
        }

        engine = MagicMock()
        engine.capability_config_base_dir = "dummy_dir"
        engine.mcp_host_manager = None
        engine._mcp_capability_adapter_cache = {}

        with patch(
            "companion_v01.tools.exposure.providers.get_effective_mcp_server_configs",
            return_value=configs,
        ), patch(
            "companion_v01.tools.exposure.providers.load_capability_config",
            return_value={},
        ):
            handlers = build_mcp_adapter_tool_handlers(
                engine,
                profile_user_id="p1",
            )
            # Only valid_stdio produces handlers, unsupported_srv is completely skipped
            handler_keys = list(handlers.keys())
            self.assertTrue(any("valid_stdio" in k or "tool1" in k for k in handler_keys))
            self.assertFalse(any("unsupported_srv" in k or "tool2" in k for k in handler_keys))


if __name__ == "__main__":
    unittest.main()
