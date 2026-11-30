"""Cross-turn goal lifecycle and validation; storage stays in the host MemoryStore."""
from __future__ import annotations

import time
from typing import Any

from ..store import MemoryStore, normalize_character_pack_id

GOAL_STATUSES = frozenset({"active", "paused", "blocked", "complete", "cancelled"})
TERMINAL_STATUSES = frozenset({"complete", "cancelled"})
TEXT_FIELDS = frozenset({"objective", "completion_criteria", "progress", "next_step", "blocker"})
CHANGE_FIELDS = TEXT_FIELDS | {"status", "checklist"}
MAX_GOAL_TEXT_LENGTH = 4000
MAX_CHECKLIST_ITEMS = 100
MAX_CHECKLIST_TEXT_LENGTH = 1000
MAX_GOAL_ID_LENGTH = 80


def _scope(*, profile_user_id: str, session_id: str, character_pack_id: str = "") -> dict:
    for name, value in (("profile_user_id", profile_user_id), ("session_id", session_id)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"invalid_{name}")
    if not isinstance(character_pack_id, str):
        raise ValueError("invalid_character_pack_id")
    pack_id = normalize_character_pack_id(character_pack_id)
    if character_pack_id.strip() and not pack_id:
        raise ValueError("invalid_character_pack_id")
    return dict(profile_user_id=profile_user_id, session_id=session_id, character_pack_id=pack_id)


def _positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"invalid_{name}")
    return value


def _timestamp(value: int | None) -> int:
    if value is None:
        return int(time.time())
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError("invalid_timestamp")
    return value


def _goal_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_GOAL_ID_LENGTH:
        raise ValueError("invalid_goal_id")
    return value.strip()


def _changes(changes: Any) -> dict:
    if not isinstance(changes, dict) or not changes or changes.keys() - CHANGE_FIELDS:
        raise ValueError("invalid_changes")
    result = {}
    for name, value in changes.items():
        if name in TEXT_FIELDS:
            if (not isinstance(value, str) or len(value) > MAX_GOAL_TEXT_LENGTH
                    or (name == "objective" and not value.strip())):
                raise ValueError(f"invalid_{name}")
            result[name] = value.strip()
        elif name == "status":
            if not isinstance(value, str) or value not in GOAL_STATUSES:
                raise ValueError("invalid_status")
            result[name] = value
        elif value is None:
            result[name] = None
        else:
            if not isinstance(value, list) or len(value) > MAX_CHECKLIST_ITEMS:
                raise ValueError("invalid_checklist")
            items = []
            for item in value:
                if (not isinstance(item, dict) or set(item) != {"text", "done"}
                        or not isinstance(item["text"], str) or not item["text"].strip()
                        or len(item["text"]) > MAX_CHECKLIST_TEXT_LENGTH
                        or type(item["done"]) is not bool):
                    raise ValueError("invalid_checklist")
                items.append({"text": item["text"].strip(), "done": item["done"]})
            result[name] = items
    return result


class GoalService:
    """Shared model/UI authority, scoped only by caller-supplied trusted coordinates.

    This service does not infer identity, arm execution, or interpret checklist ticks
    as completion. Explicit paused -> active authorization belongs to the caller.
    Reads reject invalid arguments with ValueError; writes return operation receipts.
    """

    def __init__(self, *, store: MemoryStore):
        self.store = store

    def get_current(self, *, profile_user_id: str, session_id: str, character_pack_id: str = "") -> dict | None:
        return self.store.get_current_goal(**_scope(profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id))

    def get(self, goal_id: str, *, profile_user_id: str, session_id: str, character_pack_id: str = "") -> dict | None:
        return self.store.get_goal(_goal_id(goal_id), **_scope(profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id))

    def get_revision(self, goal_id: str, revision: int, *, profile_user_id: str,
                     session_id: str, character_pack_id: str = "") -> dict | None:
        _positive_int(revision, "revision")
        if revision > 2**63 - 1:
            raise ValueError("invalid_revision")
        return self.store.get_goal_revision(_goal_id(goal_id), revision,
            **_scope(profile_user_id=profile_user_id, session_id=session_id,
                     character_pack_id=character_pack_id))

    def list_goals(self, limit: int = 20, *, offset: int = 0, profile_user_id: str, session_id: str,
                   character_pack_id: str = "") -> list:
        _positive_int(limit, "limit")
        if limit > 100:
            raise ValueError("invalid_limit")
        if type(offset) is not int or not 0 <= offset <= 2**63 - 1:
            raise ValueError("invalid_offset")
        return self.store.list_goals(limit=limit, offset=offset, **_scope(profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id))

    def create(self, objective: str, completion_criteria: str = "", progress: str = "",
               next_step: str = "", checklist: list | None = None, *, timestamp: int | None = None,
               profile_user_id: str, session_id: str, character_pack_id: str = "") -> dict:
        try:
            scope = _scope(profile_user_id=profile_user_id, session_id=session_id,
                           character_pack_id=character_pack_id)
            fields = _changes(dict(objective=objective, completion_criteria=completion_criteria,
                                   progress=progress, next_step=next_step, blocker="", checklist=checklist,
                                   status="active"))
            ts = _timestamp(timestamp)
        except ValueError as exc:
            return {"ok": False, "status": "invalid", "reason": str(exc)}
        return self.store.create_goal(fields=fields, timestamp=ts, **scope)

    def update(self, goal_id: str, expected_revision: int, changes: dict, *,
               timestamp: int | None = None, profile_user_id: str, session_id: str,
               character_pack_id: str = "") -> dict:
        try:
            scope = _scope(profile_user_id=profile_user_id, session_id=session_id,
                           character_pack_id=character_pack_id)
            goal_id = _goal_id(goal_id)
            _positive_int(expected_revision, "revision")
            if expected_revision >= 2**63 - 1:
                raise ValueError("invalid_revision")
            fields = _changes(changes)
            # A terminal result has no pending work by default. Explicit values
            # remain historical notes; they never reopen or arm a closed goal.
            if fields.get("status") in TERMINAL_STATUSES:
                fields.setdefault("next_step", "")
                fields.setdefault("blocker", "")
            ts = _timestamp(timestamp)
        except ValueError as exc:
            return {"ok": False, "status": "invalid", "reason": str(exc)}
        current = self.store.get_goal(goal_id, **scope)
        if current is None:
            return {"ok": False, "status": "not_found", "reason": "goal_not_found"}
        if current["revision"] != expected_revision:
            return {"ok": False, "status": "revision_conflict", "reason": "goal_revision_conflict", "goal": current}
        if current["status"] in TERMINAL_STATUSES:
            return {"ok": False, "status": "terminal", "reason": "goal_is_terminal", "goal": current}
        return self.store.update_goal(goal_id, expected_revision=expected_revision, changes=fields,
                                      timestamp=ts, **scope)
