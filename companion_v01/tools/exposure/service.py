"""Control-center view over preferences, current eligibility and published context."""
from __future__ import annotations

import config

from .preferences import read_initial_preferences
from .initial import initial_exposure_mode
from .projection import native_exposure_scope, apply_exposure_modes
from .discovery import CAPABILITY_DISCOVERY_TOOL_IDS
from .session_preferences import read_session_preferences, session_revision, update_session_preferences


def read_exposure_state(engine, *, base_dir, profile_user_id, session_id, character_pack_id="", client_mode="desktop_pet", config_module=None):
    from ...channels.protocol import ClientMode
    if client_mode not in {mode.value for mode in ClientMode}:
        return {"ok": False, "reason": "tool_exposure_client_mode_invalid", "tools": []}
    preferences = read_initial_preferences(base_dir=base_dir, profile_user_id=profile_user_id)
    scope = dict(profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id)
    public_scope = {"profileUserId": profile_user_id, "sessionId": session_id, "characterPackId": character_pack_id}
    if not session_id or not character_pack_id:
        return {"ok": False, "reason": "tool_exposure_scope_required", "tools": []}
    try:
        client = engine._resolve_client_protocol_context({"client_mode": client_mode})
        selection = engine._resolve_capability_selection(client_context=client, **scope)
        catalog = selection.capability_catalog
        if catalog is None:
            raise ValueError("catalog_unavailable")
        overrides = read_session_preferences(base_dir=base_dir, profile_user_id=profile_user_id, memory_coordinates=scope)
        selection = apply_exposure_modes(selection, overrides)
        preferences = dict(selection.exposure_preferences)
    except Exception:
        return {"ok": False, "status": "unavailable", "reason": "tool_exposure_catalog_unavailable",
                "scope": public_scope, "preferences": preferences, "tools": []}
    backend = str(getattr(config_module or config, "MEMORY_BACKEND", "memcore")).lower()
    manager = getattr(engine, "memcore_manager", None)
    supported = backend == "memcore" and bool(getattr(manager, "available", False))
    baseline = None
    status = "immediate" if backend != "memcore" else "unavailable"
    reason = "memcore_authority_required" if backend != "memcore" else "memcore_projection_unavailable"
    generation = None
    if supported:
        try:
            projection = manager.build_context_projection(provider_profile="openai", **scope)
            if not projection.get("ok") or "compaction_generation" not in projection:
                raise ValueError("projection_unavailable")
            generation = int(projection["compaction_generation"])
            published = manager.resolve_tool_exposure_snapshot(snapshot={},
                scope=native_exposure_scope(catalog.scope),
                compaction_generation=generation, create=False, **scope)
            if not published.get("ok"):
                raise ValueError("snapshot_unavailable")
            baseline = published["snapshot"]
            status, reason = published["status"], ""
        except Exception:
            supported = False
            reason = "memcore_projection_unavailable"
    preference_pending = supported and baseline is None
    inventory_pending = baseline is not None and baseline.get("inventory", catalog.revision) != catalog.revision
    contracts = baseline.get("contracts", {}) if baseline is not None else {}
    ids = set(catalog.capability_ids) | (set(contracts) - CAPABILITY_DISCOVERY_TOOL_IDS)
    published_modes = baseline["modes"] if baseline is not None else {}
    rows = []
    for name in sorted(ids):
        handler = catalog.handler(name)
        snapshot = catalog.snapshot(name)
        spec = (snapshot or contracts.get(name) or {}).get("spec", {})
        adapter = getattr(handler, "adapter", None)
        server = str(getattr(adapter, "server_id", "") or "")
        provider = str(getattr(adapter, "provider_id", "") or "")
        plugin = str(getattr(handler, "plugin_id", "") or "")
        source = f"MCP · {server}" if server else (f"插件 · {plugin or provider}" if plugin or provider else "宿主工具")
        target = selection.exposure_modes.get(name, preferences["toolModes"].get(name, preferences["defaultMode"]))
        if baseline is not None:
            current = published_modes.get(name, "not_published")
        else:
            current = target if backend != "memcore" else "not_published"
        contract_pending = baseline is not None and name in contracts and (
            snapshot is None or snapshot["contract_ref"] != contracts[name]["contract_ref"])
        pending = preference_pending or inventory_pending or (baseline is not None and (target != current or contract_pending))
        rows.append({"id": name, "name": spec.get("display_name") or name,
            "description": spec.get("description", ""), "source": source, "targetMode": target,
            "currentMode": current, "pending": pending,
            "initialMode": initial_exposure_mode(name), "overrideMode": overrides.get(name),
            "pendingReason": "next_request" if preference_pending or inventory_pending else ("next_rebuild" if pending else ""),
            "contractPending": contract_pending,
            "executionAvailable": snapshot is not None,
            "nativeContractValid": bool(snapshot and name in contracts and
                snapshot["contract_ref"] == contracts[name]["contract_ref"]) if baseline is not None else None})
    tool_overrides = {name: mode for name, mode in overrides.items() if not str(name).startswith("skill:")}
    return {"ok": True, "status": status, "reason": reason, "scope": public_scope,
        "preferences": {"revision": session_revision(overrides), "toolModes": tool_overrides},
        "initialPresentation": {"version": preferences["initialVersion"], "fallbackMode": preferences["defaultMode"]},
        "tools": rows, "backend": backend, "boundarySupported": supported,
        "compactionGeneration": generation,
        "preferencePending": preference_pending,
        "inventoryPending": inventory_pending,
        "searchPending": preference_pending or (baseline is not None and preferences["searchEnabled"] != ("capability_search" in contracts)),
        "currentSearchEnabled": ("capability_search" in contracts) if baseline is not None else None}


def save_exposure_state(engine, *, payload, **kwargs):
    if not isinstance(payload, dict) or set(payload) - {"revision", "action", "capability_ids", "mode"}:
        return {"ok": False, "status": "rejected", "reason": "tool_exposure_profile_retired"}
    if not kwargs.get("session_id") or not kwargs.get("character_pack_id") or not isinstance(payload.get("revision"), str):
        return {"ok": False, "status": "rejected", "reason": "tool_exposure_scope_required"}
    state = read_exposure_state(engine, **kwargs)
    if not state.get("ok"):
        return state
    ids = payload.get("capability_ids")
    if ids is not None and (not isinstance(ids, list) or any(not isinstance(x, str) for x in ids)):
        return {"ok": False, "reason": "tool_exposure_ids_invalid"}
    if ids and set(ids) - {row["id"] for row in state["tools"]}:
        return {"ok": False, "reason": "tool_exposure_unknown_ids"}
    coordinates = {key: kwargs[key] for key in ("profile_user_id", "session_id", "character_pack_id")}
    result = update_session_preferences(base_dir=kwargs["base_dir"], profile_user_id=kwargs["profile_user_id"],
        memory_coordinates=coordinates, action=payload.get("action"), capability_ids=ids,
        mode=payload.get("mode"), expected_revision=payload["revision"], target_kind="tool")
    if result.get("ok"):
        result["state"] = read_exposure_state(engine, **kwargs)
    return result
