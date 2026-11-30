"""Turn context parsing helpers extracted from engine.py.

Pure functions that extract profile/session/character/client metadata
from a turn payload without referencing engine internals.
"""

from __future__ import annotations


def resolve_payload_character_pack_id(payload):
    from companion_v01.conversation.targets import trusted_target
    target = trusted_target(payload)
    if target is not None:
        return target.memory_domain
    for key in ("character_pack_id", "characterPackId", "character_pack"):
        value = str((payload or {}).get(key) or "").strip()
        if value:
            return value
    current_visual = (payload or {}).get("current_visual")
    if isinstance(current_visual, dict):
        for key in ("character_pack_id", "characterPackId", "character_pack"):
            value = str(current_visual.get(key) or "").strip()
            if value:
                return value
        character = current_visual.get("character")
        if isinstance(character, dict):
            for key in ("character_pack_id", "characterPackId", "character_pack", "pack_id"):
                value = str(character.get(key) or "").strip()
                if value:
                    return value
    return ""


def resolve_turn_actor(payload):
    source = payload if isinstance(payload, dict) else {}
    stable_id = str(source.get("actor_stable_id") or "").strip()
    if not stable_id:
        return "", ""
    display_name = str(source.get("actor_display_name") or "").strip()
    return stable_id[:160], display_name[:160]


def coerce_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
    return None


def is_transient_user_turn(payload):
    turn_kind = str(payload.get("turn_kind") or payload.get("client_turn_kind") or "").strip().lower()
    return bool(payload.get("transient_user_message")) or turn_kind in {
        "desktop_pet_proactive",
        "proactive",
    }


def build_transient_user_record(*, user_message, now_ts, date_label, time_of_day):
    return {
        "source_id": "",
        "role": "user",
        "content": user_message,
        "timestamp": now_ts,
        "date_label": date_label,
        "time_of_day": time_of_day,
        "semantic_tags": [],
    }
