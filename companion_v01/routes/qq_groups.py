"""Owner-only settings UI routes for per-group QQ preferences; no dialogue reads or QQ sends."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from companion_v01.channels.qq.validation import _safe_character_pack_id
from companion_v01.configuration.overrides import SettingOverrideError, set_override

_GROUP = re.compile(r"[1-9][0-9]{0,19}\Z")
_ATTENTION_MODES = frozenset({"off", "engaged", "adaptive"})
_GROUP_LIST_TIMEOUT_SECONDS = 1
_GROUP_LIST_TTL_SECONDS = 60.0
_GROUP_LIST_MIN_RETRY_SECONDS = 10.0
_GROUP_LIST_BACKOFF_SECONDS = 300.0


def _normalize_attention_mode(raw: Any, *, default: str = "engaged") -> str:
    token = str(raw or "").strip().lower()
    return token if token in _ATTENTION_MODES else default


def build_qq_groups_router(*, runtime: Any) -> APIRouter:
    router = APIRouter()
    gateway = getattr(runtime, "qq_gateway", None)
    engine = runtime.engine
    group_names: dict[str, str] = {}
    group_names_at = 0.0
    group_names_attempt_at = 0.0
    names_lock = asyncio.Lock()

    def response(data: dict[str, Any], status: int = 200) -> JSONResponse:
        return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})

    def authorize(request: Request) -> JSONResponse | None:
        auth = runtime.admin_write_auth.authorize(request)
        return None if auth.ok else response({"ok": False, "reason": auth.reason}, auth.status_code)

    def default_attention_mode() -> str:
        return _normalize_attention_mode(
            getattr(runtime.config_module, "QQ_GROUP_ATTENTION_MODE", "engaged"),
            default="engaged",
        )

    def default_character_pack_id() -> str:
        if gateway is not None:
            prefs = getattr(gateway, "_preferences", None)
            if prefs is not None:
                return _safe_character_pack_id(prefs.default_character_pack_id)
        return _safe_character_pack_id(getattr(runtime.config_module, "QQ_CHARACTER_PACK_ID", ""))

    def defaults_snapshot() -> dict[str, Any]:
        return {
            "attentionMode": default_attention_mode(),
            "visionEnabled": True,
            "emotionEnabled": True,
            "characterPackId": default_character_pack_id(),
        }

    async def refresh_group_names(*, fresh: bool = False) -> bool:
        """Fetch group display names from OneBot with fast timeout and dead-gateway backoff."""
        nonlocal group_names, group_names_at, group_names_attempt_at
        if gateway is None or getattr(gateway, "_onebot_transport", None) is None:
            return False
        async with names_lock:
            now = time.monotonic()
            since_success = now - group_names_at
            waited = now - group_names_attempt_at
            should_fetch = (
                fresh
                or group_names_at <= 0.0
                or (since_success >= _GROUP_LIST_TTL_SECONDS and waited >= _GROUP_LIST_MIN_RETRY_SECONDS)
            )
            if not fresh and now < group_names_attempt_at:
                should_fetch = False
            if should_fetch:
                group_names_attempt_at = now
                try:
                    result = await asyncio.to_thread(
                        gateway._onebot_transport.call,
                        "get_group_list",
                        timeout=_GROUP_LIST_TIMEOUT_SECONDS,
                    )
                    items = result.data.get("items") if isinstance(result.data, dict) else None
                    if result.ok and isinstance(items, list):
                        group_names = {
                            str(row.get("group_id")): str(row.get("group_name") or "")[:160]
                            for row in items
                            if isinstance(row, dict) and _GROUP.fullmatch(str(row.get("group_id") or ""))
                        }
                        group_names_at = time.monotonic()
                    else:
                        group_names_attempt_at = time.monotonic() + _GROUP_LIST_BACKOFF_SECONDS
                except Exception:
                    group_names_attempt_at = time.monotonic() + _GROUP_LIST_BACKOFF_SECONDS
            return group_names_at > 0.0 and (time.monotonic() - group_names_at) < _GROUP_LIST_TTL_SECONDS

    async def list_session_group_ids() -> set[str]:
        store = getattr(engine, "store", None)
        getter = getattr(store, "list_qq_group_session_candidates", None)
        if not callable(getter):
            return set()
        try:
            candidates = await asyncio.to_thread(getter)
        except Exception:
            return set()
        found: set[str] = set()
        for session_id in candidates or ():
            group = str(session_id or "").removeprefix("qq_group_shared_")
            if _GROUP.fullmatch(group):
                found.add(group)
        return found

    async def list_available_characters() -> list[dict[str, str]]:
        service = getattr(engine, "desktop_pet_character_resources", None)
        listing = getattr(service, "list_character_packs", None)
        if not callable(listing):
            return []
        try:
            raw_items = await asyncio.to_thread(listing)
        except Exception:
            return []
        packs: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in raw_items if isinstance(raw_items, list) else ():
            if not isinstance(item, dict):
                continue
            pack_id = _safe_character_pack_id(item.get("pack_id") or item.get("id"))
            if not pack_id or pack_id in seen:
                continue
            seen.add(pack_id)
            name = str(item.get("name") or item.get("app_name") or pack_id).strip()[:80]
            packs.append({"id": pack_id, "name": name or pack_id})
        return packs

    def build_group_dto(group_id: str, *, default_mode: str) -> dict[str, Any]:
        prefs = getattr(gateway, "_preferences", None) if gateway is not None else None
        session_key = f"qq_group_shared_{group_id}"
        if prefs is None:
            return {
                "groupId": group_id,
                "name": group_names.get(group_id, ""),
                "attentionMode": default_mode,
                "attentionModeOverride": None,
                "visionEnabled": True,
                "emotionEnabled": True,
                "characterPackId": default_character_pack_id(),
                "characterPackOverride": None,
                "privateMemoryEnabled": False,
                "hasCustomSettings": False,
            }
        attention_override = prefs.get_group_attention_mode_override(group_id)
        attention_mode = prefs.resolve_group_attention_mode(group_id, default=default_mode)
        vision_enabled = prefs.is_group_vision_enabled(group_id)
        emotion_enabled = prefs.is_group_emotion_enabled(group_id)
        with prefs._character_pack_lock:
            has_char_override = session_key in prefs.character_pack_overrides
            raw_char_override = prefs.character_pack_overrides.get(session_key)
        char_override = _safe_character_pack_id(raw_char_override) if has_char_override else None
        effective_char = prefs.resolve_character_pack_id(session_key)
        private_memory_enabled = prefs.private_memory_policy(group_id)[0]
        has_custom = (
            attention_override is not None
            or not vision_enabled
            or not emotion_enabled
            or char_override is not None
        )
        return {
            "groupId": group_id,
            "name": group_names.get(group_id, ""),
            "attentionMode": attention_mode,
            "attentionModeOverride": attention_override,
            "visionEnabled": vision_enabled,
            "emotionEnabled": emotion_enabled,
            "characterPackId": effective_char,
            "characterPackOverride": char_override,
            "privateMemoryEnabled": private_memory_enabled,
            "hasCustomSettings": has_custom,
        }

    async def collect_known_group_ids(*, fresh: bool = False) -> tuple[set[str], bool]:
        names_available = await refresh_group_names(fresh=fresh)
        session_ids = await list_session_group_ids()
        prefs = getattr(gateway, "_preferences", None) if gateway is not None else None
        override_ids = prefs.group_override_ids() if prefs is not None else set()
        return session_ids | set(group_names) | override_ids, names_available

    @router.get("/control-center/qq-groups")
    async def read_groups(request: Request) -> JSONResponse:
        denied = authorize(request)
        if denied is not None:
            return denied
        fresh = str(request.query_params.get("fresh") or "").strip().lower() in {"1", "true", "yes"}
        try:
            group_ids, names_available = await collect_known_group_ids(fresh=fresh)
            characters = await list_available_characters()
        except Exception:
            return response({"ok": False, "reason": "qq_group_settings_read_failed"}, 503)
        defaults = defaults_snapshot()
        default_mode = str(defaults["attentionMode"])
        items = [build_group_dto(gid, default_mode=default_mode) for gid in group_ids]
        items.sort(key=lambda item: (0 if item["hasCustomSettings"] else 1, int(item["groupId"])))
        return response(
            {
                "ok": True,
                "status": "available",
                "botId": str(getattr(runtime, "bot_id", "") or ""),
                "qqAvailable": gateway is not None,
                "qqEnabled": bool(getattr(gateway, "bridge_enabled", False)) if gateway is not None else False,
                "groupNamesAvailable": names_available,
                "defaults": defaults,
                "availableCharacters": characters,
                "groups": items,
            }
        )

    @router.post("/control-center/qq-groups/defaults")
    async def save_defaults(request: Request) -> JSONResponse:
        denied = authorize(request)
        if denied is not None:
            return denied
        try:
            payload = await request.json()
        except Exception:
            payload = None
        if not isinstance(payload, dict) or "attentionMode" not in payload:
            return response({"ok": False, "reason": "invalid_qq_group_defaults"}, 400)
        raw_mode = payload.get("attentionMode")
        if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in _ATTENTION_MODES:
            return response({"ok": False, "reason": "invalid_attention_mode"}, 400)
        mode = raw_mode.strip().lower()
        try:
            await asyncio.to_thread(
                set_override,
                runtime.config_module,
                runtime.settings_override_store,
                key="QQ_GROUP_ATTENTION_MODE",
                raw_value=mode,
            )
        except SettingOverrideError as exc:
            return response({"ok": False, "reason": exc.reason}, 400)
        except Exception:
            return response({"ok": False, "reason": "qq_group_defaults_save_failed"}, 500)
        return response({"ok": True, "status": "applied", "defaults": defaults_snapshot()})

    @router.post("/control-center/qq-groups/{group_id}")
    async def save_group(group_id: str, request: Request) -> JSONResponse:
        denied = authorize(request)
        if denied is not None:
            return denied
        if gateway is None or getattr(gateway, "_preferences", None) is None:
            return response({"ok": False, "reason": "qq_not_configured"}, 503)
        if not _GROUP.fullmatch(group_id):
            return response({"ok": False, "reason": "invalid_group_id"}, 400)
        try:
            payload = await request.json()
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            return response({"ok": False, "reason": "invalid_group_setting"}, 400)

        reset = payload.get("reset", False)
        if not isinstance(reset, bool):
            return response({"ok": False, "reason": "invalid_group_setting"}, 400)
        allow_manual = payload.get("allowManual", False)
        if not isinstance(allow_manual, bool):
            return response({"ok": False, "reason": "invalid_group_setting"}, 400)

        has_attention = "attentionMode" in payload
        has_vision = "visionEnabled" in payload
        has_emotion = "emotionEnabled" in payload
        has_character = "characterPackId" in payload
        if not reset and not (has_attention or has_vision or has_emotion or has_character):
            return response({"ok": False, "reason": "empty_group_setting"}, 400)

        attention_arg: Any = ...
        if not reset and has_attention:
            raw_att = payload.get("attentionMode")
            if raw_att is None:
                attention_arg = None
            elif isinstance(raw_att, str):
                token = raw_att.strip().lower()
                if token in {"", "default"}:
                    attention_arg = "default"
                elif token in _ATTENTION_MODES:
                    attention_arg = token
                else:
                    return response({"ok": False, "reason": "invalid_attention_mode"}, 400)
            else:
                return response({"ok": False, "reason": "invalid_attention_mode"}, 400)

        vision_arg: Any = ...
        if not reset and has_vision:
            if not isinstance(payload.get("visionEnabled"), bool):
                return response({"ok": False, "reason": "invalid_vision_setting"}, 400)
            vision_arg = payload["visionEnabled"]

        emotion_arg: Any = ...
        if not reset and has_emotion:
            if not isinstance(payload.get("emotionEnabled"), bool):
                return response({"ok": False, "reason": "invalid_emotion_setting"}, 400)
            emotion_arg = payload["emotionEnabled"]

        character_arg: Any = ...
        if not reset and has_character:
            raw_char = payload.get("characterPackId")
            if raw_char is None:
                character_arg = None
            elif isinstance(raw_char, str):
                token = raw_char.strip()
                if not token or token.lower() == "default":
                    character_arg = "default"
                else:
                    safe_pack = _safe_character_pack_id(token)
                    if not safe_pack:
                        return response({"ok": False, "reason": "invalid_character_pack_id"}, 400)
                    available = await list_available_characters()
                    if available:
                        valid_ids = {item["id"] for item in available}
                        default_pack = default_character_pack_id()
                        if default_pack:
                            valid_ids.add(default_pack)
                        if safe_pack not in valid_ids:
                            return response({"ok": False, "reason": "unknown_character_pack"}, 400)
                    character_arg = safe_pack
            else:
                return response({"ok": False, "reason": "invalid_character_pack_id"}, 400)

        try:
            known_ids, _ = await collect_known_group_ids()
        except Exception:
            return response({"ok": False, "reason": "qq_group_settings_read_failed"}, 503)
        if not allow_manual and group_id not in known_ids:
            return response({"ok": False, "reason": "unknown_qq_group"}, 404)

        default_mode = default_attention_mode()
        try:
            ok = await asyncio.to_thread(
                gateway._preferences.update_group_preferences,
                group_id,
                default_attention_mode=default_mode,
                attention_mode=attention_arg,
                vision_enabled=vision_arg,
                emotion_enabled=emotion_arg,
                character_pack_id=character_arg,
                reset=reset,
            )
        except Exception:
            ok = False
        if not ok:
            return response({"ok": False, "reason": "qq_group_preference_save_failed"}, 500)

        return response(
            {
                "ok": True,
                "status": "applied",
                "defaults": defaults_snapshot(),
                "group": build_group_dto(group_id, default_mode=default_mode),
            }
        )

    return router


__all__ = ["build_qq_groups_router"]
