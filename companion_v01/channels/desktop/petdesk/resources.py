"""Project existing character resources into Petdesk bundles and handles."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from charpack_core.character_resources import sanitize_character_pack_id

from .contracts import (
    LEGACY_CHARACTER_PACK_PREFIX,
    PETDESK_BRIDGE_VERSION,
    PETDESK_CHARACTER_PACK_PREFIX,
    _looks_like_url,
    _normalize_route_prefix,
    clean_text,
    lookup_key,
    safe_handle_segment,
)


_AKANE_INTERACTION_PROFILE = {
    "window": {
        "baseSize": {"width": 320, "height": 560},
        "minScale": 0.7,
        "maxScale": 1.45,
    },
    "layout": {
        "--pet-bubble-top": "12px",
        "--pet-bubble-left": "12px",
        "--pet-bubble-max-width": "min(236px, calc(100% - 72px))",
        "--pet-drag-top": "92px",
        "--pet-drag-left": "88%",
        "--pet-static-left": "3%",
        "--pet-static-bottom": "0%",
        "--pet-static-width": "94%",
        "--pet-static-height": "90%",
        "--pet-debug-right": "10px",
        "--pet-debug-bottom": "10px",
    },
    "nativeHitTest": {
        "includeBubble": True,
        "includeControls": True,
    },
    "drag": {
        "portraitDrag": True,
    },
}


@dataclass(frozen=True)
class PetdeskResourceBundle:
    character_pack_id: str
    runtime_manifest: dict[str, Any]
    defaults: dict[str, str]
    static_image_handles: dict[tuple[str, str], str]
    first_static_image_handle: str


def resolve_petdesk_character_pack_id(character_resources: Any, raw_value: Any = "") -> str:
    requested = sanitize_character_pack_id(str(raw_value or ""))
    if requested and _has_character_manifest(character_resources, requested):
        return requested
    if requested:
        return ""

    lister = getattr(character_resources, "list_character_packs", None)
    if not callable(lister):
        return ""
    try:
        packs = lister()
    except Exception:
        return ""
    for pack in packs if isinstance(packs, list) else []:
        if not isinstance(pack, dict):
            continue
        pack_id = sanitize_character_pack_id(str(pack.get("pack_id") or pack.get("id") or ""))
        if pack_id and _has_character_manifest(character_resources, pack_id):
            return pack_id
    return ""


def build_petdesk_resource_bundle(character_resources: Any, character_pack_id: Any = "") -> PetdeskResourceBundle:
    pack_id = resolve_petdesk_character_pack_id(character_resources, character_pack_id)
    runtime_manifest: dict[str, Any] = {
        "schemaVersion": "pet.resource_manifest.v1",
        "staticImages": {},
        "live2dModels": {},
        "audio": {},
        "metadata": {
            "source": "akane_character_pack",
            "characterPackId": pack_id,
            "bridgeVersion": PETDESK_BRIDGE_VERSION,
        },
    }
    if not pack_id:
        return PetdeskResourceBundle(
            character_pack_id="",
            runtime_manifest=runtime_manifest,
            defaults={"outfit": "default", "emotion": "normal"},
            static_image_handles={},
            first_static_image_handle="",
        )

    manifest = _get_character_manifest(character_resources, pack_id)
    old_runtime = _build_old_runtime_manifest(manifest)
    defaults = _extract_defaults(old_runtime)
    handles: dict[tuple[str, str], str] = {}
    first_handle = ""
    static_images: dict[str, dict[str, str]] = {}
    pack_segment = safe_handle_segment(pack_id, "pack")
    character_prefix = _character_resource_prefix(character_resources)
    petdesk_prefix = _petdesk_resource_prefix(character_resources)

    characters = old_runtime.get("characters") if isinstance(old_runtime, dict) else {}
    outfits = characters.get("outfits") if isinstance(characters, dict) else []
    if not isinstance(outfits, list):
        outfits = []
    for outfit in outfits:
        if not isinstance(outfit, dict):
            continue
        outfit_id = clean_text(outfit.get("id") or outfit.get("name") or defaults["outfit"])
        if not outfit_id:
            continue
        outfit_segment = safe_handle_segment(outfit_id, "outfit")
        emotions = outfit.get("emotions")
        if not isinstance(emotions, list):
            continue
        for emotion in emotions:
            if not isinstance(emotion, dict):
                continue
            emotion_id = clean_text(emotion.get("id") or emotion.get("name") or defaults["emotion"])
            if not emotion_id:
                continue
            url = normalize_petdesk_resource_url(
                emotion.get("path"),
                pack_id=pack_id,
                character_prefix=character_prefix,
                petdesk_prefix=petdesk_prefix,
            )
            if not url:
                continue
            emotion_segment = safe_handle_segment(emotion_id, "emotion")
            handle = f"{pack_segment}/static/{outfit_segment}/{emotion_segment}"
            static_images[handle] = {
                "kind": "static_image",
                "handle": handle,
                "url": url,
                "source": "akane_character_pack",
            }
            handles[(lookup_key(outfit_id), lookup_key(emotion_id))] = handle
            if not first_handle:
                first_handle = handle

    runtime_manifest["staticImages"] = static_images
    runtime_manifest["metadata"]["staticImageCount"] = len(static_images)
    runtime_manifest["metadata"]["defaults"] = dict(defaults)
    return PetdeskResourceBundle(
        character_pack_id=pack_id,
        runtime_manifest=runtime_manifest,
        defaults=defaults,
        static_image_handles=handles,
        first_static_image_handle=first_handle,
    )


def build_petdesk_health_payload(
    character_resources: Any,
    character_pack_id: Any = "",
    *,
    route_prefix: str = "",
) -> dict[str, Any]:
    normalized_route_prefix = _normalize_route_prefix(route_prefix)
    pack_id = resolve_petdesk_character_pack_id(character_resources, character_pack_id)
    bundle = build_petdesk_resource_bundle(character_resources, pack_id)
    packs = _list_character_packs(character_resources)
    return {
        "ok": True,
        "status": "ready",
        "version": PETDESK_BRIDGE_VERSION,
        "snapshot": f"{normalized_route_prefix}/pet/snapshot",
        "turn": f"{normalized_route_prefix}/pet/turn",
        "resourceManifest": {
            "endpoint": f"{normalized_route_prefix}/pet/resource-manifest",
            "staticImageCount": len(bundle.runtime_manifest.get("staticImages") or {}),
            "characterPackId": bundle.character_pack_id,
            "prefix": _petdesk_resource_prefix(character_resources),
        },
        "characterPacks": packs,
        "defaultCharacterPackId": pack_id,
        "runtimeEnv": build_petdesk_runtime_env(route_prefix=normalized_route_prefix),
    }


def build_petdesk_runtime_env(*, route_prefix: str = "") -> dict[str, str]:
    normalized_route_prefix = _normalize_route_prefix(route_prefix)
    return {
        "VITE_PETDESK_INTERACTION_PROFILE": "default",
        "VITE_PETDESK_INTERACTION_PROFILE_JSON": json.dumps(
            _AKANE_INTERACTION_PROFILE,
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        "VITE_PETDESK_RESOURCE_MANIFEST_URL": f"{normalized_route_prefix}/pet/resource-manifest",
    }


def normalize_petdesk_resource_url(
    raw_value: Any,
    *,
    pack_id: str,
    character_prefix: str = LEGACY_CHARACTER_PACK_PREFIX,
    petdesk_prefix: str = PETDESK_CHARACTER_PACK_PREFIX,
) -> str:
    value = clean_text(raw_value).replace("\\", "/")
    if not value or _looks_like_url(value) or re.match(r"^[A-Za-z]:", value):
        return ""
    if "?" in value or "#" in value or value.startswith("//"):
        return ""

    normalized_character_prefix = "/" + str(character_prefix or "").strip("/")
    normalized_petdesk_prefix = "/" + str(petdesk_prefix or "").strip("/")
    legacy_prefix = f"{normalized_character_prefix}/{pack_id}/"
    pack_petdesk_prefix = f"{normalized_petdesk_prefix}/{pack_id}/"
    if value.startswith(legacy_prefix):
        value = f"{normalized_petdesk_prefix}/{pack_id}/{value[len(legacy_prefix) :]}"
    if not value.startswith(pack_petdesk_prefix):
        return ""

    path = value.lstrip("/")
    segments = path.split("/")
    if any(not segment or segment in {".", ".."} for segment in segments):
        return ""
    return "/" + "/".join(quote(segment, safe="-._~%") for segment in segments)


def _character_resource_prefix(character_resources: Any) -> str:
    value = clean_text(getattr(character_resources, "public_prefix", ""))
    return "/" + value.strip("/") if value else LEGACY_CHARACTER_PACK_PREFIX


def _petdesk_resource_prefix(character_resources: Any) -> str:
    character_prefix = _character_resource_prefix(character_resources)
    if character_prefix.endswith(LEGACY_CHARACTER_PACK_PREFIX):
        return f"{character_prefix[: -len(LEGACY_CHARACTER_PACK_PREFIX)]}{PETDESK_CHARACTER_PACK_PREFIX}"
    return PETDESK_CHARACTER_PACK_PREFIX


def resolve_static_asset_handle(
    bundle: PetdeskResourceBundle,
    *,
    outfit: str,
    emotion: str,
) -> str:
    candidates = [
        (outfit, emotion),
        (outfit, bundle.defaults.get("emotion", "")),
        (bundle.defaults.get("outfit", ""), emotion),
        (bundle.defaults.get("outfit", ""), bundle.defaults.get("emotion", "")),
    ]
    for raw_outfit, raw_emotion in candidates:
        handle = bundle.static_image_handles.get((lookup_key(raw_outfit), lookup_key(raw_emotion)))
        if handle:
            return handle
    return bundle.first_static_image_handle


def _extract_defaults(runtime_manifest: dict[str, Any]) -> dict[str, str]:
    defaults = runtime_manifest.get("defaults") if isinstance(runtime_manifest, dict) else {}
    defaults = defaults if isinstance(defaults, dict) else {}
    return {
        "outfit": clean_text(defaults.get("desktop_pet_outfit") or defaults.get("outfit") or "default") or "default",
        "emotion": clean_text(defaults.get("desktop_pet_emotion") or defaults.get("emotion") or "normal") or "normal",
    }


def _get_character_manifest(character_resources: Any, pack_id: str) -> Any:
    getter = getattr(character_resources, "get_manifest", None)
    if not callable(getter) or not pack_id:
        return None
    try:
        return getter(pack_id)
    except Exception:
        return None


def _has_character_manifest(character_resources: Any, pack_id: str) -> bool:
    return _get_character_manifest(character_resources, pack_id) is not None


def _build_old_runtime_manifest(manifest: Any) -> dict[str, Any]:
    if manifest is None:
        return {}
    refresher = getattr(manifest, "refresh", None)
    if callable(refresher):
        try:
            refresher()
        except Exception:
            pass
    builder = getattr(manifest, "build_runtime_manifest", None)
    if callable(builder):
        try:
            result = builder()
            return result if isinstance(result, dict) else {}
        except Exception:
            return {}
    getter = getattr(manifest, "get_manifest", None)
    if callable(getter):
        try:
            result = getter()
            return result if isinstance(result, dict) else {}
        except Exception:
            return {}
    return {}


def _list_character_packs(character_resources: Any) -> list[dict[str, str]]:
    lister = getattr(character_resources, "list_character_packs", None)
    if not callable(lister):
        return []
    try:
        packs = lister()
    except Exception:
        return []
    result: list[dict[str, str]] = []
    for item in packs if isinstance(packs, list) else []:
        if not isinstance(item, dict):
            continue
        pack_id = sanitize_character_pack_id(str(item.get("pack_id") or item.get("id") or ""))
        if not pack_id:
            continue
        result.append(
            {
                "pack_id": pack_id,
                "id": pack_id,
                "name": clean_text(item.get("name")) or pack_id,
                "app_name": clean_text(item.get("app_name")) or clean_text(item.get("name")) or pack_id,
                "user_title": clean_text(item.get("user_title")) or "用户",
            }
        )
    return result
