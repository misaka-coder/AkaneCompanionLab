"""Read existing visual state and resource projections through their domain owners."""
from __future__ import annotations
from typing import Any

def build_resource_manifest(
    engine: Any,
    *,
    profile_user_id: str = "",
    resource_manifest: Any = None,
) -> dict[str, Any]:
    manifest_service = resource_manifest or engine.resource_manifest
    if not manifest_service:
        return {
            "schema_version": 2,
            "scenes": {"majors": []},
            "characters": {"outfits": []},
            "defaults": {},
        }
    manifest_service.refresh()
    return manifest_service.build_runtime_manifest()

def resolve_current_visual_payload(
    engine: Any,
    *,
    session_id: str,
    current_visual_payload: Any,
) -> dict[str, Any] | None:
    if isinstance(current_visual_payload, dict):
        payload = coerce_visual_payload(current_visual_payload)
        if payload:
            return payload

    latest_eval = engine.store.get_latest_eval_turn(session_id)
    if not latest_eval:
        return None
    final_json = latest_eval.get("final_json")
    if not isinstance(final_json, dict):
        return None
    return coerce_visual_payload(final_json)

def coerce_visual_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    scene = payload.get("scene")
    character = payload.get("character")
    emotion = payload.get("emotion")
    if not isinstance(scene, dict) and not isinstance(character, dict) and emotion is None:
        return None
    return {
        "emotion": str(emotion or ""),
        "character": character if isinstance(character, dict) else {},
        "scene": scene if isinstance(scene, dict) else {},
    }


class VisualStateMixin:
    """Bind state helpers to the existing host API without storing a second state."""

    _resolve_current_visual_payload = resolve_current_visual_payload
    _coerce_visual_payload = staticmethod(coerce_visual_payload)
