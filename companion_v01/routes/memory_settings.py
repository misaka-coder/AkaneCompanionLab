"""Owner-only settings UI; no dialogue reads, writes, or QQ command delivery."""
from __future__ import annotations

import asyncio
import os
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from companion_v01.configuration.catalog import MEMORY_RESTART_KEYS
from companion_v01.configuration.memcore_profiles import (
    MemcoreProfilesError,
    baseline_memcore_profiles,
    build_context_profiles_snapshot,
)
from companion_v01.configuration.overrides import coerce_value
from ..store import normalize_character_pack_id

_GROUP = re.compile(r"[1-9][0-9]{0,19}\Z")

# The known-group scan reads a 199k-row chat_messages table in this instance
# (~0.6-1.8s). The answer changes only when a new group speaks, so a stale result
# is served immediately and refreshed in the background; an explicit refresh
# (fresh=1) waits for the scan and skips the cache.
_SESSIONS_TTL_SECONDS = 300.0
# A dead QQ gateway used to hold the whole page for the full action timeout.
# A healthy local one answers in milliseconds, so fail fast and report names off.
_GROUP_LIST_TIMEOUT_SECONDS = 1
# After a failed attempt the gateway is given a few minutes before the next try:
# it is off on this host, and every attempt otherwise costs the page its timeout.
_GROUP_LIST_BACKOFF_SECONDS = 300.0


def build_memory_settings_router(*, runtime):
    router = APIRouter()
    gateway = runtime.qq_gateway
    engine = runtime.engine
    group_names = {}
    group_names_at = 0.0
    group_names_attempt_at = 0.0
    names_lock = asyncio.Lock()
    sessions_cache = {"at": 0.0, "character": "", "sessions": frozenset(), "refreshing": False}

    def response(data, status=200):
        return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})

    def authorize(request):
        auth = runtime.admin_write_auth.authorize(request)
        return None if auth.ok else response({"ok": False, "reason": auth.reason}, auth.status_code)

    async def scan_sessions(character):
        found = {}
        after = ""
        # Indexed metadata only, bounded pages; never scan or render dialogue bodies.
        for _ in range(100):
            rows = await asyncio.to_thread(engine.store.list_trusted_qq_group_sessions,
                                           character_pack_id=character, after_session_id=after, limit=100)
            for row in rows:
                group = row["session_id"].removeprefix("qq_group_shared_")
                if _GROUP.fullmatch(group):
                    found[group] = True
            if len(rows) < 100:
                break
            after = rows[-1]["session_id"]
        return frozenset(found)

    async def quick_sessions(character):
        """Same answer as scan_sessions, from the small session table.

        chat_messages has no index on character_pack_id, so the authoritative scan
        walks the whole message table (~200k rows here, seconds when the pages are
        not cached yet). chat_sessions has one row per session, so reading the group
        ids there and confirming a handful of them is nearly free. A group whose
        messages exist but whose session row is missing would be skipped here, which
        is why the caller still reconciles with the full scan in the background.
        """
        candidates = await asyncio.to_thread(engine.store.list_qq_group_session_candidates)
        found = {}
        for session_id in candidates:
            rows = await asyncio.to_thread(engine.store.list_trusted_qq_group_sessions,
                                           character_pack_id=character,
                                           exact_session_id=session_id, limit=1)
            if not rows:
                continue
            group = session_id.removeprefix("qq_group_shared_")
            if _GROUP.fullmatch(group):
                found[group] = True
        return frozenset(found)

    async def refresh_sessions_in_background(character):
        """Re-scan without making the page wait; failures keep the last known set."""
        if sessions_cache["refreshing"]:
            return
        sessions_cache["refreshing"] = True
        try:
            sessions = await scan_sessions(character)
            sessions_cache.update({"at": time.monotonic(), "character": character, "sessions": sessions})
        except Exception:
            pass  # The page keeps serving the previous answer; the next visit retries.
        finally:
            sessions_cache["refreshing"] = False

    async def refresh_group_names():
        """Ask the gateway for group names; True when the last answer is still fresh."""
        nonlocal group_names, group_names_at, group_names_attempt_at
        if gateway is None:
            return False
        async with names_lock:
            since_success = time.monotonic() - group_names_at
            waited = time.monotonic() - group_names_attempt_at
            if since_success >= 60 and waited >= 10:
                group_names_attempt_at = time.monotonic()
                try:
                    result = await asyncio.to_thread(
                        gateway._onebot_transport.call, "get_group_list",
                        timeout=_GROUP_LIST_TIMEOUT_SECONDS)
                    items = result.data.get("items") if isinstance(result.data, dict) else None
                    if result.ok and isinstance(items, list):
                        group_names = {str(row.get("group_id")): str(row.get("group_name") or "")[:160]
                                       for row in items if isinstance(row, dict)
                                       and _GROUP.fullmatch(str(row.get("group_id") or ""))}
                        group_names_at = time.monotonic()
                    else:
                        group_names_attempt_at = time.monotonic() + _GROUP_LIST_BACKOFF_SECONDS
                except Exception:
                    # Persisted consent and trusted history remain usable offline;
                    # stop paying the timeout on every visit while it is down.
                    group_names_attempt_at = time.monotonic() + _GROUP_LIST_BACKOFF_SECONDS
            return time.monotonic() - group_names_at < 60

    async def known_groups(character, fresh=False):
        # A healthy gateway answers names in milliseconds, so awaiting keeps the
        # first view readable; the backoff above keeps a dead one from costing every
        # visit its timeout.
        names_available = await refresh_group_names()
        same_character = sessions_cache["character"] == character
        age = time.monotonic() - sessions_cache["at"]
        usable = bool(sessions_cache["sessions"]) and same_character
        if usable and not fresh:
            sessions = sessions_cache["sessions"]
            if age >= _SESSIONS_TTL_SECONDS:
                asyncio.create_task(refresh_sessions_in_background(character))
        else:
            # Recompute, but never with a 9s full-table scan: the small session table
            # plus a per-candidate confirmation gives the same answer in milliseconds,
            # and the authoritative scan still runs behind the request. An empty
            # prefilter is not trusted, because an older database can hold messages
            # whose session row is missing.
            sessions = await quick_sessions(character) or await scan_sessions(character)
            sessions_cache.update({"at": time.monotonic(), "character": character, "sessions": sessions})
            asyncio.create_task(refresh_sessions_in_background(character))
        preferences = gateway._preferences if gateway is not None else None
        receivers = preferences.private_memory_receivers() if preferences is not None else {}
        groups = set(sessions) | set(group_names) | set(receivers)
        return [{"groupId": group, "name": group_names.get(group, ""),
                 "enabled": preferences.private_memory_policy(group)[0] if preferences is not None else False,
                 "hasCharacterMemory": group in sessions}
                for group in sorted(groups, key=int)], names_available

    @router.get("/control-center/memory-settings")
    async def read(request: Request):
        denied = authorize(request)
        if denied is not None:
            return denied
        character = normalize_character_pack_id(request.query_params.get("character_pack_id")
                                               or getattr(runtime.config_module, "QQ_CHARACTER_PACK_ID", ""))
        try:
            saved = await asyncio.to_thread(runtime.settings_override_store.load)
            # Validate persisted values with the same startup policy, without hiding read failures.
            overrides = {key: coerce_value(key, saved[key]) for key in MEMORY_RESTART_KEYS if key in saved}
            settings = [{"key": key, "current": bool(getattr(runtime.config_module, key, False)),
                         "desired": overrides.get(key, bool(getattr(runtime.config_module, key, False))),
                         "pendingRestart": overrides.get(key, getattr(runtime.config_module, key, False))
                         != getattr(runtime.config_module, key, False)} for key in sorted(MEMORY_RESTART_KEYS)]
            # "重新读取" in the settings page passes fresh=1 so a user-initiated
            # refresh really re-scans instead of answering from the 30s cache.
            fresh = str(request.query_params.get("fresh") or "").strip().lower() in {"1", "true", "yes"}
            groups, names_available = await known_groups(character, fresh=fresh)
        except Exception:
            return response({"ok": False, "reason": "memory_settings_read_failed"}, 503)
        policy = getattr(engine, "owner_private_policy", None)
        mirror = getattr(engine, "owner_private_group_memory", None)
        manager = getattr(engine, "memcore_manager", None)
        current_profiles = (
            getattr(runtime, "memcore_context_profiles", None)
            or getattr(engine, "memcore_context_profiles", None)
            or baseline_memcore_profiles(runtime.config_module)
        )
        profiles_store = (
            getattr(runtime, "memcore_profiles_store", None)
            or getattr(engine, "memcore_profiles_store", None)
        )
        context_profiles = await asyncio.to_thread(
            build_context_profiles_snapshot,
            current=current_profiles,
            store=profiles_store,
            config_source=runtime.config_module,
        )
        return response({"ok": True, "status": "available", "botId": runtime.bot_id,
                         "characterPackId": character, "processId": os.getpid(), "settings": settings,
                         "contextProfiles": context_profiles,
                         "groups": groups, "groupNamesAvailable": names_available,
                         "qqAvailable": gateway is not None,
                         "privateMemoryReady": bool(policy and policy.enabled and policy.master_qq
                                                    and manager and manager.available and manager.backend == "memcore"),
                         "groupMemoryRunning": bool(mirror and mirror.enabled)})

    @router.post("/control-center/memory-settings/context-profiles")
    async def save_context_profiles(request: Request):
        denied = authorize(request)
        if denied is not None:
            return denied
        profiles_store = (
            getattr(runtime, "memcore_profiles_store", None)
            or getattr(engine, "memcore_profiles_store", None)
        )
        if profiles_store is None:
            return response({"ok": False, "status": "unavailable", "reason": "memcore_profiles_store_unavailable"}, 503)
        try:
            payload = await request.json()
        except Exception:
            return response({"ok": False, "status": "invalid_json", "reason": "invalid_json"}, 400)
        if not isinstance(payload, dict):
            return response({"ok": False, "status": "invalid_payload", "reason": "invalid_payload"}, 400)
        try:
            if payload.get("reset") is True:
                await asyncio.to_thread(profiles_store.reset, config_source=runtime.config_module)
            else:
                await asyncio.to_thread(profiles_store.save, payload, config_source=runtime.config_module)
        except MemcoreProfilesError as exc:
            return response({"ok": False, "status": exc.reason, "reason": exc.reason, "detail": exc.detail}, 400)
        except Exception:
            return response({"ok": False, "status": "save_failed", "reason": "memcore_profiles_save_failed"}, 500)
        current_profiles = (
            getattr(runtime, "memcore_context_profiles", None)
            or getattr(engine, "memcore_context_profiles", None)
            or baseline_memcore_profiles(runtime.config_module)
        )
        snapshot = await asyncio.to_thread(
            build_context_profiles_snapshot,
            current=current_profiles,
            store=profiles_store,
            config_source=runtime.config_module,
        )
        return response(
            {
                "ok": True,
                "status": "saved",
                "pendingRestart": bool(snapshot.get("pendingRestart")),
                "contextProfiles": snapshot,
            }
        )

    @router.post("/control-center/memory-settings/groups/{group_id}")
    async def save_group(group_id: str, request: Request):
        denied = authorize(request)
        if denied is not None:
            return denied
        if gateway is None:
            return response({"ok": False, "reason": "qq_not_configured"}, 503)
        try:
            payload = await request.json()
        except Exception:
            payload = None
        if not _GROUP.fullmatch(group_id) or not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
            return response({"ok": False, "reason": "invalid_group_setting"}, 400)
        character = normalize_character_pack_id(payload.get("characterPackId")
                                               or getattr(runtime.config_module, "QQ_CHARACTER_PACK_ID", ""))
        try:
            groups, _ = await known_groups(character)
        except Exception:
            return response({"ok": False, "reason": "memory_settings_read_failed"}, 503)
        if not any(group["groupId"] == group_id for group in groups):
            return response({"ok": False, "reason": "unknown_qq_group"}, 404)
        try:
            ok = await asyncio.to_thread(gateway._preferences.set_private_memory_enabled, group_id, payload["enabled"])
        except Exception:
            ok = False
        if not ok:
            return response({"ok": False, "reason": "private_memory_preference_save_failed"}, 500)
        enabled, generation = gateway._preferences.private_memory_policy(group_id)
        return response({"ok": True, "status": "applied", "groupId": group_id,
                         "enabled": enabled, "generation": generation})

    return router
