"""Build tool adapters for existing plugin, MCP and Python capability sources."""

from __future__ import annotations
import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import MappingProxyType
from typing import Any
from companion_v01.channels.protocol import ClientProtocolContext

from companion_v01.capabilities.configuration.definitions import APPROVAL_MODE_DISABLED
from companion_v01.capabilities.configuration.approval_policy import approval_mode_for_capability
from companion_v01.capabilities.configuration.mcp import get_effective_mcp_server_configs
from companion_v01.capabilities.configuration.storage import load_capability_config
from companion_v01.mcp.contracts import is_mcp_entrypoint_configured, is_supported_mcp_transport
from ..protocol.schema import NATIVE_TOOL_CAPABILITY_ID_FIELD, build_openai_native_tool_specs



logger = logging.getLogger("akane.tool_rounds")
local_logger = logging.getLogger("akane.local_timing")
SLOW_LOCAL_MS = 150.0


def _measure(section: str, call):
    started = time.perf_counter()
    try:
        return call()
    finally:
        elapsed = (time.perf_counter() - started) * 1000
        if elapsed >= SLOW_LOCAL_MS:
            local_logger.info("local_slow section=tool_handlers:%s ms=%.1f", section, elapsed)


def build_adapter_tool_handlers(
    engine: Any,
    *,
    profile_user_id: str = "",
    client_context: ClientProtocolContext | None = None,
    refresh_mcp_tools: bool = False,
    mcp_server_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    handlers: dict[str, Any] = {}
    handlers.update(_measure(
        "plugin", lambda: build_plugin_capability_tool_handlers(engine, client_context=client_context)
    ))
    handlers.update(_measure(
        "mcp",
        lambda: build_mcp_adapter_tool_handlers(
            engine,
            profile_user_id=profile_user_id,
            client_context=client_context,
            refresh_mcp_tools=refresh_mcp_tools,
            mcp_server_ids=mcp_server_ids,
        ),
    ))
    handlers.update(_measure(
        "python",
        lambda: build_python_adapter_tool_handlers(
            engine,
            profile_user_id=profile_user_id,
            client_context=client_context,
        ),
    ))
    return handlers

def build_plugin_capability_tool_handlers(
    engine: Any,
    *,
    client_context: ClientProtocolContext | None = None,
) -> dict[str, Any]:
    source = getattr(engine, "plugin_capability_source", None)
    builder = getattr(source, "build_tool_handlers", None)
    if not callable(builder):
        return {}
    try:
        raw_handlers = builder(client_context=client_context)
    except Exception as exc:
        logger.warning("plugin capability bridge unavailable: reason=%s", type(exc).__name__)
        return {}
    if not isinstance(raw_handlers, dict):
        try:
            raw_handlers = dict(raw_handlers or {})
        except Exception:
            logger.warning("plugin capability bridge returned invalid handler mapping")
            return {}
    handlers: dict[str, Any] = {}
    for raw_name, handler in raw_handlers.items():
        name = str(raw_name or "").strip()
        if not name or handler is None or str(getattr(handler, "tool_type", "") or "").strip() != name:
            continue
        handlers[name] = handler
    return handlers

def build_mcp_adapter_tool_handlers(
    engine: Any,
    *,
    profile_user_id: str = "",
    client_context: ClientProtocolContext | None = None,
    refresh_mcp_tools: bool = False,
    mcp_server_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    from companion_v01.capabilities.adapters.mcp import McpStdioCapabilityAdapter
    from ..handlers.adapters import AdapterCapabilityToolHandler

    if mcp_server_ids == frozenset():
        return {}
    if not str(profile_user_id or "").strip():
        return {}
    config_base_dir = getattr(engine, "capability_config_base_dir", None)
    approval_store_getter = getattr(engine, "_get_approval_store", None)
    approval_store = (
        approval_store_getter()
        if callable(approval_store_getter)
        else getattr(engine, "approval_store", None)
    )
    if config_base_dir is None:
        return {}
    try:
        config_payload = load_capability_config(
            base_dir=config_base_dir,
            profile_user_id=profile_user_id,
        )
    except Exception:
        return {}
    if (
        approval_mode_for_capability(
            config_payload.get("approvalPolicy"),
            "mcp.family",
        )
        == APPROVAL_MODE_DISABLED
    ):
        return {}
    servers = get_effective_mcp_server_configs(
        base_dir=config_base_dir,
        profile_user_id=profile_user_id,
        profile_config=config_payload,
    )
    raw_cache = getattr(engine, "_mcp_capability_adapter_cache", None)
    adapter_cache: dict[tuple[str, str, str], Any] = raw_cache if isinstance(raw_cache, dict) else {}
    handlers: dict[str, Any] = {}
    adapters = []
    for server_id, server_config in sorted(servers.items(), key=lambda item: str(item[0])):
        if mcp_server_ids is not None and str(server_id) not in mcp_server_ids:
            continue
        if not isinstance(server_config, dict) or not bool(server_config.get("enabled")):
            continue
        if not is_supported_mcp_transport(server_config.get("transport")):
            continue
        if not is_mcp_entrypoint_configured(server_config):
            continue
        tools = [tool for tool in server_config.get("tools") or [] if isinstance(tool, dict)]
        manager = getattr(engine, "mcp_host_manager", None)
        metadata_reader = getattr(manager, "confirmed_tools", None)
        if callable(metadata_reader):
            confirmed = metadata_reader(profile_user_id=str(profile_user_id), server_id=str(server_id), server_config=server_config)
            if confirmed is not None:
                overrides = {str(tool.get("name") or ""): tool for tool in tools}
                tools = [{**tool, **{key: overrides.get(str(tool.get("name") or ""), {})[key]
                         for key in ("risk", "confirm", "effects", "modelVisible", "promptExposed")
                         if key in overrides.get(str(tool.get("name") or ""), {})}} for tool in confirmed]
        prompt_tools = sorted(
            # Previously promptExposed described native-schema injection, and
            # load/invoke already allowed these enabled server tools. Present
            # the same eligible set to the shared directory; residency is now
            # selected separately. Explicit modelVisible=False is restrictive.
            ({**tool, "promptExposed": True} for tool in tools if tool.get("modelVisible") is not False),
            key=lambda tool: str(tool.get("name") or ""),
        )
        adapter_config = {**server_config, "serverId": str(server_id), "tools": tools}
        revision_reader = getattr(manager, "contract_revision", None)
        runtime_revision = revision_reader(profile_user_id=str(profile_user_id), server_id=str(server_id)) if callable(revision_reader) else ""
        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "adapter": adapter_config,
                    "runtime_revision": runtime_revision,
                    "toolNames": [str(tool.get("name") or "") for tool in prompt_tools],
                },
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        cache_key = (str(profile_user_id), str(server_id), fingerprint)
        adapter = adapter_cache.get(cache_key)
        if adapter is None:
            managed_client = None
            liveness_probe = getattr(engine, "mcp_liveness_probe", None)
            if manager is not None:
                managed_client = manager.client(
                    profile_user_id=str(profile_user_id),
                    server_id=str(server_id),
                    server_config=adapter_config,
                )

                def liveness_probe(*, server: Any, _manager=manager, _profile=str(profile_user_id), _server_id=str(server_id)):
                    return _manager.discover(
                        profile_user_id=_profile,
                        server_id=_server_id,
                        server_config=server,
                    )

            adapter = McpStdioCapabilityAdapter(
                provider_id=f"provider.mcp.{server_id}",
                server_id=str(server_id),
                server_config=adapter_config,
                tool_configs=tuple(prompt_tools),
                client=managed_client,
                liveness_probe=liveness_probe,
                contract_revision=runtime_revision,
                current_revision=(lambda _reader=revision_reader, _profile=str(profile_user_id), _server=str(server_id):
                    _reader(profile_user_id=_profile, server_id=_server)) if callable(revision_reader) else None,
            )
            if len(adapter_cache) >= 64:
                adapter_cache.clear()
            adapter_cache[cache_key] = adapter
        adapters.append(adapter)
    # Independent providers need not serialize initialize/tools-list waits.
    # Collect in configuration order so parallel discovery never changes the
    # published schema order (and therefore the provider's prompt cache).
    if len(adapters) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(adapters)), thread_name_prefix="mcp-discovery") as pool:
            futures = [pool.submit(adapter.current_tool_configs, refresh=refresh_mcp_tools) for adapter in adapters]
            definitions = [future.result() for future in futures]
    else:
        definitions = [adapter.current_tool_configs(refresh=refresh_mcp_tools) for adapter in adapters]
    for adapter, tools in zip(adapters, definitions):
        for tool in tools:
            descriptor = adapter.descriptor_for_tool(tool)
            if descriptor.id and descriptor.prompt_exposed:
                handler = AdapterCapabilityToolHandler(
                    capability_id=descriptor.id,
                    adapter=adapter,
                    descriptor=descriptor,
                    config_base_dir=config_base_dir,
                    approval_store=approval_store,
                )
                # Include declared metadata/semantic revisions even when the
                # input JSON Schema and accepted argument values are identical.
                from .contracts import digest
                handler.contract_revision = digest({key: tool.get(key) for key in
                    ("name", "description", "inputSchema", "outputSchema", "annotations")})
                handlers[descriptor.id] = handler
    try:
        setattr(engine, "_mcp_capability_adapter_cache", adapter_cache)
    except Exception:
        pass
    return handlers

def resolve_unloaded_mcp_native_aliases(
    engine: Any, *, model_tool_names, profile_user_id, client_context,
    domain_profile_id, capability_selection,
):
    """Historical aliases identify targets without adding native declarations."""
    del engine, profile_user_id, client_context, domain_profile_id
    if capability_selection is None:
        return {}, capability_selection
    from .contracts import ContractBoundHandler
    catalog = getattr(capability_selection, "capability_catalog", None)
    if catalog is None:
        return {}, capability_selection
    requested = set(model_tool_names)
    current = catalog.current()
    candidates = {name: current.handler(name) for name in current.capability_ids
                  if getattr(getattr(current.handler(name), "adapter", None), "server_id", None)}
    aliases = {}
    resolved = dict(capability_selection.resolved_handlers)
    for native in build_openai_native_tool_specs(candidates):
        model_name = native.get("function", {}).get("name")
        target = native.get(NATIVE_TOOL_CAPABILITY_ID_FIELD)
        if model_name not in requested or target not in candidates:
            continue
        aliases[model_name] = target
        if target not in capability_selection.schema_tool_names:
            snapshot = current.snapshot(target)
            resolved[target] = ContractBoundHandler(candidates[target], snapshot,
                current_handler=catalog.current_handler, native_declared=False)
    return aliases, replace(capability_selection, resolved_handlers=MappingProxyType(resolved),
        tool_names=tuple(dict.fromkeys((*capability_selection.tool_names, *aliases.values()))))

def build_python_adapter_tool_handlers(
    engine: Any,
    *,
    profile_user_id: str = "",
    client_context: ClientProtocolContext | None = None,
) -> dict[str, Any]:
    del client_context

    from companion_v01.capabilities.adapters.python import AkanePythonCapabilityAdapter
    from ..handlers.adapters import AdapterCapabilityToolHandler

    if not str(profile_user_id or "").strip():
        return {}
    config_base_dir = getattr(engine, "capability_config_base_dir", None)
    if config_base_dir is None:
        return {}
    adapter = AkanePythonCapabilityAdapter()
    approval_store_getter = getattr(engine, "_get_approval_store", None)
    approval_store = (
        approval_store_getter()
        if callable(approval_store_getter)
        else getattr(engine, "approval_store", None)
    )
    handlers: dict[str, Any] = {}
    for descriptor in adapter.list_capabilities_sync():
        if descriptor.id and descriptor.prompt_exposed:
            handlers[descriptor.id] = AdapterCapabilityToolHandler(
                capability_id=descriptor.id,
                adapter=adapter,
                descriptor=descriptor,
                config_base_dir=config_base_dir,
                approval_store=approval_store,
            )
    return handlers
