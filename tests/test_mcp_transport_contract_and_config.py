"""Tests for MCP transport contract unification, configuration normalization and catalog projection."""

from __future__ import annotations

import unittest
import json
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from companion_v01.capabilities.configuration.mcp import (
    build_mcp_server_config_entry,
    build_mcp_tool_config_entry,
    get_effective_mcp_server_configs,
    load_host_mcp_server_configs,
    migrate_legacy_profile_mcp_servers,
    resolve_mcp_server_runtime_config,
)
from companion_v01.capabilities.configuration.storage import load_capability_config
from companion_v01.capabilities.configuration.mcp_validation import (
    _mcp_server_endpoint_identity,
    normalize_mcp_server_config_payload,
)
from companion_v01.mcp.contracts import (
    CANONICAL_MCP_TRANSPORTS,
    _config_fingerprint,
    is_mcp_entrypoint_configured,
    is_supported_mcp_transport,
    mcp_adapter_type_for_transport,
    mcp_execution_location_for_transport,
    normalize_mcp_transport,
)


class McpTransportContractTests(unittest.TestCase):
    def test_canonical_transports_constant(self) -> None:
        self.assertEqual(CANONICAL_MCP_TRANSPORTS, ("stdio", "streamable_http"))

    def test_normalize_mcp_transport_defaults_and_whitespace(self) -> None:
        self.assertEqual(normalize_mcp_transport(None), "stdio")
        self.assertEqual(normalize_mcp_transport(""), "stdio")
        self.assertEqual(normalize_mcp_transport("   "), "stdio")
        self.assertEqual(normalize_mcp_transport("stdio"), "stdio")
        self.assertEqual(normalize_mcp_transport("  stdio  "), "stdio")

    def test_normalize_mcp_transport_http_aliases(self) -> None:
        for alias in ("http", "HTTP", "StreamableHTTP", "streamablehttp", "streamable_http", "streamable-http"):
            self.assertEqual(normalize_mcp_transport(alias), "streamable_http")

    def test_normalize_mcp_transport_unknown_strings_and_idempotence(self) -> None:
        cases = ["websocket", "Websocket", "custom-transport", "CUSTOM_RPC"]
        for case in cases:
            norm = normalize_mcp_transport(case)
            self.assertNotIn(norm, CANONICAL_MCP_TRANSPORTS)
            # Idempotence
            self.assertEqual(normalize_mcp_transport(norm), norm)

    def test_normalize_mcp_transport_explicit_non_string_types(self) -> None:
        # Explicit booleans, numbers, collections must not silently default to stdio
        self.assertEqual(normalize_mcp_transport(False), "false")
        self.assertEqual(normalize_mcp_transport(True), "true")
        self.assertEqual(normalize_mcp_transport(0), "0")
        self.assertEqual(normalize_mcp_transport([]), "[]")
        self.assertFalse(is_supported_mcp_transport(False))
        self.assertFalse(is_supported_mcp_transport(0))

    def test_is_supported_mcp_transport(self) -> None:
        self.assertTrue(is_supported_mcp_transport("stdio"))
        self.assertTrue(is_supported_mcp_transport("streamable_http"))
        self.assertTrue(is_supported_mcp_transport("http"))
        self.assertFalse(is_supported_mcp_transport("websocket"))
        self.assertFalse(is_supported_mcp_transport("grpc"))
        self.assertFalse(is_supported_mcp_transport("false"))

    def test_is_mcp_entrypoint_configured(self) -> None:
        self.assertTrue(is_mcp_entrypoint_configured({"transport": "stdio", "command": "npx"}))
        self.assertFalse(is_mcp_entrypoint_configured({"transport": "stdio", "command": "   "}))
        self.assertFalse(is_mcp_entrypoint_configured({"transport": "stdio"}))

        self.assertTrue(is_mcp_entrypoint_configured({"transport": "streamable_http", "url": "https://api.example.com"}))
        self.assertFalse(is_mcp_entrypoint_configured({"transport": "http", "url": ""}))
        self.assertFalse(is_mcp_entrypoint_configured({"transport": "streamable_http"}))

        # Unknown transport must return False even if command and url are both provided!
        self.assertFalse(
            is_mcp_entrypoint_configured(
                {"transport": "websocket", "command": "node", "url": "ws://example.com"}
            )
        )

    def test_adapter_and_execution_location_mappings(self) -> None:
        self.assertEqual(mcp_adapter_type_for_transport("stdio"), "mcp_stdio")
        self.assertEqual(mcp_adapter_type_for_transport("streamable_http"), "mcp_streamable_http")
        self.assertEqual(mcp_adapter_type_for_transport("http"), "mcp_streamable_http")

        self.assertEqual(mcp_execution_location_for_transport("stdio"), "host")
        self.assertEqual(mcp_execution_location_for_transport("streamable_http"), "remote")
        self.assertEqual(mcp_execution_location_for_transport("http"), "remote")

        # Unsupported transport raises ValueError explicitly
        with self.assertRaises(ValueError):
            mcp_adapter_type_for_transport("websocket")
        with self.assertRaises(ValueError):
            mcp_execution_location_for_transport("websocket")


class McpConfigAndIdentityTests(unittest.TestCase):
    def test_config_fingerprint_unifies_aliases(self) -> None:
        cfg1 = {"transport": "http", "url": "http://127.0.0.1:8000"}
        cfg2 = {"transport": "streamable_http", "url": "http://127.0.0.1:8000"}
        self.assertEqual(_config_fingerprint(cfg1), _config_fingerprint(cfg2))

    def test_endpoint_identity_unifies_aliases_and_distinguishes_unknown(self) -> None:
        http1 = {"transport": "http", "url": "https://api.example.com"}
        http2 = {"transport": "streamable-http", "url": "https://api.example.com"}
        self.assertEqual(_mcp_server_endpoint_identity(http1), _mcp_server_endpoint_identity(http2))

        unknown = {"transport": "websocket", "url": "https://api.example.com"}
        self.assertNotEqual(_mcp_server_endpoint_identity(unknown), _mcp_server_endpoint_identity(http1))
        self.assertNotEqual(_mcp_server_endpoint_identity(unknown)[0], "stdio")

    def test_normalize_mcp_server_config_payload_rejects_unknown_transport(self) -> None:
        result = normalize_mcp_server_config_payload(
            "test_server",
            {"transport": "websocket", "command": "node", "url": "ws://example.com"},
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "unsupported_transport")
        self.assertEqual(result["reason"], "mcp_transport_not_supported")

    def test_build_mcp_server_config_entry_with_unknown_transport(self) -> None:
        bad_config: dict[str, Any] = {
            "enabled": True,
            "transport": "websocket",
            "command": "node",
            "url": "ws://example.com",
        }
        entry = build_mcp_server_config_entry("bad_srv", bad_config)
        self.assertEqual(entry["status"], "invalid_config")
        self.assertEqual(entry["reason"], "mcp_transport_not_supported")
        self.assertFalse(entry["configured"])
        self.assertEqual(entry["adapter"], "")
        self.assertEqual(entry["executionLocation"], "")

    def test_build_mcp_tool_config_entry_rejects_unknown_transport(self) -> None:
        tool = {"name": "test_tool", "description": "desc"}
        with self.assertRaises(ValueError):
            build_mcp_tool_config_entry("srv", tool, transport="websocket")


class McpRuntimeConfigResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.host_path = self.root / "capabilities" / "mcp_servers.yaml"
        self.profile_path = self.root / "p1" / "capabilities" / "capabilities.yaml"

    def _write(self, path: Path, servers: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    def test_legacy_load_rejects_false_and_zero_as_explicit_transports(self) -> None:
        for transport in (False, 0, "websocket"):
            with self.subTest(transport=transport):
                self._write(self.profile_path, {"demo": {"transport": transport}})
                resolved = resolve_mcp_server_runtime_config(
                    base_dir=self.root, profile_user_id="p1", server_id="demo",
                )
                self.assertEqual(resolved.config, {})
                self.assertEqual(resolved.warning["status"], "unsupported_transport")
                self.assertEqual(resolved.warning["reason"], "mcp_transport_not_supported")
                self.assertNotIn("transport", resolved.warning)

    def test_valid_host_wins_over_rejected_legacy_row(self) -> None:
        self._write(self.host_path, {"demo": {"transport": "stdio", "command": "host-mcp"}})
        self._write(self.profile_path, {"demo": {"transport": "websocket"}})
        resolved = resolve_mcp_server_runtime_config(
            base_dir=self.root, profile_user_id="p1", server_id="demo",
        )
        self.assertEqual(resolved.config["command"], "host-mcp")
        self.assertIsNone(resolved.warning)

    def test_unreadable_registry_is_reported_separately_from_absence(self) -> None:
        self.host_path.parent.mkdir(parents=True, exist_ok=True)
        self.host_path.write_text("[", encoding="utf-8")
        resolved = resolve_mcp_server_runtime_config(
            base_dir=self.root, profile_user_id="p1", server_id="demo",
        )
        self.assertEqual(resolved.config, {})
        self.assertEqual(resolved.warning["reason"], "host_mcp_registry_invalid")
        self.assertEqual(resolved.warning["status"], "invalid_config")

    def test_invalid_host_is_not_replaced_or_erased_by_legacy_migration(self) -> None:
        self._write(self.host_path, {"demo": {"transport": "websocket"}})
        self._write(self.profile_path, {
            "demo": {"transport": "stdio", "command": "legacy-mcp"},
            "other": {"transport": "stdio", "command": "other-mcp"},
        })
        host_before = self.host_path.read_bytes()
        profile_before = self.profile_path.read_bytes()
        resolved = resolve_mcp_server_runtime_config(
            base_dir=self.root, profile_user_id="p1", server_id="demo",
        )
        self.assertEqual(resolved.config, {})
        self.assertEqual(resolved.warning["status"], "unsupported_transport")
        effective = get_effective_mcp_server_configs(base_dir=self.root, profile_user_id="p1")
        self.assertNotIn("demo", effective)
        self.assertEqual(effective["other"]["command"], "other-mcp")
        migrated = migrate_legacy_profile_mcp_servers(base_dir=self.root)
        self.assertFalse(migrated["ok"])
        self.assertEqual(self.host_path.read_bytes(), host_before)
        self.assertEqual(self.profile_path.read_bytes(), profile_before)

    def test_resolver_uses_one_read_of_each_config_source_for_missing_and_invalid_rows(self) -> None:
        self._write(self.host_path, {"demo": {"transport": "websocket"}})
        for server_id in ("demo", "absent"):
            with self.subTest(server_id=server_id), patch(
                "companion_v01.capabilities.configuration.mcp.load_host_mcp_server_configs",
                wraps=load_host_mcp_server_configs,
            ) as host_reader, patch(
                "companion_v01.capabilities.configuration.mcp.load_capability_config",
                wraps=load_capability_config,
            ) as profile_reader:
                resolve_mcp_server_runtime_config(base_dir=self.root, profile_user_id="p1", server_id=server_id)
                host_reader.assert_called_once()
                profile_reader.assert_called_once()


if __name__ == "__main__":
    unittest.main()
