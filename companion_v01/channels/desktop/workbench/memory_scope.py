"""Read-only desktop Journal identity and authorized conversation directory."""
from __future__ import annotations

import re
import time

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.conversation.targets import is_service_domain
from companion_v01.tools.contracts import ToolExecutionContext


_GROUP_SELECTOR = re.compile(r"group:[1-9][0-9]{0,19}\Z")
_NON_DESKTOP_PREFIXES = ("qq_", "subagent_")


class JournalReadError(ValueError):
    """A fixed public HTTP reason; never construct it from provider exception text."""

    def __init__(self, status_code: int, reason: str):
        super().__init__(reason)
        self.status_code = status_code
        self.reason = reason


def journal_context(workbench, scope, agent_id) -> ToolExecutionContext:
    """Bind authenticated desktop coordinates and an existing working session, if selected."""
    if is_service_domain(scope.character) or any(key.startswith(_NON_DESKTOP_PREFIXES)
                                                for key in (scope.profile, scope.session)):
        raise JournalReadError(400, "workbench_scope_required")
    try:
        record = workbench.sessions.require(scope, agent_id)
    except ValueError:
        raise JournalReadError(404, "subagent_not_found") from None

    agent = None
    if record is not None:
        agent = AgentSessionScope(
            agent_id=agent_id, label=str(record["job"].payload.get("label") or "当前会话"),
            parent_profile_user_id=scope.profile, parent_session_id=scope.session,
            parent_character_pack_id=scope.character, conversation_ref=scope.conversation_ref,
        )
    else:
        existing = workbench.engine.store.get_session(scope.profile, scope.session)
        if existing and existing.get("character_pack_id") not in (None, "", scope.character):
            raise JournalReadError(404, "session_character_mismatch")

    # scope() issues this signed desktop reference after HTTP authentication.
    # No query-supplied origin data is copied into the memory policy context.
    # Working sessions do not need the role's desktop-private proof.
    request_context = {"_memory_desktop_ref": scope.conversation_ref} if agent is None else {}
    return ToolExecutionContext(scope.profile, scope.session, int(time.time()), {},
        character_pack_id=scope.character, client_mode="desktop_pet", request_context=request_context,
        agent_session=agent, result_consumer="program")


def _entry(conversation, name):
    return {"conversation": conversation, "display_name": name, "current": conversation == "current"}


def read_conversations(workbench, scope, agent_id):
    context = journal_context(workbench, scope, agent_id)
    policy = getattr(workbench.engine, "memory_read_policy", None)
    manager = getattr(workbench.engine, "memcore_manager", None)
    if policy is None or not (getattr(manager, "enabled", False) and getattr(manager, "available", False)):
        return {"ok": True, "status": "unavailable", "items": []}
    if context.agent_session is not None:
        return {"ok": True, "status": "ready", "items": [_entry("current", context.agent_session.label)]}

    conversations = []
    cursor = ""
    while True:
        page = policy.list_conversations(context=context, cursor=cursor, limit=50)
        if not page.get("ok"):
            return {"ok": True, "status": "unavailable", "items": []}
        for item in page["items"]:
            if item["current"]:
                selector = "current"
            elif _GROUP_SELECTOR.fullmatch(item["conversation"]):
                selector = item["conversation"]
            else:
                # The read-only desktop DTO has no separate master selector.
                continue
            conversations.append(_entry(selector, item["display_name"]))
        next_cursor = page.get("next_cursor")
        if not next_cursor:
            break
        if next_cursor == cursor:
            return {"ok": True, "status": "unavailable", "items": []}
        cursor = next_cursor
    return {"ok": True, "status": "ready", "items": conversations}
