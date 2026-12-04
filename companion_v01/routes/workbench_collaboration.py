"""Desktop owner's collaboration rooms and read-only P2P views for one Bot."""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictStr, StringConstraints, model_validator
from pydantic_core import PydanticCustomError
from starlette.exceptions import HTTPException as StarletteHTTPException

from companion_v01.channels.desktop.auth import DesktopConversationAuth
from companion_v01.collaboration.models import MAX_JS_INT, MAX_PAGE_SIZE, CollaborationError
from .desktop_pet import desktop_artifact_file_response

if TYPE_CHECKING:
    from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
    from companion_v01.collaboration.service import CollaborationService


_PREFIX = "/workbench/collaboration"
_OWNER = "master"
_NO_STORE = {"Cache-Control": "no-store"}
_ATTACHMENTS_UNAVAILABLE = "collaboration_attachments_unavailable"
_P2P_INPUT_ERRORS = {
    "p2p_limit_invalid", "p2p_cursor_invalid", "p2p_range_invalid",
    "p2p_thread_ref_invalid", "p2p_message_ref_invalid",
}

_Selector = Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                            min_length=1, max_length=256, pattern=r"^[^\x00]+$")]
_Cursor = Annotated[str, Field(min_length=1, max_length=4096)]
_After = Annotated[int, Field(ge=0, le=MAX_JS_INT)]


class _ScopeFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: _Selector
    character_pack_id: _Selector
    real_user_id: _Selector = _OWNER


class _Page(_ScopeFields):
    limit: Annotated[int, Field(ge=1, le=MAX_PAGE_SIZE)] = 50


class _CursorPage(_Page):
    cursor: _Cursor | None = None


class _CatalogPage(_CursorPage):
    include_archived: bool = False


class _RoomMessagesPage(_CursorPage):
    after_seq: _After | None = None


class _RoomWakesPage(_Page):
    after_seq: _After | None = None


class _P2PMessagesPage(_Page):
    thread_ref: StrictStr | None = None
    before_id: Annotated[int, Field(ge=1, le=MAX_JS_INT)] | None = None
    after_id: _After | None = None


class _Mutation(_ScopeFields):
    request_id: StrictStr


class _CreateRoom(_Mutation):
    title: StrictStr
    announcement: StrictStr = ""
    participants: tuple[StrictStr, ...] = ()


class _RevisionMutation(_Mutation):
    expected_revision: Annotated[int, Field(strict=True, ge=1, le=MAX_JS_INT)]


class _RoomAction(_RevisionMutation):
    action: Literal["set_announcement", "archive", "dissolve"]
    announcement: StrictStr | None = None


class _InviteMembers(_RevisionMutation):
    participants: tuple[StrictStr, ...]


class _PostMessage(_Mutation):
    body: StrictStr
    wake_policy: Literal["all", "sync"] = "all"
    mentions: tuple[StrictStr, ...] = ()
    reply_to_seq: Annotated[int, Field(strict=True, ge=1, le=MAX_JS_INT)] | None = None
    artifact_handles: list[StrictStr] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def reject_unsupported_attachments(cls, data):
        if isinstance(data, dict) and data.keys() & {"attachment_ids", "attachments"}:
            raise PydanticCustomError(_ATTACHMENTS_UNAVAILABLE, "Collaboration attachments are not available")
        return data


class _WakeMembers(_Mutation):
    membership_ids: list[StrictStr]
    order: StrictStr = "parallel"
    body: StrictStr = ""


class _ErrorResponse(BaseModel):
    detail: str


def _error(status: int, reason: str) -> JSONResponse:
    return JSONResponse({"detail": reason}, status_code=status, headers=_NO_STORE)


def _p2p_call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except ValueError as exc:
        reason = str(exc)
        if reason not in _P2P_INPUT_ERRORS:
            raise
        raise HTTPException(422, reason) from exc


def build_workbench_collaboration_router(
    *, service: DesktopWorkbench, collaboration: CollaborationService | None, auth: DesktopConversationAuth,
) -> APIRouter:
    class _AuthorizedRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()

            async def authorized(request: Request):
                decision = auth.authorize(request)
                if not decision.ok:
                    return _error(decision.status_code, decision.reason)
                if collaboration is None:
                    return _error(503, "collaboration_unavailable")
                try:
                    response = await handler(request)
                except CollaborationError as exc:
                    return _error(exc.status_code, exc.reason)
                except RequestValidationError as exc:
                    # Don't reflect rejected message bodies, credentials or opaque refs.
                    reason = "collaboration_request_invalid"
                    if any(error["type"] == _ATTACHMENTS_UNAVAILABLE for error in exc.errors()):
                        reason = _ATTACHMENTS_UNAVAILABLE
                    return _error(422, reason)
                except StarletteHTTPException as exc:
                    response = await http_exception_handler(request, exc)
                response.headers.update(_NO_STORE)
                return response

            return authorized

    router = APIRouter(prefix=_PREFIX, route_class=_AuthorizedRoute,
                       responses={422: {"model": _ErrorResponse, "description": "Invalid collaboration request"}})

    def resolved_scope(data: _ScopeFields):
        # The checked desktop credential is Bot-wide for the owner. Coordinates
        # select a physical desk session (including a new one); they cannot
        # assert identity, change channel, or supply an authorization/space key.
        if data.real_user_id != _OWNER:
            raise HTTPException(403, "desktop_owner_required")
        return service.scope({"real_user_id": _OWNER, "user_id": data.user_id,
                              "character_pack_id": data.character_pack_id})

    def principal(data: _ScopeFields):
        return collaboration.desktop_principal(resolved_scope(data))

    # Synchronous handlers let FastAPI run the scoped SQLite calls off the event loop.
    @router.get("/participants")
    def participants(query: Annotated[_CatalogPage, Query()]):
        return collaboration.list_participants(principal(query), cursor=query.cursor,
            limit=query.limit, include_archived=query.include_archived)

    @router.get("/rooms")
    def rooms(query: Annotated[_CatalogPage, Query()]):
        return collaboration.list_rooms(principal(query), cursor=query.cursor,
            limit=query.limit, include_archived=query.include_archived)

    @router.post("/rooms")
    def create_room(data: _CreateRoom):
        return collaboration.create_room(principal(data), request_id=data.request_id,
            title=data.title, announcement=data.announcement, participants=data.participants)

    @router.get("/rooms/{room_id}")
    def room(room_id: str, query: Annotated[_ScopeFields, Query()]):
        return collaboration.get_room(principal(query), room_id)

    @router.post("/rooms/{room_id}/action")
    def room_action(room_id: str, data: _RoomAction):
        owner = principal(data)
        fields = dict(request_id=data.request_id, expected_revision=data.expected_revision)
        if data.action == "set_announcement":
            if data.announcement is None:
                raise HTTPException(422, "collaboration_announcement_required")
            return collaboration.set_announcement(owner, room_id, announcement=data.announcement, **fields)
        if "announcement" in data.model_fields_set:
            raise HTTPException(422, "collaboration_announcement_not_allowed")
        if data.action == "archive":
            return collaboration.archive_room(owner, room_id, **fields)
        return collaboration.dissolve_room(owner, room_id, **fields)

    @router.post("/rooms/{room_id}/members")
    def invite_members(room_id: str, data: _InviteMembers):
        return collaboration.invite_members(principal(data), room_id, request_id=data.request_id,
            expected_revision=data.expected_revision, participants=data.participants)

    @router.post("/rooms/{room_id}/members/{membership_id}/remove")
    def remove_member(room_id: str, membership_id: str, data: _RevisionMutation):
        return collaboration.remove_member(principal(data), room_id, membership_id,
            request_id=data.request_id, expected_revision=data.expected_revision)

    @router.get("/rooms/{room_id}/messages")
    def read_messages(room_id: str, query: Annotated[_RoomMessagesPage, Query()]):
        return collaboration.read_messages(principal(query), room_id, cursor=query.cursor,
            after_seq=query.after_seq, limit=query.limit)

    @router.post("/rooms/{room_id}/messages")
    def post_message(room_id: str, data: _PostMessage):
        scope = resolved_scope(data)
        return collaboration.post_message(
            collaboration.desktop_principal(scope),
            room_id,
            request_id=data.request_id,
            body=data.body,
            mentions=data.mentions,
            wake_policy=data.wake_policy,
            reply_to_seq=data.reply_to_seq,
            artifact_handles=data.artifact_handles,
            conversation_ref=scope.conversation_ref,
        )

    @router.post("/rooms/{room_id}/wake")
    def wake_members(room_id: str, data: _WakeMembers):
        return collaboration.wake_members(
            principal(data),
            room_id,
            request_id=data.request_id,
            membership_ids=data.membership_ids,
            order=data.order,
            body=data.body,
        )

    @router.get("/rooms/{room_id}/wakes")
    def list_wakes(room_id: str, query: Annotated[_RoomWakesPage, Query()]):
        return collaboration.list_wakes(
            principal(query),
            room_id,
            after_seq=query.after_seq,
            limit=query.limit,
        )

    @router.get("/rooms/{room_id}/resources/{grant_ref}/content")
    async def resource_content(room_id: str, grant_ref: str, query: Annotated[_ScopeFields, Query()]):
        owner = principal(query)
        resolved = await asyncio.to_thread(collaboration.resolve_artifact_grant, owner, room_id, grant_ref)
        response = await desktop_artifact_file_response(
            engine=service.engine,
            kind=resolved["kind"],
            handle=resolved["handle"],
            item=resolved["item"],
            path=resolved["path"],
            media_type=resolved["media_type"],
            file_name=resolved["file_name"],
        )
        response.headers.update({
            **_NO_STORE,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        })
        return response

    @router.get("/p2p/threads")
    def p2p_threads(query: Annotated[_CursorPage, Query()]):
        key = principal(query).space_key
        return {"ok": True, **_p2p_call(collaboration.p2p.list_threads, key,
                                       cursor=query.cursor, limit=query.limit)}

    @router.get("/p2p/messages")
    def p2p_messages(query: Annotated[_P2PMessagesPage, Query()]):
        key = principal(query).space_key
        return {"ok": True, **_p2p_call(collaboration.p2p.list_messages, key, thread_ref=query.thread_ref,
            before_id=query.before_id, after_id=query.after_id, limit=query.limit)}

    @router.get("/p2p/messages/{message_ref}")
    def p2p_message(message_ref: str, query: Annotated[_ScopeFields, Query()]):
        key = principal(query).space_key
        message = _p2p_call(collaboration.p2p.get_message, key, message_ref)
        if message is None:
            raise HTTPException(404, "p2p_message_not_found")
        return {"ok": True, "message": message}

    return router
