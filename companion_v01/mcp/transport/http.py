"""Existing HTTP server adaptation and stable-loop transport worker."""

from __future__ import annotations

import asyncio
import atexit
import os
import threading
from typing import Any, Mapping

from capcore_adapter_mcp import McpClientError, McpSdkPooledStreamableHttpClient, McpStreamableHttpServerConfig

from companion_v01.mcp.transport.environment import (
    _ENV_PLACEHOLDER_RE,
    _hydrate_env_placeholders,
    _require_resolved_placeholders,
)


def _streamable_http_server_config(
    server: Mapping[str, Any],
    *,
    timeout_seconds: float,
) -> McpStreamableHttpServerConfig:
    url = str(server.get("url") or server.get("endpoint") or "").strip()
    cwd = str(server.get("cwd") or "").strip() or None
    raw_headers = server.get("headers")
    header_values = [str(value or "") for value in raw_headers.values()] if isinstance(raw_headers, Mapping) else []
    env = os.environ.copy()
    _hydrate_env_placeholders(env, args=header_values, cwd=cwd)
    headers = (
        {
            str(key): _ENV_PLACEHOLDER_RE.sub(lambda match: str(env.get(match.group(1)) or match.group(0)), str(value))
            for key, value in raw_headers.items()
        }
        if isinstance(raw_headers, Mapping)
        else {}
    )
    _require_resolved_placeholders([*headers.values()], reason="mcp_credential_missing")
    return McpStreamableHttpServerConfig(
        server_id=str(server.get("serverId") or server.get("server_id") or server.get("id") or "").strip(),
        url=url,
        headers=headers,
        enabled=bool(server.get("enabled", True)),
        timeout_seconds=timeout_seconds,
        discovery_timeout_seconds=timeout_seconds,
    )


class _McpStreamableHttpWorker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: McpSdkPooledStreamableHttpClient | None = None
        self._thread: threading.Thread | None = None
        self._closed = False
        atexit.register(self.close)

    async def call_tool(
        self,
        server: McpStreamableHttpServerConfig,
        tool_name: str,
        arguments: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        self._ensure_started()
        if self._loop is None or self._client is None:
            raise McpClientError("mcp_http_worker_unavailable")
        future = asyncio.run_coroutine_threadsafe(
            self._client.call_tool(server, tool_name, arguments),
            self._loop,
        )
        return await asyncio.wrap_future(future)

    async def aclose(self) -> None:
        loop = self._loop
        client = self._client
        if loop is None or client is None or self._closed:
            return
        future = asyncio.run_coroutine_threadsafe(client.aclose(), loop)
        await asyncio.wrap_future(future)
        self._closed = True
        loop.call_soon_threadsafe(loop.stop)

    def close(self) -> None:
        loop = self._loop
        client = self._client
        if loop is None or client is None or self._closed:
            return
        try:
            future = asyncio.run_coroutine_threadsafe(client.aclose(), loop)
            future.result(timeout=2.0)
        except Exception:
            pass
        self._closed = True
        loop.call_soon_threadsafe(loop.stop)

    def _ensure_started(self) -> None:
        if self._ready.is_set():
            return
        with self._lock:
            if self._ready.is_set():
                return
            if self._closed:
                raise McpClientError("mcp_http_worker_closed")
            self._thread = threading.Thread(
                target=self._run,
                name="akane-mcp-http",
                daemon=True,
            )
            self._thread.start()
        if not self._ready.wait(timeout=3.0):
            raise McpClientError("mcp_http_worker_start_timeout")

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._client = McpSdkPooledStreamableHttpClient()
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.close()
