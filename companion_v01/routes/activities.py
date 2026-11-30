"""Authenticated local management of host-owned role activities."""
import asyncio
import json
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..activities.service import normalize_management_call


def build_role_activity_router(*, service, admin_auth):
    router = APIRouter()

    async def handle(request, *, write):
        authorization = admin_auth.authorize(request)
        if not authorization.ok:
            return JSONResponse({"ok": False, "reason": authorization.reason}, status_code=authorization.status_code)
        if service is None:
            return JSONResponse({"ok": False, "reason": "activity_runtime_unavailable"}, status_code=503)
        try:
            if not write:
                character = request.query_params.get("character_pack_id", "").strip()
                if not character:
                    raise ValueError("activity_character_required")
                result = await asyncio.to_thread(service.status, character)
            else:
                raw = await request.body()
                if len(raw) > 8192:
                    raise ValueError("activity_request_too_large")
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise ValueError("activity_request_invalid")
                character = body.pop("character_pack_id", "")
                request_id = body.pop("request_id", "")
                if not isinstance(character, str) or not character.strip():
                    raise ValueError("activity_character_required")
                if not isinstance(request_id, str) or len(request_id) > 200:
                    raise ValueError("activity_request_id_invalid")
                request_id = request_id or uuid.uuid4().hex
                normalized = normalize_management_call(body)
                if normalized is None:
                    raise ValueError("activity_request_invalid")
                result = await asyncio.to_thread(service.manage, character, request_id=request_id, **normalized)
            return JSONResponse(result, status_code=200 if result.get("ok") else 409)
        except (ValueError, UnicodeDecodeError) as exc:
            reason = str(exc) if not isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)) else "activity_request_invalid"
            return JSONResponse({"ok": False, "reason": reason}, status_code=400)

    @router.get("/admin/activities/bilibili")
    async def status(request: Request):
        return await handle(request, write=False)

    @router.post("/admin/activities/bilibili")
    async def manage(request: Request):
        return await handle(request, write=True)

    return router
