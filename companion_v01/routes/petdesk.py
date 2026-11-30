from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from companion_v01.channels.desktop.petdesk.audio import (
    _PetdeskAudioRegistry,
    add_petdesk_audio_resource,
    attach_petdesk_tts_audio,
    synthesize_petdesk_audio,
)
from companion_v01.channels.desktop.petdesk.contracts import clean_text
from companion_v01.channels.desktop.petdesk.presentation import build_petdesk_display_envelope, serialize_petdesk_sse
from companion_v01.channels.desktop.petdesk.requests import _character_pack_id_from_request, build_akane_turn_payload
from companion_v01.channels.desktop.petdesk.resources import build_petdesk_health_payload, build_petdesk_resource_bundle
from companion_v01.host.security.deployment import AdminWriteAuth


LogEvent = Callable[..., None]


def build_petdesk_router(
    *,
    engine: Any,
    config_module: Any = None,
    tts_client: Any = None,
    settings: Any = None,
    character_resources: Any = None,
    runtime_metrics: Any = None,
    public_guard: Any = None,
    log_event: LogEvent | None = None,
    capability_config_base_dir: str | None = None,
    route_prefix: str = "",
    admin_auth: Any = None,
) -> APIRouter:
    # Transitional bridge for petdesk-runtime; see docs/petdesk_akane_bridge_m32.md before extending it.
    # Only /pet/turn runs a model turn under a caller-supplied identity, so it is the authorized route.
    # Read-only resource routes stay open; audio URLs are unguessable per-turn capability tokens.
    turn_auth = admin_auth or AdminWriteAuth.local_compatibility()
    router = APIRouter()
    audio_registry = _PetdeskAudioRegistry(
        ttl_seconds=_coerce_int_config(
            getattr(config_module, "PETDESK_AUDIO_TTL_SECONDS", None),
            default=600,
            minimum=30,
            maximum=3600,
        ),
        max_items=_coerce_int_config(
            getattr(config_module, "PETDESK_AUDIO_MAX_ITEMS", None),
            default=80,
            minimum=1,
            maximum=500,
        ),
        route_prefix=route_prefix,
    )

    def _character_resources() -> Any:
        return (
            character_resources
            if character_resources is not None
            else getattr(engine, "desktop_pet_character_resources", None)
        )

    @router.get("/pet/health")
    async def pet_health(request: Request) -> JSONResponse:
        character_pack_id = _character_pack_id_from_request(request)
        payload = build_petdesk_health_payload(
            _character_resources(),
            character_pack_id,
            route_prefix=route_prefix,
        )
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @router.get("/pet/snapshot")
    async def pet_snapshot(request: Request) -> JSONResponse:
        character_pack_id = _character_pack_id_from_request(request)
        bundle = build_petdesk_resource_bundle(_character_resources(), character_pack_id)
        manifest = _manifest_for_bundle(bundle.character_pack_id)
        envelope = build_petdesk_display_envelope(
            {},
            bundle=bundle,
            resource_manifest=manifest,
            fallback_speech="我在，petdesk runtime 已连接。",
        )
        return JSONResponse(envelope, headers={"Cache-Control": "no-store"})

    @router.get("/pet/resource-manifest")
    async def pet_resource_manifest(request: Request) -> JSONResponse:
        character_pack_id = _character_pack_id_from_request(request)
        bundle = build_petdesk_resource_bundle(_character_resources(), character_pack_id)
        return JSONResponse(bundle.runtime_manifest, headers={"Cache-Control": "no-store"})

    @router.get("/audio/petdesk/{audio_token}")
    async def petdesk_audio_content(audio_token: str) -> Response:
        item = audio_registry.get(audio_token)
        if item is None:
            return JSONResponse(
                {"ok": False, "status": "error", "reason": "petdesk_audio_not_found"},
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )
        return Response(
            content=item.audio,
            media_type=item.media_type,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/pet/turn")
    async def pet_turn(request: Request):
        started_at = time.perf_counter()
        decision = turn_auth.authorize(request)
        if not decision.ok:
            _observe("pet_turn", started_at=started_at, ok=False)
            return JSONResponse(
                {"ok": False, "status": "error", "reason": decision.reason or "admin_auth_required"},
                status_code=decision.status_code,
                headers={"Cache-Control": "no-store"},
            )
        try:
            payload = await request.json()
        except Exception:
            _observe("pet_turn", started_at=started_at, ok=False)
            return JSONResponse(
                {
                    "ok": False,
                    "status": "error",
                    "reason": "invalid_json",
                    "message": "/pet/turn payload must be valid JSON.",
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        if not isinstance(payload, dict):
            _observe("pet_turn", started_at=started_at, ok=False)
            return JSONResponse(
                {
                    "ok": False,
                    "status": "error",
                    "reason": "invalid_payload",
                    "message": "/pet/turn payload must be a JSON object.",
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        if not clean_text(payload.get("text")):
            _observe("pet_turn", started_at=started_at, ok=False)
            return JSONResponse(
                {
                    "ok": False,
                    "status": "error",
                    "reason": "empty_text",
                    "message": "/pet/turn text is required.",
                },
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )

        guard_decision = _try_acquire_guard()
        if not bool(getattr(guard_decision, "allowed", True)):
            _observe("pet_turn", started_at=started_at, ok=False)
            reason = clean_text(getattr(guard_decision, "reason", "")) or "busy"
            message = clean_text(getattr(guard_decision, "message", "")) or "当前体验人数较多，请稍后再试。"
            _log("petdesk_guard_blocked", reason=reason)
            return JSONResponse(
                {
                    "ok": False,
                    "status": "error",
                    "reason": reason,
                    "message": message,
                },
                status_code=429,
                headers={"Cache-Control": "no-store"},
            )

        query_params = dict(request.query_params)
        akane_payload = build_akane_turn_payload(
            payload,
            query_params=query_params,
            character_resources=_character_resources(),
        )
        bundle = build_petdesk_resource_bundle(_character_resources(), akane_payload.get("character_pack_id"))
        manifest = _manifest_for_bundle(bundle.character_pack_id)
        runtime_manifest = copy.deepcopy(bundle.runtime_manifest)
        turn_id = clean_text(payload.get("turnId"))

        async def _stream():
            ok = False
            try:
                yield serialize_petdesk_sse("resource_manifest", runtime_manifest)
                frame = await asyncio.to_thread(engine.process_turn, akane_payload)
                envelope = build_petdesk_display_envelope(
                    frame if isinstance(frame, dict) else {},
                    bundle=bundle,
                    resource_manifest=manifest,
                    turn_id=turn_id,
                    fallback_speech="我这边暂时没有可以显示的回复。",
                )
                yield serialize_petdesk_sse("display", envelope)
                ok = True
                audio_result = await synthesize_petdesk_audio(
                    engine=engine,
                    observe=_observe,
                    log_event=_log,
                    envelope=envelope,
                    akane_payload=akane_payload,
                )
                if audio_result is not None:
                    audio_handle, audio_url = audio_registry.put(
                        audio_result.audio,
                        media_type=audio_result.media_type,
                    )
                    audio_manifest = copy.deepcopy(runtime_manifest)
                    if add_petdesk_audio_resource(
                        audio_manifest,
                        audio_handle=audio_handle,
                        url=audio_url,
                        route_prefix=route_prefix,
                    ) and attach_petdesk_tts_audio(envelope, audio_handle=audio_handle):
                        runtime_manifest.update(audio_manifest)
                        yield serialize_petdesk_sse("resource_manifest", runtime_manifest)
                        yield serialize_petdesk_sse("display", envelope)
                _log(
                    "petdesk_turn_complete",
                    session_id=str(akane_payload.get("user_id") or ""),
                    character_pack_id=str(akane_payload.get("character_pack_id") or ""),
                )
            except Exception:
                yield serialize_petdesk_sse(
                    "error",
                    {
                        "reason": "akane_turn_failed",
                        "payload": {"retryable": True},
                    },
                )
                _log("petdesk_turn_error", session_id=str(akane_payload.get("user_id") or ""))
            finally:
                _release_guard(guard_decision)
                _observe("pet_turn", started_at=started_at, ok=ok)
                yield "event: done\ndata: {}\n\n"

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )


    def _manifest_for_bundle(character_pack_id: str) -> Any:
        resources = _character_resources()
        getter = getattr(resources, "get_manifest", None)
        if not callable(getter) or not character_pack_id:
            return None
        try:
            return getter(character_pack_id)
        except Exception:
            return None

    def _try_acquire_guard() -> Any:
        if public_guard is None or not hasattr(public_guard, "try_acquire"):
            return _AllowedGuardDecision()
        try:
            return public_guard.try_acquire()
        except Exception:
            return _AllowedGuardDecision()

    def _release_guard(decision: Any) -> None:
        if not bool(getattr(decision, "acquired", False)):
            return
        if public_guard is None or not hasattr(public_guard, "release"):
            return
        try:
            public_guard.release()
        except Exception:
            return

    def _observe(name: str, *, started_at: float, ok: bool) -> None:
        observer = getattr(runtime_metrics, "observe_request", None)
        if not callable(observer):
            return
        try:
            observer(name, duration_ms=(time.perf_counter() - started_at) * 1000, ok=ok)
        except Exception:
            return

    def _log(event: str, **fields: object) -> None:
        if log_event is None:
            return
        try:
            log_event(event, **fields)
        except Exception:
            return

    return router


class _AllowedGuardDecision:
    allowed = True
    acquired = False
    reason = ""
    message = ""


def _coerce_int_config(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(float(value))
    except Exception:
        number = default
    return max(minimum, min(maximum, number))
