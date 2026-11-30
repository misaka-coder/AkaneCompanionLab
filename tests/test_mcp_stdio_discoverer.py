import unittest
import tempfile
import sys
from pathlib import Path
from unittest.mock import patch

from capcore_adapter_mcp import McpToolRecord
from companion_v01.mcp.contracts import McpStdioDiscoveryError
from companion_v01.mcp.transport import dispatch as mcp_dispatch
from companion_v01.mcp.transport import environment as mcp_environment
from companion_v01.mcp.transport import stdio as mcp_stdio


class McpStdioCommandResolutionTests(unittest.TestCase):
    def test_env_field_placeholder_hydrates_from_dotenv_before_server_env_merge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, ".env").write_text("GITHUB_TOKEN=resolved-token\n", encoding="utf-8")
            with patch.dict(mcp_environment.os.environ, {}, clear=True):
                env, args = mcp_environment._resolve_runtime_env_and_args(
                    raw_env={"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
                    args=["--token", "${GITHUB_PERSONAL_ACCESS_TOKEN}"],
                    cwd=temp_dir,
                )

        self.assertEqual(env["GITHUB_PERSONAL_ACCESS_TOKEN"], "resolved-token")
        self.assertEqual(args, ["--token", "resolved-token"])

    def test_missing_env_field_placeholder_fails_with_name_not_value(self) -> None:
        with patch.dict(mcp_environment.os.environ, {}, clear=True), self.assertRaisesRegex(
            McpStdioDiscoveryError,
            r"^mcp_credential_missing:GITHUB_TOKEN$",
        ):
            mcp_environment._resolve_runtime_env_and_args(
                raw_env={"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
                args=[],
                cwd=None,
            )

    def test_windows_cmd_file_is_executed_directly(self) -> None:
        with patch.object(mcp_environment.sys, "platform", "win32"), patch.object(
            mcp_environment.shutil,
            "which",
            return_value=r"D:\Program Files\nodejs\npx.CMD",
        ):
            exe, prefix_args = mcp_environment._resolve_stdio_command("npx")

        self.assertEqual(exe, r"D:\Program Files\nodejs\npx.CMD")
        self.assertEqual(prefix_args, [])

    def test_non_windows_command_keeps_resolved_executable(self) -> None:
        with patch.object(mcp_environment.sys, "platform", "linux"), patch.object(
            mcp_environment.shutil,
            "which",
            return_value="/usr/bin/npx",
        ):
            exe, prefix_args = mcp_environment._resolve_stdio_command("npx")

        self.assertEqual(exe, "/usr/bin/npx")
        self.assertEqual(prefix_args, [])


class McpTransportFacadeTests(unittest.IsolatedAsyncioTestCase):
    async def test_streamable_http_call_expands_header_placeholder_and_uses_sdk_client(self) -> None:
        class FakeHttpClient:
            def __init__(self) -> None:
                self.server = None

            async def call_tool(self, server, tool_name, arguments):
                self.server = server
                return {"content": [{"type": "text", "text": "ok"}], "isError": False}

        fake = FakeHttpClient()
        caller = mcp_dispatch.McpToolCaller(timeout_seconds=9)
        caller._streamable_http = fake

        with patch.dict(mcp_environment.os.environ, {"ANYSEARCH_API_KEY": "test-key"}, clear=False):
            result = await caller(
                server={
                    "serverId": "search",
                    "enabled": True,
                    "transport": "streamable_http",
                    "url": "https://mcp.example.test/rpc",
                    "headers": {"Authorization": "Bearer ${ANYSEARCH_API_KEY}"},
                },
                tool_name="search",
                arguments={"query": "Akane"},
            )

        self.assertFalse(result["isError"])
        self.assertEqual(fake.server.headers, {"Authorization": "Bearer test-key"})
        self.assertEqual(fake.server.url, "https://mcp.example.test/rpc")

    async def test_streamable_http_discovery_projects_sdk_tool_records(self) -> None:
        class FakeHttpClient:
            async def list_tools(self, server):
                del server
                return (
                    McpToolRecord(
                        name="search",
                        description="Search public pages.",
                        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
                    ),
                )

        discoverer = mcp_dispatch.McpToolDiscoverer(timeout_seconds=9)
        discoverer._streamable_http = FakeHttpClient()

        result = await discoverer(
            server={
                "serverId": "search",
                "enabled": True,
                "transport": "streamable_http",
                "url": "https://mcp.example.test/rpc",
            }
        )

        self.assertEqual(result["tools"][0]["name"], "search")
        self.assertEqual(result["tools"][0]["inputSchema"]["properties"]["query"]["type"], "string")


class McpStdioLargeResponseTests(unittest.IsolatedAsyncioTestCase):
    SERVER_SOURCE = '''
import json
import sys

text = "研究证据。" * int(sys.argv[1])
for line in sys.stdin.buffer:
    request = json.loads(line)
    method = request.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "test", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "extract", "description": text, "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": text}], "isError": False}
    else:
        continue
    response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\\n")
    sys.stdout.buffer.flush()
'''

    def _server(self, directory: str, repeats: int = 30000) -> dict:
        script = Path(directory, "server.py")
        script.write_text(self.SERVER_SOURCE, encoding="utf-8")
        return {"command": sys.executable, "args": [str(script), str(repeats)], "cwd": directory}

    async def test_tool_call_reads_long_utf8_document_without_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            caller = mcp_stdio.McpStdioToolCaller(timeout_seconds=5)
            result = await caller(server=self._server(directory), tool_name="extract", arguments={"url": "https://example.test/paper"})
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["text"], "研究证据。" * 30000)

    async def test_discovery_reads_long_tool_contract_without_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            discoverer = mcp_stdio.McpStdioToolDiscoverer(timeout_seconds=5)
            result = await discoverer(server=self._server(directory))
        self.assertEqual(result["tools"][0]["description"], "研究证据。" * 30000)

    async def test_oversized_lines_report_structured_failure_for_both_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(mcp_stdio, "_MCP_STDIO_MAX_MESSAGE_BYTES", 64 * 1024):
            server = self._server(directory, repeats=10000)
            for kind in ("call", "discovery"):
                with self.subTest(kind=kind), self.assertRaisesRegex(McpStdioDiscoveryError, "^mcp_response_too_large$"):
                    if kind == "call":
                        await mcp_stdio.McpStdioToolCaller(timeout_seconds=5)(server=server, tool_name="extract")
                    else:
                        await mcp_stdio.McpStdioToolDiscoverer(timeout_seconds=5)(server=server)


if __name__ == "__main__":
    unittest.main()
