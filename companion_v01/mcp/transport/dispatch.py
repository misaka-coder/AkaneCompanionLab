"""Select the existing MCP discovery and call transport."""

from __future__ import annotations

from typing import Any, Mapping

from capcore_adapter_mcp import McpClientError, McpSdkStreamableHttpClient

from companion_v01.mcp.contracts import McpStdioDiscoveryError, _tool_record_mapping, normalize_mcp_transport
from companion_v01.mcp.transport.http import _McpStreamableHttpWorker, _streamable_http_server_config
from companion_v01.mcp.transport.stdio import McpStdioToolCaller, McpStdioToolDiscoverer


class McpToolDiscoverer:
    """Transport-neutral MCP discovery facade.

    Stdio remains on the existing compatibility path. Streamable HTTP delegates
    protocol and lifecycle handling to capcore-adapter-mcp's official-SDK
    client, so Akane only owns config hydration and product-facing errors.
    """

    def __init__(self, *, timeout_seconds: float = 8.0, max_pages: int = 4, max_messages: int = 80) -> None:
        self.timeout_seconds = max(1.0, float(timeout_seconds or 8.0))
        self._stdio = McpStdioToolDiscoverer(
            timeout_seconds=self.timeout_seconds,
            max_pages=max_pages,
            max_messages=max_messages,
        )
        self._streamable_http = McpSdkStreamableHttpClient()

    async def __call__(self, *, server: Mapping[str, Any]) -> dict[str, Any]:
        transport = normalize_mcp_transport(server.get("transport"))
        if transport == "stdio":
            return await self._stdio(server=server)
        if transport == "streamable_http":
            config = _streamable_http_server_config(server, timeout_seconds=self.timeout_seconds)
            try:
                tools = await self._streamable_http.list_tools(config)
            except McpClientError as exc:
                raise McpStdioDiscoveryError(str(exc) or "mcp_tools_list_failed") from exc
            return {"tools": [_tool_record_mapping(tool) for tool in tools]}
        raise McpStdioDiscoveryError("unsupported_transport")


class McpToolCaller:
    """Transport-neutral one-call MCP facade backed by package transports."""

    def __init__(self, *, timeout_seconds: float = 20.0, max_messages: int = 120) -> None:
        self.timeout_seconds = max(2.0, float(timeout_seconds or 20.0))
        self._stdio = McpStdioToolCaller(
            timeout_seconds=self.timeout_seconds,
            max_messages=max_messages,
        )
        self._streamable_http = McpSdkStreamableHttpClient()
        self._streamable_http_worker = _McpStreamableHttpWorker()

    async def __call__(
        self,
        *,
        server: Mapping[str, Any],
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        transport = normalize_mcp_transport(server.get("transport"))
        if transport == "stdio":
            return await self._stdio(server=server, tool_name=tool_name, arguments=arguments)
        if transport == "streamable_http":
            config = _streamable_http_server_config(server, timeout_seconds=self.timeout_seconds)
            try:
                if isinstance(self._streamable_http, McpSdkStreamableHttpClient):
                    result = await self._streamable_http_worker.call_tool(
                        config,
                        tool_name,
                        dict(arguments or {}),
                    )
                else:
                    result = await self._streamable_http.call_tool(
                        config,
                        tool_name,
                        dict(arguments or {}),
                    )
            except McpClientError as exc:
                raise McpStdioDiscoveryError(str(exc) or "mcp_tool_call_failed") from exc
            return dict(result)
        raise McpStdioDiscoveryError("unsupported_transport")

    async def aclose(self) -> None:
        await self._streamable_http_worker.aclose()
