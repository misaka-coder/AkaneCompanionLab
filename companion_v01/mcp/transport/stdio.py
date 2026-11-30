"""One-shot stdio discovery and calls with the original protocol and process cleanup."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from typing import Any, Mapping

from companion_v01.mcp.contracts import McpStdioDiscoveryError, normalize_mcp_transport
from companion_v01.mcp.transport.environment import _resolve_runtime_env_and_args, _resolve_stdio_command

_MCP_STDIO_MAX_MESSAGE_BYTES = 8 * 1024 * 1024


class McpStdioToolDiscoverer:
    """Minimal MCP stdio client for discovery only.

    This client performs initialize + tools/list and never calls tools. It uses
    newline-delimited JSON-RPC over stdio, matching the common MCP stdio
    transport used by local servers.
    """

    def __init__(self, *, timeout_seconds: float = 8.0, max_pages: int = 4, max_messages: int = 80) -> None:
        self.timeout_seconds = max(1.0, float(timeout_seconds or 8.0))
        self.max_pages = max(1, int(max_pages or 4))
        self.max_messages = max(8, int(max_messages or 80))

    async def __call__(self, *, server: Mapping[str, Any]) -> dict[str, Any]:
        if normalize_mcp_transport(server.get("transport")) != "stdio":
            raise McpStdioDiscoveryError("unsupported_transport")
        command = str(server.get("command") or "").strip()
        if not command:
            raise McpStdioDiscoveryError("missing_command")
        args = [str(item) for item in server.get("args") or [] if str(item or "").strip()]
        cwd = str(server.get("cwd") or "").strip() or None
        raw_env = server.get("env")
        env, args = _resolve_runtime_env_and_args(raw_env=raw_env, args=args, cwd=cwd)

        exe, prefix_args = _resolve_stdio_command(command)
        process = await asyncio.create_subprocess_exec(
            exe,
            *prefix_args,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            limit=_MCP_STDIO_MAX_MESSAGE_BYTES,
        )
        try:
            return await asyncio.wait_for(self._discover(process), timeout=self.timeout_seconds)
        except asyncio.TimeoutError as exc:
            stderr_text = await _read_stderr(process)
            raise McpStdioDiscoveryError(f"mcp_discovery_timeout{': ' + stderr_text if stderr_text else ''}") from exc
        except McpStdioDiscoveryError as exc:
            stderr_text = await _read_stderr(process)
            if stderr_text and not str(exc).endswith(stderr_text):
                raise McpStdioDiscoveryError(f"{exc}: {stderr_text}") from exc
            raise
        finally:
            await self._stop_process(process)

    async def _discover(self, process: asyncio.subprocess.Process) -> dict[str, Any]:
        await self._send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "akane", "version": "0.1"},
                },
            },
        )
        initialize = await self._read_response(process, 1)
        if initialize.get("error"):
            raise McpStdioDiscoveryError("mcp_initialize_failed")

        await self._send(
            process,
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            },
        )

        tools: list[dict[str, Any]] = []
        cursor = ""
        for page in range(self.max_pages):
            request_id = page + 2
            params = {"cursor": cursor} if cursor else {}
            await self._send(
                process,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/list",
                    "params": params,
                },
            )
            response = await self._read_response(process, request_id)
            if response.get("error"):
                raise McpStdioDiscoveryError("mcp_tools_list_failed")
            result = response.get("result") if isinstance(response.get("result"), Mapping) else {}
            page_tools = result.get("tools") if isinstance(result.get("tools"), list) else []
            tools.extend(item for item in page_tools if isinstance(item, Mapping))
            cursor = str(result.get("nextCursor") or result.get("next_cursor") or "").strip()
            if not cursor:
                break
        return {"tools": tools}

    async def _send(self, process: asyncio.subprocess.Process, message: Mapping[str, Any]) -> None:
        if process.stdin is None:
            raise McpStdioDiscoveryError("mcp_stdin_unavailable")
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        process.stdin.write(data)
        await process.stdin.drain()

    async def _read_response(self, process: asyncio.subprocess.Process, response_id: int) -> dict[str, Any]:
        if process.stdout is None:
            raise McpStdioDiscoveryError("mcp_stdout_unavailable")
        for _ in range(self.max_messages):
            try:
                line = await process.stdout.readline()
            except ValueError as exc:
                raise McpStdioDiscoveryError("mcp_response_too_large") from exc
            if len(line) > _MCP_STDIO_MAX_MESSAGE_BYTES:
                raise McpStdioDiscoveryError("mcp_response_too_large")
            if not line:
                raise McpStdioDiscoveryError("mcp_stdout_closed")
            try:
                message = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") == response_id:
                return message
        raise McpStdioDiscoveryError("mcp_response_not_found")

    async def _stop_process(self, process: asyncio.subprocess.Process) -> None:
        await _stop_stdio_process(process)


class McpStdioToolCaller:
    """Minimal MCP stdio client for one bounded tools/call request."""

    def __init__(self, *, timeout_seconds: float = 20.0, max_messages: int = 120) -> None:
        self.timeout_seconds = max(2.0, float(timeout_seconds or 20.0))
        self.max_messages = max(8, int(max_messages or 120))

    async def __call__(
        self,
        *,
        server: Mapping[str, Any],
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if normalize_mcp_transport(server.get("transport")) != "stdio":
            raise McpStdioDiscoveryError("unsupported_transport")
        command = str(server.get("command") or "").strip()
        if not command:
            raise McpStdioDiscoveryError("missing_command")
        tool_name = str(tool_name or "").strip()
        if not tool_name:
            raise McpStdioDiscoveryError("missing_tool_name")

        args = [str(item) for item in server.get("args") or [] if str(item or "").strip()]
        cwd = str(server.get("cwd") or "").strip() or None
        raw_env = server.get("env")
        env, args = _resolve_runtime_env_and_args(raw_env=raw_env, args=args, cwd=cwd)

        exe, prefix_args = _resolve_stdio_command(command)
        process = await asyncio.create_subprocess_exec(
            exe,
            *prefix_args,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            limit=_MCP_STDIO_MAX_MESSAGE_BYTES,
        )
        try:
            return await asyncio.wait_for(
                self._call_tool(process, tool_name=tool_name, arguments=arguments or {}),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise McpStdioDiscoveryError("mcp_tool_call_timeout") from exc
        finally:
            await self._stop_process(process)

    async def _call_tool(
        self,
        process: asyncio.subprocess.Process,
        *,
        tool_name: str,
        arguments: Mapping[str, Any],
    ) -> dict[str, Any]:
        await self._send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "akane", "version": "0.1"},
                },
            },
        )
        initialize = await self._read_response(process, 1)
        if initialize.get("error"):
            raise McpStdioDiscoveryError("mcp_initialize_failed")

        await self._send(
            process,
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            },
        )
        await self._send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": dict(arguments or {}),
                },
            },
        )
        response = await self._read_response(process, 2)
        if response.get("error"):
            raise McpStdioDiscoveryError("mcp_tool_call_failed")
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    async def _send(self, process: asyncio.subprocess.Process, message: Mapping[str, Any]) -> None:
        if process.stdin is None:
            raise McpStdioDiscoveryError("mcp_stdin_unavailable")
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        process.stdin.write(data)
        await process.stdin.drain()

    async def _read_response(self, process: asyncio.subprocess.Process, response_id: int) -> dict[str, Any]:
        if process.stdout is None:
            raise McpStdioDiscoveryError("mcp_stdout_unavailable")
        for _ in range(self.max_messages):
            try:
                line = await process.stdout.readline()
            except ValueError as exc:
                raise McpStdioDiscoveryError("mcp_response_too_large") from exc
            if len(line) > _MCP_STDIO_MAX_MESSAGE_BYTES:
                raise McpStdioDiscoveryError("mcp_response_too_large")
            if not line:
                raise McpStdioDiscoveryError("mcp_stdout_closed")
            try:
                message = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") == response_id:
                return message
        raise McpStdioDiscoveryError("mcp_response_not_found")

    async def _stop_process(self, process: asyncio.subprocess.Process) -> None:
        await _stop_stdio_process(process)


async def _read_stderr(process: asyncio.subprocess.Process, *, max_bytes: int = 2048) -> str:
    """Read whatever stderr the process has already written, non-blocking."""
    if process.stderr is None:
        return ""
    try:
        raw = await asyncio.wait_for(process.stderr.read(max_bytes), timeout=0.5)
        return raw.decode("utf-8", errors="replace").strip()
    except Exception:
        return ""


async def _stop_stdio_process(process: asyncio.subprocess.Process) -> None:
    if process.stdin is not None:
        try:
            process.stdin.close()
            await process.stdin.wait_closed()
        except Exception:
            pass
    if process.returncode is None:
        await _terminate_stdio_process_tree(process)
    try:
        await asyncio.wait_for(process.communicate(), timeout=1.0)
        return
    except Exception:
        pass
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(process.communicate(), timeout=1.0)
    except Exception:
        pass
    finally:
        transport = getattr(process, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        await asyncio.sleep(0)


async def _terminate_stdio_process_tree(process: asyncio.subprocess.Process) -> None:
    if sys.platform != "win32":
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        return
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/PID",
            str(process.pid),
            "/T",
            "/F",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        await asyncio.wait_for(killer.communicate(), timeout=2.0)
    except Exception:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
