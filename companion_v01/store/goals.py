"""Scoped goal SQL, atomic compare-and-swap and immutable revision snapshots."""
from __future__ import annotations

import json
import uuid


_SCOPE_SQL = "profile_user_id = ? AND session_id = ? AND character_pack_id = ?"


def _scope_values(profile_user_id: str, session_id: str, character_pack_id: str) -> tuple:
    return profile_user_id, session_id, character_pack_id


def _goal_record(row) -> dict | None:
    if row is None:
        return None
    result = dict(row)
    result["checklist"] = json.loads(result.pop("checklist_json"))
    return result


def _save_revision(conn, goal: dict) -> None:
    conn.execute(
        "INSERT INTO goal_revisions (goal_id, revision, snapshot_json) VALUES (?, ?, ?)",
        (goal["goal_id"], goal["revision"], json.dumps(goal, ensure_ascii=False)),
    )


class GoalStoreMixin:
    """Persistence only. Call GoalService for validated lifecycle operations."""

    def get_current_goal(self, *, profile_user_id: str, session_id: str,
                         character_pack_id: str = "") -> dict | None:
        with self._connect() as conn:
            return _goal_record(conn.execute(
                f"SELECT * FROM goals WHERE {_SCOPE_SQL} ORDER BY rowid DESC LIMIT 1",
                _scope_values(profile_user_id, session_id, character_pack_id),
            ).fetchone())

    def get_goal(self, goal_id: str, *, profile_user_id: str, session_id: str,
                 character_pack_id: str = "") -> dict | None:
        with self._connect() as conn:
            return _goal_record(conn.execute(
                f"SELECT * FROM goals WHERE goal_id = ? AND {_SCOPE_SQL}",
                (goal_id, *_scope_values(profile_user_id, session_id, character_pack_id)),
            ).fetchone())

    def list_goals(self, *, limit: int = 20, offset: int = 0, profile_user_id: str,
                   session_id: str, character_pack_id: str = "") -> list:
        with self._connect() as conn:
            return [_goal_record(row) for row in conn.execute(
                f"SELECT * FROM goals WHERE {_SCOPE_SQL} ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (*_scope_values(profile_user_id, session_id, character_pack_id), limit, offset),
            )]

    def get_goal_revision(self, goal_id: str, revision: int, *, profile_user_id: str,
                          session_id: str, character_pack_id: str = "") -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT r.snapshot_json FROM goal_revisions r JOIN goals g ON g.goal_id = r.goal_id "
                "WHERE g.goal_id = ? AND r.revision = ? AND g.profile_user_id = ? "
                "AND g.session_id = ? AND g.character_pack_id = ?",
                (goal_id, revision, *_scope_values(profile_user_id, session_id, character_pack_id)),
            ).fetchone()
            return json.loads(row["snapshot_json"]) if row else None

    def create_goal(self, *, fields: dict, timestamp: int, profile_user_id: str,
                    session_id: str, character_pack_id: str = "") -> dict:
        scope = _scope_values(profile_user_id, session_id, character_pack_id)
        with self._connect() as conn:
            # SQLite serializes across Store instances/processes, not just Python threads.
            conn.execute("BEGIN IMMEDIATE")
            current = _goal_record(conn.execute(
                f"SELECT * FROM goals WHERE {_SCOPE_SQL} AND status IN ('active', 'paused', 'blocked')",
                scope,
            ).fetchone())
            if current:
                return {"ok": False, "status": "conflict", "reason": "current_goal_exists", "goal": current}
            goal = dict(goal_id=f"goal_{uuid.uuid4().hex}", profile_user_id=profile_user_id,
                        session_id=session_id, character_pack_id=character_pack_id,
                        **fields, revision=1, created_at=timestamp, updated_at=timestamp)
            conn.execute(
                "INSERT INTO goals (goal_id, profile_user_id, session_id, character_pack_id, "
                "objective, completion_criteria, progress, next_step, blocker, checklist_json, status, "
                "revision, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (goal["goal_id"], *scope, goal["objective"], goal["completion_criteria"], goal["progress"],
                 goal["next_step"], goal["blocker"], json.dumps(goal["checklist"], ensure_ascii=False),
                 goal["status"], 1, timestamp, timestamp),
            )
            _save_revision(conn, goal)
            return {"ok": True, "status": "created", "goal": goal}

    def update_goal(self, goal_id: str, *, expected_revision: int, changes: dict,
                    timestamp: int, profile_user_id: str, session_id: str,
                    character_pack_id: str = "") -> dict:
        scope = _scope_values(profile_user_id, session_id, character_pack_id)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _goal_record(conn.execute(
                f"SELECT * FROM goals WHERE goal_id = ? AND {_SCOPE_SQL}", (goal_id, *scope),
            ).fetchone())
            if current is None:
                return {"ok": False, "status": "not_found", "reason": "goal_not_found"}
            if current["revision"] != expected_revision:
                return {"ok": False, "status": "revision_conflict", "reason": "goal_revision_conflict", "goal": current}
            goal = {**current, **changes, "revision": expected_revision + 1, "updated_at": timestamp}
            conn.execute(
                "UPDATE goals SET objective = ?, completion_criteria = ?, progress = ?, next_step = ?, "
                "blocker = ?, checklist_json = ?, status = ?, revision = ?, updated_at = ? "
                f"WHERE goal_id = ? AND revision = ? AND {_SCOPE_SQL}",
                (goal["objective"], goal["completion_criteria"], goal["progress"], goal["next_step"],
                 goal["blocker"], json.dumps(goal["checklist"], ensure_ascii=False), goal["status"],
                 goal["revision"], timestamp, goal_id, expected_revision, *scope),
            )
            _save_revision(conn, goal)
            return {"ok": True, "status": "updated", "goal": goal}
