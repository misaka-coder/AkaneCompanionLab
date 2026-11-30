"""Project saved provider, workflow and MCP configuration into catalogue entries."""

from __future__ import annotations

from typing import Any, Mapping
from companion_v01.capabilities.configuration.mcp import (
    build_mcp_server_config_entry,
    build_mcp_tool_config_entry,
)
from companion_v01.capabilities.configuration.providers import build_provider_config_entry
from companion_v01.capabilities.configuration.workflows import build_workflow_config_entry
from companion_v01.capabilities.configuration.definitions import (
    CONFIGURABLE_PROVIDER_SPECS,
    CONFIGURABLE_WORKFLOW_SPECS,
)


def _build_configurable_provider_entries(provider_configs: Mapping[str, Any]) -> list[dict[str, Any]]:
    provider_map = provider_configs if isinstance(provider_configs, Mapping) else {}
    return [build_provider_config_entry(spec, provider_map.get(spec.id)) for spec in CONFIGURABLE_PROVIDER_SPECS]


def _build_workflow_entries(
    provider_entries: list[dict[str, Any]],
    workflow_configs: Mapping[str, Any],
) -> list[dict[str, Any]]:
    providers_by_id = {str(entry.get("id") or ""): entry for entry in provider_entries}
    workflow_map = workflow_configs if isinstance(workflow_configs, Mapping) else {}
    return [
        build_workflow_config_entry(spec, workflow_map.get(spec.id), providers_by_id.get(spec.provider_id))
        for spec in CONFIGURABLE_WORKFLOW_SPECS
    ]


def _build_mcp_entries(mcp_server_configs: Mapping[str, Any]) -> list[dict[str, Any]]:
    server_map = mcp_server_configs if isinstance(mcp_server_configs, Mapping) else {}
    entries: list[dict[str, Any]] = []
    for server_id, server_config in sorted(server_map.items(), key=lambda item: str(item[0])):
        if not isinstance(server_config, Mapping):
            continue
        server_entry = build_mcp_server_config_entry(str(server_id), server_config)
        if not server_entry.get("serverId"):
            continue
        entries.append(server_entry)
        if server_entry.get("status") != "ready":
            continue
        for tool in server_config.get("tools") or []:
            tool_entry = build_mcp_tool_config_entry(
                str(server_id),
                tool if isinstance(tool, Mapping) else {},
                transport=str(server_config.get("transport") or "stdio"),
            )
            if tool_entry.get("id"):
                entries.append(tool_entry)
    return entries
