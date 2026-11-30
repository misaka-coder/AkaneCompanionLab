"""Assemble read-only catalogue views in the original order."""

from __future__ import annotations

from typing import Any, Mapping
from companion_v01.capabilities.configuration.approval_policy import apply_approval_policy_to_entry
from .definitions import LOCAL_DISCOVERY_PATH, PROFILE_CONFIG_PATH_TEMPLATE, SCHEMA_VERSION
from .tools import _build_backend_tool_entries, _build_prompt_module_entries, _build_python_adapter_entries
from .configured import _build_configurable_provider_entries, _build_mcp_entries, _build_workflow_entries
from .providers import _build_provider_entries
from .resolutions import _build_voice_provider_resolutions
from .projection import _now_iso, _summarize_entries


def build_local_capability_catalog(
    *,
    engine: Any,
    config_module: Any = None,
    tts_client: Any = None,
    settings: Any = None,
    profile_user_id: str = "",
    provider_configs: Mapping[str, Any] | None = None,
    workflow_configs: Mapping[str, Any] | None = None,
    mcp_server_configs: Mapping[str, Any] | None = None,
    approval_policy: Mapping[str, Any] | None = None,
    character_voice: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    entries = []
    discover = getattr(getattr(engine, "plugin_capability_source", None), "list_services", None)
    try:
        lyrics_services = discover("music_lyrics") if callable(discover) else ()
    except Exception:
        lyrics_services = ()
    backend_tool_entries = _build_backend_tool_entries(getattr(engine, "tool_handlers", {}) or {})
    entries.extend(backend_tool_entries)
    entries.extend(_build_python_adapter_entries())
    entries.extend(
        _build_provider_entries(
            config_module=config_module,
            tts_client=tts_client,
            settings=settings,
            local_media_executor=getattr(engine, "local_media_executor", None),
            lyrics_services=lyrics_services,
        )
    )
    configurable_provider_entries = _build_configurable_provider_entries(provider_configs or {})
    entries.extend(configurable_provider_entries)
    discover = getattr(getattr(engine, "plugin_capability_source", None), "list_services", None)
    try:
        services = discover("tts") if callable(discover) else []
        tts_service = next((item for item in services if item.get("version") == 1), {})
    except Exception:
        tts_service = {}
    for entry in entries:
        # Local text fallback remains available when the synthesis service is not.
        if entry.get("type") != "tts_provider" or entry.get("fallbackOnly"):
            continue
        entry.update(source="plugin_service", executionMode="plugin",
            serviceProviderId=tts_service.get("selected_provider") or "",
            serviceStatus=tts_service.get("status") or "unavailable")
        if tts_service.get("status") != "available":
            entry.update(status="unavailable", reason=tts_service.get("reason") or "service_unavailable")
        elif entry.get("id") == "provider.tts.edge":
            entry.update(enabled=True, status="ready", reason="", requiresConfirmation=True, risk="medium")
    entries.extend(_build_workflow_entries(configurable_provider_entries, workflow_configs or {}))
    entries.extend(_build_mcp_entries(mcp_server_configs or {}))
    entries.extend(_build_prompt_module_entries(backend_tool_entries))
    entries = [apply_approval_policy_to_entry(entry, approval_policy) for entry in entries]
    entries = sorted(entries, key=lambda item: (str(item.get("kind") or ""), str(item.get("id") or "")))
    resolutions = _build_voice_provider_resolutions(entries, character_voice=character_voice, tts_service=tts_service)

    return {
        "ok": True,
        "status": "available",
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _now_iso(),
        "execution": "read-only",
        "configScope": {
            "profileUserId": str(profile_user_id or ""),
            "explicitConfigPath": PROFILE_CONFIG_PATH_TEMPLATE,
            "localDiscoveryPath": LOCAL_DISCOVERY_PATH,
        },
        "summary": _summarize_entries(entries),
        "resolutions": resolutions,
        "capabilities": entries,
    }


def build_local_workflow_catalog(
    *,
    profile_user_id: str = "",
    provider_configs: Mapping[str, Any] | None = None,
    workflow_configs: Mapping[str, Any] | None = None,
    approval_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    provider_entries = _build_configurable_provider_entries(provider_configs or {})
    workflows = _build_workflow_entries(provider_entries, workflow_configs or {})
    workflows = [apply_approval_policy_to_entry(entry, approval_policy) for entry in workflows]
    return {
        "ok": True,
        "status": "available",
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _now_iso(),
        "execution": "read-only",
        "configScope": {
            "profileUserId": str(profile_user_id or ""),
            "explicitConfigPath": PROFILE_CONFIG_PATH_TEMPLATE,
            "localDiscoveryPath": LOCAL_DISCOVERY_PATH,
        },
        "summary": _summarize_entries(workflows),
        "workflows": workflows,
    }
