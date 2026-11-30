"""Project existing tool/Python descriptors and prompt modules; no registration authority."""

from __future__ import annotations

from typing import Any, Mapping
from capcore import project_mapping_fields as capcore_project_mapping_fields
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.capabilities.adapters.python import AkanePythonCapabilityAdapter
from .definitions import TOOL_GROUPS, TOOL_RUNTIME_ADAPTER, TOOL_USED_BY
from .projection import _project_catalog_entry


def _build_backend_tool_entries(tool_handlers: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for tool_name in sorted(str(name or "").strip() for name in tool_handlers.keys()):
        if not tool_name:
            continue
        handler = tool_handlers.get(tool_name)
        status = _tool_runtime_status(handler)
        group = TOOL_GROUPS.get(tool_name, "backend")
        capcore_projection = _tool_capcore_catalog_projection(tool_name, handler)
        entry = {
            "id": f"tool.{tool_name}",
            "kind": "tool",
            "type": "tool",
            "source": "backend_tool",
            "adapter": TOOL_RUNTIME_ADAPTER,
            "executionMode": "internal",
            "toolType": tool_name,
            "name": _humanize_tool_name(tool_name),
            "description": _tool_description(tool_name, group),
            "group": group,
            "enabled": bool(status.get("enabled")),
            "status": str(status.get("status") or "ready"),
            "risk": capcore_projection["risk"],
            "requiresConfirmation": capcore_projection["requiresConfirmation"],
            "usedBy": TOOL_USED_BY.get(tool_name, ["agent"]),
        }
        reason = str(status.get("reason") or "").strip()
        if reason:
            entry["reason"] = reason
        entries.append(entry)
    return [_project_catalog_entry(entry) for entry in entries]


def _build_python_adapter_entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    try:
        descriptors = AkanePythonCapabilityAdapter().list_capabilities_sync()
    except Exception:
        return []
    for descriptor in descriptors:
        capability_id = str(getattr(descriptor, "id", "") or "").strip()
        if not capability_id:
            continue
        confirm = str(getattr(descriptor, "confirm", "") or "first_time").strip()
        entry = {
            "id": capability_id,
            "kind": "python_tool",
            "type": "tool",
            "source": "python_adapter",
            "adapter": "python",
            "executionMode": "internal",
            "toolType": capability_id,
            "name": str(getattr(descriptor, "display_name", "") or capability_id).strip(),
            "description": str(getattr(descriptor, "short_hint", "") or "").strip()[:240],
            "group": "python_local",
            "enabled": True,
            "status": "ready",
            "risk": str(getattr(descriptor, "risk", "") or "medium").strip(),
            "confirm": confirm,
            "requiresConfirmation": confirm in {"first_time", "always"},
            "effects": list(getattr(descriptor, "effects", ()) or ()),
            "usedBy": ["agent"],
            "exposedToPrompt": bool(getattr(descriptor, "prompt_exposed", False)),
        }
        entries.append(entry)
    return [_project_catalog_entry(entry) for entry in entries]


def _build_prompt_module_entries(backend_tool_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries = []
    tool_entries = {
        str(entry.get("toolType") or "").strip(): entry
        for entry in backend_tool_entries
        if str(entry.get("toolType") or "").strip()
    }
    registry = CapabilityRegistry()
    for module in registry.modules:
        required_tools = tuple(str(tool_name or "").strip() for tool_name in module.tools if str(tool_name or "").strip())
        missing_tools = [tool_name for tool_name in required_tools if tool_name not in tool_entries]
        unavailable_tools = [
            tool_name
            for tool_name in required_tools
            if tool_name in tool_entries
            and (
                not bool(tool_entries[tool_name].get("enabled"))
                or str(tool_entries[tool_name].get("status") or "").strip() != "ready"
            )
        ]
        enabled = not missing_tools and not unavailable_tools
        reason = ""
        if missing_tools:
            reason = f"tool_not_registered:{','.join(missing_tools)}"
        elif unavailable_tools:
            reason = f"tool_not_ready:{','.join(unavailable_tools)}"
        entry = {
            "id": f"prompt_module.{module.name}",
            "kind": "prompt_module",
            "type": "tool",
            "source": "builtin",
            "adapter": "prompt_capability_registry",
            "executionMode": "internal",
            "name": module.name,
            "description": module.light_hint,
            "group": module.layer,
            "enabled": enabled,
            "status": "ready" if enabled else "unavailable",
            "risk": "low",
            "requiresConfirmation": False,
            "usedBy": ["agent_prompt"],
            "toolTypes": list(required_tools),
            "clientModes": [mode.value for mode in module.modes],
        }
        if reason:
            entry["reason"] = reason
        entries.append(
            _project_catalog_entry(
                entry,
                default_risk="low",
            )
        )
    return entries


def _tool_capcore_catalog_projection(tool_name: str, handler: Any) -> dict[str, Any]:
    raw_risk = _handler_tool_risk(handler)
    capability_id = f"tool.{tool_name}"
    projected = capcore_project_mapping_fields(
        {
            "id": capability_id,
            "name": _humanize_tool_name(tool_name),
            "risk": raw_risk,
            # Static backend tool catalog approval stays capability-level.
            # Fine-grained gates such as browser click/fill/press are enforced
            # by their execution handlers with action-specific capcore requests.
            "requiresConfirmation": raw_risk == "high",
        },
        default_id=capability_id,
        default_risk="low",
        default_confirm="never",
    )
    return {
        "risk": projected["risk"],
        "requiresConfirmation": bool(projected["requiresConfirmation"]),
    }


def _handler_tool_risk(handler: Any) -> str:
    metadata_fn = getattr(handler, "tool_metadata", None)
    if callable(metadata_fn):
        try:
            metadata = metadata_fn()
        except Exception:
            metadata = None
        risk = str(getattr(metadata, "risk", "") or "").strip().lower()
        if risk in {"low", "medium", "high"}:
            return risk
    return "low"


def _tool_description(tool_name: str, group: str) -> str:
    if tool_name == "browser_page":
        return "Visible Akane-managed browser window with accessibility snapshots, visible link/video candidates, element refs, scrolling, and approval-gated click/fill/press actions."
    if tool_name == "open_music_search":
        return "Open a public music-platform search page for a requested song; it does not guarantee playback or control the player."
    return f"Built-in Akane backend tool `{tool_name}` in the `{group}` capability group."


def _tool_runtime_status(handler: Any) -> dict[str, Any]:
    status_fn = getattr(handler, "capability_status", None)
    if callable(status_fn):
        try:
            status = status_fn()
        except Exception:
            return {"enabled": False, "status": "unavailable", "reason": "tool_status_failed"}
        if isinstance(status, Mapping):
            normalized_status = str(status.get("status") or "ready").strip() or "ready"
            return {
                "enabled": bool(
                    status.get("enabled", normalized_status not in {"disabled", "unavailable", "missing_executor"})
                ),
                "status": normalized_status,
                "reason": str(status.get("reason") or "").strip()[:160],
            }
    return {"enabled": True, "status": "ready", "reason": ""}


def _humanize_tool_name(tool_name: str) -> str:
    return tool_name.replace("_", " ").strip().title()
