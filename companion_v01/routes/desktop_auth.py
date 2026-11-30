"""HTTP issuance endpoint for desktop conversation credentials."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from companion_v01.channels.desktop.auth import DesktopConversationAuth


def build_desktop_conversation_auth_router(auth: DesktopConversationAuth) -> APIRouter:
    router = APIRouter()

    @router.post("/control-center/desktop-chat-session")
    async def create_desktop_chat_session(request: Request):
        decision = auth.admin.authorize(request)
        if not decision.ok:
            return JSONResponse({"ok": False, "reason": decision.reason}, status_code=decision.status_code,
                                headers={"Cache-Control": "no-store"})
        return JSONResponse(auth.issue(), headers={"Cache-Control": "no-store"})

    return router
