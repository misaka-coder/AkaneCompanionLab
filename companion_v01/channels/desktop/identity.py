"""Resolve the existing desktop request identity and character selection."""
from __future__ import annotations

from typing import Any
from fastapi import Request


def resolve_identity_from_form_or_query(request: Request, form) -> tuple[str, str]:
    session_id = str(
        form.get("user_id")
        or form.get("session_id")
        or request.query_params.get("user_id")
        or request.query_params.get("session_id")
        or "default_session"
    )
    profile_user_id = str(form.get("real_user_id") or request.query_params.get("real_user_id") or session_id)
    return session_id, profile_user_id


def resolve_character_pack_id_from_payload(payload: dict[str, Any]) -> str:
    for key in ("character_pack_id", "characterPackId", "character_pack"):
        value = str((payload or {}).get(key) or "").strip()
        if value:
            return value
    return ""


def resolve_character_pack_id_from_form_or_query(request: Request, form) -> str:
    for key in ("character_pack_id", "characterPackId", "character_pack"):
        value = str(form.get(key) or request.query_params.get(key) or "").strip()
        if value:
            return value
    return ""
