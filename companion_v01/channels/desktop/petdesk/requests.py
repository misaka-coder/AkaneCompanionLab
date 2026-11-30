"""Adapt Petdesk requests to the existing chat input."""
from __future__ import annotations

from typing import Any

from fastapi import Request

from .contracts import clean_text
from .resources import resolve_petdesk_character_pack_id


def build_akane_turn_payload(
    request_payload: dict[str, Any],
    *,
    query_params: dict[str, Any] | None = None,
    character_resources: Any = None,
) -> dict[str, Any]:
    metadata = request_payload.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    query = query_params or {}

    text = clean_text(request_payload.get("text"))
    session_id = (
        clean_text(metadata.get("user_id"))
        or clean_text(metadata.get("session_id"))
        or clean_text(query.get("user_id"))
        or clean_text(query.get("session_id"))
        or "petdesk"
    )
    profile_user_id = (
        clean_text(metadata.get("real_user_id"))
        or clean_text(metadata.get("profile_user_id"))
        or clean_text(metadata.get("profileUserId"))
        or clean_text(query.get("real_user_id"))
        or clean_text(query.get("profile_user_id"))
        or clean_text(query.get("profileUserId"))
        or session_id
    )
    raw_pack_id = (
        clean_text(metadata.get("character_pack_id"))
        or clean_text(metadata.get("characterPackId"))
        or clean_text(metadata.get("packId"))
        or clean_text(request_payload.get("character_pack_id"))
        or clean_text(request_payload.get("characterPackId"))
        or clean_text(query.get("character_pack_id"))
        or clean_text(query.get("characterPackId"))
        or clean_text(query.get("packId"))
    )
    character_pack_id = resolve_petdesk_character_pack_id(character_resources, raw_pack_id)
    return {
        "message": text,
        "user_id": session_id,
        "real_user_id": profile_user_id,
        "client_mode": "desktop_pet",
        "client_capabilities": [
            "speech_segments",
            "tts",
            "audio_playback",
            "static_sprite",
            "resource_manifest",
            "sessions",
        ],
        "character_pack_id": character_pack_id,
    }



def _character_pack_id_from_request(request: Request) -> str:
    return (
        clean_text(request.query_params.get("character_pack_id"))
        or clean_text(request.query_params.get("characterPackId"))
        or clean_text(request.query_params.get("packId"))
    )
