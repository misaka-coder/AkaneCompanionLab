"""Project existing character resources into the desktop client manifest."""
from __future__ import annotations

import copy
from typing import Any
from ..contracts import (DESKTOP_PET_CLIENT_MODE, DESKTOP_PET_RESOURCE_CONTRACT_VERSION,
                         DESKTOP_PET_DEFAULT_OUTFIT, DESKTOP_PET_DEFAULT_EMOTION)


def normalize_key(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_").replace(" ", "_")


def entry_lookup_values(entry: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("id", "name"):
        value = str(entry.get(key) or "").strip()
        if value and value not in values:
            values.append(value)
    for alias in entry.get("aliases") or []:
        value = str(alias or "").strip()
        if value and value not in values:
            values.append(value)
    return values


def find_manifest_entry(entries: list[dict[str, Any]], value: Any) -> dict[str, Any] | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    lookup = normalize_key(raw)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        for option in entry_lookup_values(entry):
            if raw == option or lookup == normalize_key(option):
                return entry
    return None


def decorate_resource_manifest_for_desktop_pet(
    manifest: dict[str, Any],
    *,
    profile_user_id: str = "",
    session_id: str = "",
    preferred_outfit: str = DESKTOP_PET_DEFAULT_OUTFIT,
    preferred_emotion: str = DESKTOP_PET_DEFAULT_EMOTION,
) -> dict[str, Any]:
    payload = copy.deepcopy(manifest if isinstance(manifest, dict) else {})
    payload.setdefault("schema_version", 2)
    payload.setdefault("characters", {})
    payload.setdefault("defaults", {})

    outfits = payload.get("characters", {}).get("outfits")
    if not isinstance(outfits, list):
        outfits = []
        payload["characters"]["outfits"] = outfits

    defaults = payload["defaults"]
    outfit = (
        find_manifest_entry(outfits, preferred_outfit)
        or find_manifest_entry(outfits, defaults.get("outfit"))
        or (outfits[0] if outfits and isinstance(outfits[0], dict) else None)
    )
    emotions = outfit.get("emotions") if isinstance(outfit, dict) else []
    if not isinstance(emotions, list):
        emotions = []

    emotion = (
        find_manifest_entry(emotions, preferred_emotion)
        or find_manifest_entry(emotions, defaults.get("emotion"))
        or (emotions[0] if emotions and isinstance(emotions[0], dict) else None)
    )

    desktop_outfit = str((outfit or {}).get("id") or defaults.get("outfit") or "").strip()
    desktop_emotion = str((emotion or {}).get("id") or defaults.get("emotion") or "").strip()

    defaults["desktop_pet_outfit"] = desktop_outfit
    defaults["desktop_pet_emotion"] = desktop_emotion
    payload.setdefault("clients", {})
    payload["clients"]["desktop_pet"] = {
        "contract_version": DESKTOP_PET_RESOURCE_CONTRACT_VERSION,
        "profile_user_id": str(profile_user_id or ""),
        "session_id": str(session_id or ""),
        "client_mode": DESKTOP_PET_CLIENT_MODE,
        "default_outfit": desktop_outfit,
        "default_emotion": desktop_emotion,
        "fallback_emotion": desktop_emotion,
        "preferred_outfit": preferred_outfit,
        "preferred_emotion": preferred_emotion,
        "outfit_match_fields": ["id", "name", "aliases"],
        "emotion_match_fields": ["id", "name", "aliases"],
        "supports": {
            "aliases": True,
            "allowed_emotions": True,
            "runtime_user_assets": True,
        },
    }
    return payload


def _build_resource_summary(
    engine: Any,
    *,
    profile_user_id: str = "",
    character_pack_id: str = "",
    preferred_outfit: str = "",
    preferred_emotion: str = "",
) -> dict[str, Any]:
    """Safe resource info focused on desktop-pet character needs."""
    try:
        if hasattr(engine, "build_resource_manifest"):
            manifest = engine.build_resource_manifest(
                profile_user_id=profile_user_id,
                client_mode=DESKTOP_PET_CLIENT_MODE,
                character_pack_id=character_pack_id,
            )
        else:
            resource_manifest = getattr(engine, "resource_manifest", None)
            manifest = resource_manifest.get_manifest() if hasattr(resource_manifest, "get_manifest") else {}
        manifest = manifest if isinstance(manifest, dict) else {}
    except Exception:
        manifest = {}

    try:
        decorated = decorate_resource_manifest_for_desktop_pet(
            manifest,
            profile_user_id=profile_user_id,
            preferred_outfit=preferred_outfit or DESKTOP_PET_DEFAULT_OUTFIT,
            preferred_emotion=preferred_emotion or DESKTOP_PET_DEFAULT_EMOTION,
        )
    except Exception:
        decorated = manifest

    defaults = decorated.get("defaults", {}) if isinstance(decorated.get("defaults"), dict) else {}
    clients = decorated.get("clients", {}) if isinstance(decorated.get("clients"), dict) else {}
    desktop = clients.get(DESKTOP_PET_CLIENT_MODE, {}) if isinstance(clients.get(DESKTOP_PET_CLIENT_MODE), dict) else {}
    default_outfit_id = str(
        desktop.get("default_outfit")
        or defaults.get("desktop_pet_outfit")
        or defaults.get("outfit")
        or ""
    )
    default_emotion_id = str(
        desktop.get("default_emotion")
        or defaults.get("desktop_pet_emotion")
        or defaults.get("emotion")
        or ""
    )

    emotion_count = 0
    characters = decorated.get("characters", {}) if isinstance(decorated.get("characters"), dict) else {}
    outfits = characters.get("outfits")
    if isinstance(outfits, list):
        fallback_emotions: list[Any] = []
        for outfit in outfits:
            if not isinstance(outfit, dict):
                continue
            emotions = outfit.get("emotions")
            if not fallback_emotions and isinstance(emotions, list):
                fallback_emotions = emotions
            if str(outfit.get("id") or "") == default_outfit_id:
                emotion_count = len(emotions) if isinstance(emotions, list) else 0
                break
        if emotion_count <= 0 and fallback_emotions:
            emotion_count = len(fallback_emotions)

    return {
        "resource_manifest_ok": bool(decorated.get("schema_version")),
        "character_pack_id": _safe_character_pack_id(character_pack_id),
        "outfit": default_outfit_id,
        "default_emotion": default_emotion_id,
        "emotion_count": emotion_count,
    }


def _safe_character_pack_id(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if any(marker in raw for marker in ("/", "\\", "..")):
        return ""
    return raw[:120]
