"""Build read-only desktop health and diagnostics from existing services."""
from __future__ import annotations

import os
import sys
import time
from typing import Any
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.exposure.models import CapabilitySnapshot
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from ..contracts import (DESKTOP_PET_CLIENT_MODE, DESKTOP_PET_CONTRACT_VERSION,
                         DESKTOP_PET_RESOURCE_CONTRACT_VERSION, DESKTOP_PET_CAPABILITIES, DESKTOP_PET_ENDPOINTS)
from .resources import _build_resource_summary


def build_desktop_pet_health_payload(
    *,
    profile_user_id: str = "",
    session_id: str = "",
    streaming_tts_enabled: bool = True,
    yt_dlp_available: bool = False,
    resource_manifest: dict[str, Any] | None = None,
    care_feature: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resource_summary: dict[str, Any] = {
        "endpoint": DESKTOP_PET_ENDPOINTS["resource_manifest"],
        "schema_version": 2,
        "desktop_contract_version": DESKTOP_PET_RESOURCE_CONTRACT_VERSION,
    }
    if isinstance(resource_manifest, dict):
        defaults = resource_manifest.get("defaults") if isinstance(resource_manifest.get("defaults"), dict) else {}
        desktop = (
            resource_manifest.get("clients", {}).get("desktop_pet")
            if isinstance(resource_manifest.get("clients"), dict)
            else {}
        )
        resource_summary.update(
            {
                "default_outfit": str(desktop.get("default_outfit") or defaults.get("outfit") or ""),
                "default_emotion": str(desktop.get("default_emotion") or defaults.get("emotion") or ""),
            }
        )

    care_source = care_feature if isinstance(care_feature, dict) else {"enabled": True}
    care_enabled = bool(care_source.get("enabled", True))
    care_status = {
        "enabled": care_enabled,
        "status": "enabled" if care_enabled else "disabled",
        "reason": "" if care_enabled else str(care_source.get("reason") or "feature_disabled"),
        "reset_baseline_on_start": bool(
            care_enabled and care_source.get("reset_baseline_on_start", False)
        ),
    }

    return {
        "status": "ok",
        "contract_version": DESKTOP_PET_CONTRACT_VERSION,
        "server_time": int(time.time()),
        "pid": os.getpid(),
        "python": sys.executable,
        "client_mode": DESKTOP_PET_CLIENT_MODE,
        "profile_user_id": str(profile_user_id or ""),
        "session_id": str(session_id or ""),
        "capabilities": list(DESKTOP_PET_CAPABILITIES),
        "endpoints": dict(DESKTOP_PET_ENDPOINTS),
        "resource_manifest": resource_summary,
        "tts": {
            "enabled": bool(streaming_tts_enabled),
            "endpoint": DESKTOP_PET_ENDPOINTS["tts"],
            "response_media_type": "audio/mpeg",
        },
        "asr": {
            "endpoint": DESKTOP_PET_ENDPOINTS["asr"],
            "upload_field": "file",
        },
        "desktop_context": {
            "accepted": True,
            "required": False,
        },
        "screen_vision": {
            "accepted": True,
            "required": False,
            "storage": "short_term_only",
        },
        "dependencies": {
            "yt_dlp": bool(yt_dlp_available),
        },
        "features": {
            "care": care_status,
        },
    }


def _build_workspace_counts(engine: Any, *, profile_user_id: str, session_id: str) -> dict[str, int]:
    """Workspace item counts via build_desktop_pet_workspace_panel (no content)."""
    builder = getattr(engine, "build_desktop_pet_workspace_panel", None)
    if not callable(builder):
        return {"files": 0, "outputs": 0}
    try:
        panel = builder(
            profile_user_id=profile_user_id,
            session_id=session_id,
            limit=60,
        )
        counts = panel.get("counts") if isinstance(panel, dict) else {}
        return {
            "files": int(counts.get("files", 0) if isinstance(counts, dict) else 0),
            "outputs": int(counts.get("outputs", 0) if isinstance(counts, dict) else 0),
        }
    except Exception:
        return {"files": -1, "outputs": -1}


def _build_capability_object(engine: Any, *, profile_user_id: str, session_id: str) -> dict[str, Any]:
    """Capability selection via registry.select() for desktop_pet mode."""
    declared = list(DESKTOP_PET_CAPABILITIES)

    try:
        ctx = ClientProtocolContext(
            requested_mode=ClientMode.DESKTOP_PET,
            effective_mode=ClientMode.DESKTOP_PET,
        )
        if hasattr(engine, "_build_capability_snapshot"):
            snapshot = engine._build_capability_snapshot(
                client_context=ctx,
                profile_user_id=profile_user_id,
                session_id=session_id,
            )
        else:
            snapshot = CapabilitySnapshot(client_mode=ClientMode.DESKTOP_PET)
    except Exception:
        snapshot = CapabilitySnapshot(client_mode=ClientMode.DESKTOP_PET)

    registry = getattr(engine, "capability_registry", None)
    if not isinstance(registry, CapabilityRegistry):
        registry = CapabilityRegistry()

    try:
        selection = registry.select(snapshot)
    except Exception:
        return {
            "declared": declared,
            "effective_modules": [],
            "tool_layers": [],
            "tool_names": [],
        }

    return {
        "declared": declared,
        "effective_modules": list(getattr(selection, "module_names", ())),
        "tool_layers": list(getattr(selection, "layer_names", ())),
        "tool_names": list(getattr(selection, "tool_names", ())),
    }


def build_desktop_pet_diagnostics_payload(
    *,
    engine: Any,
    profile_user_id: str = "",
    session_id: str = "",
    character_pack_id: str = "",
    preferred_outfit: str = "",
    preferred_emotion: str = "",
    runtime_metrics: dict[str, float] | None = None,
    public_guard_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a read-only diagnostics payload for /desktop-pet/diagnostics.

    Returns structural meta-info about the desktop pet runtime without
    exposing API keys, tokens, prompts, chat content, screenshots,
    or file full text.
    """

    return {
        "status": "ok",
        "client_mode": DESKTOP_PET_CLIENT_MODE,
        "contract_version": DESKTOP_PET_CONTRACT_VERSION,
        "server_time": int(time.time()),
        "capabilities": _build_capability_object(
            engine,
            profile_user_id=profile_user_id,
            session_id=session_id,
        ),
        "resources": _build_resource_summary(
            engine,
            profile_user_id=profile_user_id,
            character_pack_id=character_pack_id,
            preferred_outfit=preferred_outfit,
            preferred_emotion=preferred_emotion,
        ),
        "workspace": _build_workspace_counts(
            engine,
            profile_user_id=profile_user_id,
            session_id=session_id,
        ),
        "runtime": {
            "pid": os.getpid(),
            "python": sys.executable,
            "metrics": dict(runtime_metrics or {}),
        },
        "safety": {
            "secrets_exposed": False,
            "desktop_actions_require_client": True,
            "full_disk_scan": False,
            "public_guard": dict(public_guard_snapshot or {}),
        },
    }
