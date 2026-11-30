"""Map an already verified turn scope to care body, relation and account keys."""
from __future__ import annotations

import json
from typing import Any, TYPE_CHECKING

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext

if TYPE_CHECKING:
    from companion_v01.conversation.private.scope import PrivateTurnScope


def shared_desktop_account(scope: PrivateTurnScope | None, character_pack_id: str) -> dict[str, Any]:
    if scope and scope.shared and scope.character == character_pack_id:
        return {"shared_account": True, "relation_user_id": f"qq:{scope.policy.master_qq}"}
    return {}


def care_conversation_id(
    scope: PrivateTurnScope | None,
    profile_user_id: str,
    session_id: str,
    *,
    desktop: bool,
) -> str:
    if scope and scope.shared and (scope.profile, scope.session) == (profile_user_id, session_id):
        return "master"
    if desktop:
        return "desktop:" + json.dumps(
            [profile_user_id, session_id or profile_user_id],
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return session_id or profile_user_id


def care_relation_user_id(
    scope: PrivateTurnScope | None,
    payload: dict[str, Any],
    client_context: ClientProtocolContext | None,
    *,
    profile_user_id: str,
) -> str:
    if scope and scope.shared:
        return f"qq:{scope.policy.master_qq}"
    if client_context is not None and client_context.effective_mode == ClientMode.QQ_TEXT:
        delivery = payload.get("qq_delivery_context") if isinstance(payload, dict) else {}
        if isinstance(delivery, dict):
            qq_user_id = str(delivery.get("user_id") or "").strip()
            if qq_user_id and qq_user_id != "0":
                return f"qq:{qq_user_id}"
        return f"qq:{profile_user_id}"
    return str(profile_user_id or "master")
