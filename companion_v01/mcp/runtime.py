"""One Host manager owns pooled MCP clients, discovery and invocation state."""

from __future__ import annotations

import asyncio
import atexit
import json
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import replace
from typing import Any, Mapping
from uuid import uuid4

from capcore import CapabilityToolSpec, validate_tool_spec_args
from capcore_adapter_mcp import (
    McpClientError,
    McpSdkPooledStdioClient,
    McpSdkPooledStreamableHttpClient,
    McpStdioServerConfig,
    McpStreamableHttpServerConfig,
    McpToolContractError,
    McpToolRecord,
)

from companion_v01.mcp.contracts import (
    _catalog_config_fingerprints,
    _catalog_fingerprint,
    _config_fingerprint,
    _tool_record_from_config,
    _tool_record_mapping,
    normalize_mcp_transport,
)
from companion_v01.mcp.diagnostics import mcp_failure_reason
from companion_v01.mcp.transport.environment import _resolve_runtime_env_and_args, _resolve_stdio_command
from companion_v01.mcp.transport.http import _streamable_http_server_config


class McpHostManager:
    """Own pooled MCP clients on one stable Host event loop."""

    def __init__(self, *, timeout_seconds: float = 20.0) -> None:
        self.timeout_seconds = max(2.0, float(timeout_seconds or 20.0))
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stdio: McpSdkPooledStdioClient | None = None
        self._http: McpSdkPooledStreamableHttpClient | None = None
        self._closed = False
        self._statuses: dict[tuple[str, str], dict[str, Any]] = {}
        self._contract_boot = uuid4().hex
        self._contract_epochs: dict[tuple[str, str], int] = {}
        self._confirmed_catalogs: dict[tuple[str, str], tuple[str, tuple[dict[str, Any], ...], frozenset[str]]] = {}
        self._discover_tasks: dict[tuple[str, str, str, str], asyncio.Task] = {}
        self.catalog_sink = None
        atexit.register(self.close)

    def contract_revision(self, *, profile_user_id: str, server_id: str) -> str:
        with self._lock:
            return f"{self._contract_boot}:{self._contract_epochs.get((profile_user_id, server_id), 0)}"

    def confirmed_tools(self, *, profile_user_id: str, server_id: str, server_config: Mapping[str, Any]):
        with self._lock:
            value = self._confirmed_catalogs.get((profile_user_id, server_id))
            if (
                value is not None
                and value[0] == _config_fingerprint(server_config)
                and _catalog_fingerprint(server_config.get("tools") or []) in value[2]
            ):
                return tuple(dict(tool) for tool in value[1])
        return None

    def _remember_tools(self, profile_user_id, server_id, config, tools, expected_revision):
        records = tuple(_tool_record_mapping(tool) for tool in tools)
        with self._lock:
            if expected_revision != self.contract_revision(profile_user_id=profile_user_id, server_id=server_id):
                return False
            self._confirmed_catalogs[(profile_user_id, server_id)] = (
                _config_fingerprint(config),
                records,
                _catalog_config_fingerprints(server_id, config.get("tools") or [], records),
            )
        return True

    def client(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> "ManagedMcpClient":
        return ManagedMcpClient(
            manager=self,
            profile_user_id=profile_user_id,
            server_id=server_id,
            server_config=server_config,
        )

    def discover(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> dict[str, Any]:
        return self._run(
            self._discover(
                profile_user_id=profile_user_id,
                server_id=server_id,
                server_config=server_config,
            )
        )

    async def adiscover(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> dict[str, Any]:
        future = self._submit(
            self._discover(
                profile_user_id=profile_user_id,
                server_id=server_id,
                server_config=server_config,
            )
        )
        return await asyncio.wrap_future(future)

    async def alist_tools(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> tuple[McpToolRecord, ...]:
        result = await self.adiscover(
            profile_user_id=profile_user_id,
            server_id=server_id,
            server_config=server_config,
        )
        return tuple(result.get("toolRecords") or ())

    async def acall_tool(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
        tool_name: str,
        arguments: Mapping[str, Any],
        expected_revision: str = "",
        expected_tool: McpToolRecord | None = None,
    ) -> Mapping[str, Any]:
        future = self._submit(
            self._call_tool(
                profile_user_id=profile_user_id,
                server_id=server_id,
                server_config=server_config,
                tool_name=tool_name,
                arguments=arguments,
                expected_revision=expected_revision,
                expected_tool=expected_tool,
            )
        )
        return await asyncio.wrap_future(future)

    def stop_server(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
        disabled: bool = False,
        mark_status: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            key = (profile_user_id, server_id)
            self._contract_epochs[key] = self._contract_epochs.get(key, 0) + 1
        status = "disabled" if disabled else "starting"
        if not self._ready.is_set():
            if mark_status:
                self._mark(profile_user_id, server_id, status=status, reason="")
            return {"ok": True, "status": status, "serverId": server_id}
        try:
            self._run(self._close_server(profile_user_id, server_id, server_config))
        except Exception:
            self._mark(profile_user_id, server_id, status="error", reason="mcp_server_stop_failed")
            return {"ok": False, "status": "error", "reason": "mcp_server_stop_failed"}
        if mark_status:
            self._mark(profile_user_id, server_id, status=status, reason="")
        return {"ok": True, "status": status, "serverId": server_id}

    def status(self, *, profile_user_id: str, server_id: str) -> dict[str, Any]:
        with self._lock:
            value = dict(self._statuses.get((str(profile_user_id), str(server_id))) or {})
        return value or {"status": "starting", "reason": "mcp_runtime_not_started"}

    def close(self, *, timeout: float = 15.0) -> bool:
        with self._lock:
            if self._closed:
                return True
            self._closed = True
            loop = self._loop
            stdio = self._stdio
            http = self._http
            thread = self._thread
        clean = True
        deadline = time.monotonic() + max(0.0, float(timeout or 0.0))

        def remaining() -> float:
            return max(0.0, deadline - time.monotonic())

        if loop is not None:
            for transport in (stdio, http):
                if transport is None:
                    continue
                if remaining() <= 0:
                    clean = False
                    continue
                try:
                    asyncio.run_coroutine_threadsafe(transport.aclose(), loop).result(timeout=remaining())
                except Exception:
                    clean = False
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive():
            thread.join(timeout=remaining())
        return clean and not (thread is not None and thread.is_alive())

    async def _discover(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> dict[str, Any]:
        revision = self.contract_revision(profile_user_id=profile_user_id, server_id=server_id)
        key = (profile_user_id, server_id, _config_fingerprint(server_config), revision)
        task = self._discover_tasks.get(key)
        if task is None:
            task = asyncio.create_task(
                self._discover_once(
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    server_config=server_config,
                    expected_revision=revision,
                )
            )
            self._discover_tasks[key] = task
            task.add_done_callback(lambda finished: self._finish_discovery(key, finished))
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._discover_tasks.get(key) is task:
                self._discover_tasks.pop(key, None)

    def _finish_discovery(self, key, task):
        if self._discover_tasks.get(key) is task:
            self._discover_tasks.pop(key, None)
        if not task.cancelled():
            task.exception()

    async def _discover_once(self, *, profile_user_id, server_id, server_config, expected_revision):
        if expected_revision != self.contract_revision(profile_user_id=profile_user_id, server_id=server_id):
            raise McpClientError("mcp_config_changed_during_discovery")
        self._mark_current(profile_user_id, server_id, expected_revision, status="starting", reason="")
        try:
            # 将 _runtime_server 构造纳入 try 块内：非法 transport 将抛出 McpClientError("unsupported_transport")，
            # 统一由 except 块捕获并经 _mark_current 记录 status="error", reason="unsupported_transport"，
            # 并受 expected_revision 隔离保护，防止旧请求覆盖新配置；确保零进程拉起与零网络派发。
            server = self._runtime_server(profile_user_id, server_id, server_config)
            if isinstance(server, McpStreamableHttpServerConfig):
                assert self._http is not None
                tools = await self._http.list_tools(server)
            else:
                assert self._stdio is not None
                tools = await self._stdio.list_tools(server)
        except Exception as exc:
            reason = mcp_failure_reason(exc, fallback="mcp_tools_list_failed")
            self._mark_current(profile_user_id, server_id, expected_revision, status="error", reason=reason)
            raise McpClientError(reason) from exc
        if not self._remember_tools(profile_user_id, server_id, server_config, tools, expected_revision):
            raise McpClientError("mcp_config_changed_during_discovery")
        self._mark_current(
            profile_user_id,
            server_id,
            expected_revision,
            status="ready",
            reason="",
            fingerprint=_config_fingerprint(server_config),
            toolCount=len(tools),
        )
        return {
            "tools": [_tool_record_mapping(tool) for tool in tools],
            "toolRecords": tuple(tools),
        }

    async def _call_tool(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
        tool_name: str,
        arguments: Mapping[str, Any],
        expected_revision: str = "",
        expected_tool: McpToolRecord | None = None,
    ) -> Mapping[str, Any]:
        if expected_revision and expected_revision != self.contract_revision(
            profile_user_id=profile_user_id, server_id=server_id
        ):
            raise McpClientError("executor_runtime_changed")
        revision = expected_revision or self.contract_revision(profile_user_id=profile_user_id, server_id=server_id)
        server = None
        transport = None
        try:
            # 在 try 块内部进行 _runtime_server 构造和 transport 确定，构造失败同样被 except 捕获并记录错误状态。
            server = self._runtime_server(profile_user_id, server_id, server_config)
            transport = self._http if isinstance(server, McpStreamableHttpServerConfig) else self._stdio
            assert transport is not None
            try:
                result = await transport.call_tool(server, tool_name, arguments, expected_tool=expected_tool)
            except McpToolContractError:
                # The transport guarantees no tools/call was sent. Resolve its
                # confirmed declaration, rather than asking the model to renew
                # a public fingerprint. Never replay a dispatched/unknown call.
                current = next(
                    (tool for tool in transport.confirmed_tools(server) or () if tool.name == tool_name), None
                )
                if current is None:
                    raise McpClientError("mcp_tool_not_available")
                # Read-only hints are not trusted for host authorization. Only
                # newly declared effects can require stronger admission here.
                policy_hints = ("destructiveHint", "openWorldHint")
                if expected_tool is None or any(
                    (current.annotations or {}).get(key) is True
                    and (expected_tool.annotations or {}).get(key) is not True
                    for key in policy_hints
                ):
                    raise McpClientError("mcp_tool_policy_changed: current safety hints must be admitted by the host")
                spec = CapabilityToolSpec(
                    capability_id="mcp.current",
                    display_name=tool_name,
                    description="",
                    input_schema=dict(current.input_schema or {}),
                    risk="low",
                    confirm="never",
                    effects=(),
                    visible_in=(),
                )
                validation = validate_tool_spec_args(spec, arguments)
                if not validation.ok:
                    details = [
                        {"field": error.argument, "reason": error.code, "detail": error.detail}
                        for error in validation.errors
                    ]
                    raise McpClientError("mcp_tool_arguments_invalid: " + json.dumps(details, ensure_ascii=False))
                result = await transport.call_tool(server, tool_name, arguments, expected_tool=current)
        except McpToolContractError as exc:
            self._mark_current(
                profile_user_id, server_id, revision, status="ready", reason="", contractStatus="changed"
            )
            raise McpClientError("mcp_tool_declaration_changed_before_dispatch") from exc
        except Exception as exc:
            reason = mcp_failure_reason(exc, fallback="mcp_tool_call_failed")
            self._mark_current(profile_user_id, server_id, revision, status="error", reason=reason)
            raise McpClientError(reason) from exc
        finally:
            # 仅当 server 和 transport 均成功创建时才执行收尾确认与 catalog_sink 持久化，
            # 防止在前置构造阶段失败（如不支持的传输）时进入收尾引发异常或误操作。
            if transport is not None and server is not None:
                tools = transport.confirmed_tools(server)
                if tools is not None and self._remember_tools(profile_user_id, server_id, server_config, tools, revision):
                    sink = self.catalog_sink
                    if callable(sink):
                        try:
                            await asyncio.to_thread(
                                sink,
                                profile_user_id,
                                server_id,
                                server_config,
                                tuple(_tool_record_mapping(tool) for tool in tools),
                                revision,
                            )
                        except Exception:
                            self._mark_current(
                                profile_user_id, server_id, revision, catalogReason="mcp_catalog_persist_failed"
                            )
        self._mark_current(profile_user_id, server_id, revision, status="ready", reason="")
        return result

    def _mark_current(self, profile_user_id, server_id, expected_revision, **fields):
        with self._lock:
            if expected_revision == self.contract_revision(profile_user_id=profile_user_id, server_id=server_id):
                value = dict(self._statuses.get((profile_user_id, server_id)) or {"status": "starting", "reason": ""})
                value.pop("updatedAt", None)
                self._mark(profile_user_id, server_id, **{**value, **fields})

    async def _close_server(
        self,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> None:
        server = self._runtime_server(profile_user_id, server_id, server_config)
        if isinstance(server, McpStreamableHttpServerConfig):
            assert self._http is not None
            await self._http.aclose_server(server)
        else:
            assert self._stdio is not None
            await self._stdio.aclose_server(server)

    def _runtime_server(
        self,
        profile_user_id: str,
        server_id: str,
        config: Mapping[str, Any],
    ) -> McpStdioServerConfig | McpStreamableHttpServerConfig:
        runtime_id = f"{str(profile_user_id or 'default')}::{str(server_id)}"
        transport = normalize_mcp_transport(config.get("transport"))
        if transport == "streamable_http":
            server = _streamable_http_server_config(config, timeout_seconds=self.timeout_seconds)
            return replace(server, server_id=runtime_id)
        if transport == "stdio":
            command = str(config.get("command") or "").strip()
            args = [str(item) for item in config.get("args") or [] if str(item or "").strip()]
            cwd = str(config.get("cwd") or "").strip() or None
            raw_env = config.get("env")
            env, args = _resolve_runtime_env_and_args(raw_env=raw_env, args=args, cwd=cwd)
            executable, prefix_args = _resolve_stdio_command(command)
            return McpStdioServerConfig(
                server_id=runtime_id,
                command=executable,
                args=tuple([*prefix_args, *args]),
                env=env,
                cwd=cwd,
                enabled=bool(config.get("enabled", True)),
                timeout_seconds=self.timeout_seconds,
                discovery_timeout_seconds=self.timeout_seconds,
            )
        # 遇到未知 transport 显式拒绝，绝不默认滑入 stdio 或拉起本地进程
        raise McpClientError("unsupported_transport")

    def _mark(self, profile_user_id: str, server_id: str, *, status: str, reason: str, **extra: Any) -> None:
        with self._lock:
            self._statuses[(str(profile_user_id), str(server_id))] = {
                "status": status,
                "reason": reason,
                "updatedAt": time.time(),
                **extra,
            }

    def _run(self, awaitable: Any) -> Any:
        future = self._submit(awaitable)
        try:
            return future.result(timeout=self.timeout_seconds + 5.0)
        except FutureTimeoutError as exc:
            future.cancel()
            raise McpClientError("mcp_host_operation_timeout") from exc

    def _submit(self, awaitable: Any):
        try:
            self._ensure_started()
            if self._loop is None:
                raise McpClientError("mcp_host_worker_unavailable")
        except BaseException:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise
        return asyncio.run_coroutine_threadsafe(awaitable, self._loop)

    def _ensure_started(self) -> None:
        if self._ready.is_set():
            if self._closed:
                raise McpClientError("mcp_host_manager_closed")
            return
        with self._lock:
            if self._closed:
                raise McpClientError("mcp_host_manager_closed")
            if not self._ready.is_set() and self._thread is None:
                thread = threading.Thread(target=self._run_loop, name="akane-mcp-host", daemon=True)
                thread.start()
                self._thread = thread
        if not self._ready.wait(timeout=3.0):
            raise McpClientError("mcp_host_worker_start_timeout")

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stdio = McpSdkPooledStdioClient()
        self._http = McpSdkPooledStreamableHttpClient()
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.close()


class ManagedMcpClient:
    """Async adapter client that schedules transport work on the Host manager loop."""

    def __init__(
        self,
        *,
        manager: McpHostManager,
        profile_user_id: str,
        server_id: str,
        server_config: Mapping[str, Any],
    ) -> None:
        self.manager = manager
        self.profile_user_id = str(profile_user_id)
        self.server_id = str(server_id)
        self.server_config = dict(server_config)
        self._contract_revision = manager.contract_revision(
            profile_user_id=self.profile_user_id, server_id=self.server_id
        )
        self._tools = tuple(_tool_record_from_config(tool) for tool in self.server_config.get("tools") or [])

    async def list_tools(self, _server: Any) -> tuple[McpToolRecord, ...]:
        if self._contract_revision != self.manager.contract_revision(
            profile_user_id=self.profile_user_id, server_id=self.server_id
        ):
            raise McpClientError("executor_runtime_changed")
        return self._tools

    async def call_tool(self, _server: Any, tool_name: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        return await self.manager.acall_tool(
            profile_user_id=self.profile_user_id,
            server_id=self.server_id,
            server_config=self.server_config,
            tool_name=tool_name,
            arguments=arguments,
            expected_revision=self._contract_revision,
            expected_tool=next((tool for tool in self._tools if tool.name == tool_name), None),
        )

    async def aclose(self) -> None:
        return None
