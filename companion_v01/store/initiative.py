"""Initiative rule persistence: scoped rules, edge state and fire bookkeeping.

Every read and write carries the trusted conversation coordinates: the private
MemCore namespace, the character pack and the client channel. A rule written on
the desktop is therefore neither listed nor woken by the QQ scheduler.

This file stores rules and their last evaluation state. It never evaluates
triggers, never requests a turn and never sends anything.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Iterable, Sequence

from .json_utils import safe_json_loads


RULE_STATES = ("armed", "fired", "cancelled", "expired")
PENDING_OUTCOME = "pending"
SETTLED_OUTCOMES = ("spoke", "silent", "completed", "failed", "superseded", "lost")


def _unlatched_edge_json(raw: str) -> str:
    state = safe_json_loads(raw, fallback={})
    state = dict(state) if isinstance(state, dict) else {}
    latched = state.get("latched")
    state["latched"] = {str(key): False for key in latched} if isinstance(latched, dict) else {}
    return json.dumps(state, ensure_ascii=False, sort_keys=True)


class InitiativeStoreMixin:
    # -- rules -------------------------------------------------------------

    def create_initiative_rule(
        self,
        *,
        rule_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        channel: str,
        trigger: dict[str, Any],
        reason: str,
        intent: str = "",
        target: str = "chat",
        execution: dict[str, Any] | None = None,
        persistence: str = "once",
        due_at: int = 0,
        due_map: dict[str, int] | None = None,
        expires_at: int = 0,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        created_at = int(now_ts or time.time())
        edge_state = {"due": {str(key): int(value) for key, value in (due_map or {}).items()}}
        record = {
            "rule_id": str(rule_id),
            "profile_user_id": str(profile_user_id),
            "session_id": str(session_id),
            "character_pack_id": str(character_pack_id or ""),
            "channel": str(channel or "qq_private"),
            "trigger": dict(trigger),
            "reason": str(reason),
            "intent": str(intent or ""),
            "target": target,
            "execution": dict(execution or {}),
            "persistence": str(persistence),
            "state": "armed",
            "due_at": int(due_at or 0),
            "expires_at": int(expires_at or 0),
            "last_fired_at": 0,
            "fire_count": 0,
            "revision": 1,
            "edge_state": edge_state,
            "created_at": created_at,
            "updated_at": created_at,
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO initiative_rules (
                    rule_id, profile_user_id, session_id, character_pack_id, channel,
                    trigger_json, reason, intent, persistence, state, due_at,
                    expires_at, last_fired_at, fire_count, revision, edge_state_json,
                    created_at, updated_at, target, execution_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["rule_id"],
                    record["profile_user_id"],
                    record["session_id"],
                    record["character_pack_id"],
                    record["channel"],
                    json.dumps(record["trigger"], ensure_ascii=False, sort_keys=True),
                    record["reason"],
                    record["intent"],
                    record["persistence"],
                    record["state"],
                    record["due_at"],
                    record["expires_at"],
                    record["last_fired_at"],
                    record["fire_count"],
                    record["revision"],
                    json.dumps(edge_state, ensure_ascii=False, sort_keys=True),
                    record["created_at"],
                    record["updated_at"],
                    target,
                    json.dumps(record["execution"], sort_keys=True),
                ),
            )
        return record

    def list_initiative_rules(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        states: Iterable[str] | None = None,
        after: tuple[int, str] | None = None,
        limit: int = 50,
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        """Read a keyset page; scheduling is oldest first, note lookup can reverse it."""
        normalized_states = [str(state) for state in (states or RULE_STATES) if str(state) in RULE_STATES]
        if not normalized_states:
            return []
        placeholders = ",".join("?" for _ in normalized_states)
        clauses = [
            "profile_user_id = ?",
            "session_id = ?",
            "character_pack_id = ?",
            "channel = ?",
            f"state IN ({placeholders})",
        ]
        params: list[Any] = [
            str(profile_user_id),
            str(session_id),
            str(character_pack_id or ""),
            str(channel or "qq_private"),
            *normalized_states,
        ]
        if after is not None:
            comparison = "<" if newest_first else ">"
            clauses.append(f"(created_at {comparison} ? OR (created_at = ? AND rule_id {comparison} ?))")
            params.extend([int(after[0]), int(after[0]), str(after[1])])
        params.append(max(1, int(limit)))
        direction = "DESC" if newest_first else "ASC"
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM initiative_rules
                WHERE {" AND ".join(clauses)}
                ORDER BY created_at {direction}, rule_id {direction}
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._row_to_initiative_rule(dict(row)) for row in rows]

    def get_initiative_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        rule_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM initiative_rules
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                LIMIT 1
                """,
                (
                    str(rule_id),
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                ),
            ).fetchone()
        return self._row_to_initiative_rule(dict(row)) if row is not None else None

    def update_initiative_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        rule_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        trigger: dict[str, Any] | None = None,
        reason: str | None = None,
        intent: str | None = None,
        target: str | None = None,
        execution: dict[str, Any] | None = None,
        persistence: str | None = None,
        due_at: int | None = None,
        due_map: dict[str, int] | None = None,
        expires_at: int | None = None,
        state: str | None = None,
        reset_edge: bool = False,
        now_ts: int | None = None,
    ) -> dict[str, Any] | None:
        assignments: list[str] = []
        params: list[Any] = []
        if trigger is not None:
            assignments.append("trigger_json = ?")
            params.append(json.dumps(dict(trigger), ensure_ascii=False, sort_keys=True))
        if reason is not None:
            assignments.append("reason = ?")
            params.append(str(reason))
        if intent is not None:
            assignments.append("intent = ?")
            params.append(str(intent))
        if persistence is not None:
            assignments.append("persistence = ?")
            params.append(str(persistence))
        if target is not None:
            assignments.append("target = ?")
            params.append(target)
        if execution is not None:
            assignments.append("execution_json = ?")
            params.append(json.dumps(execution, sort_keys=True))
        if due_at is not None:
            assignments.append("due_at = ?")
            params.append(int(due_at))
        if expires_at is not None:
            assignments.append("expires_at = ?")
            params.append(int(expires_at))
        if state is not None:
            assignments.append("state = ?")
            params.append(str(state))
        if reset_edge:
            assignments.append("edge_state_json = ?")
            params.append(
                json.dumps(
                    {"due": {str(key): int(value) for key, value in (due_map or {}).items()}},
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        # Every edit invalidates a wake-up that was queued against the old rule.
        assignments.append("revision = revision + 1")
        assignments.append("updated_at = ?")
        params.append(int(now_ts or time.time()))
        coordinates = (
            str(rule_id), str(profile_user_id), str(session_id),
            str(character_pack_id or ""), str(channel or "qq_private"),
        )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not reset_edge:
                # Editing an unconsumed wake invalidates that attempt, not the
                # next crossing of the newly edited rule.
                pending_rule = conn.execute(
                    """SELECT edge_state_json FROM initiative_rules
                    WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                    AND character_pack_id = ? AND channel = ?
                    AND EXISTS (SELECT 1 FROM initiative_decisions
                        WHERE rule_id = initiative_rules.rule_id AND outcome = 'pending')""",
                    coordinates,
                ).fetchone()
                if pending_rule is not None:
                    assignments.append("edge_state_json = ?")
                    params.append(_unlatched_edge_json(pending_rule["edge_state_json"]))
            conn.execute(
                f"""
                UPDATE initiative_rules SET {", ".join(assignments)}
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                """,
                (*params, *coordinates),
            )
        return self.get_initiative_rule(
            profile_user_id=profile_user_id,
            session_id=session_id,
            rule_id=rule_id,
            character_pack_id=character_pack_id,
            channel=channel,
        )

    def save_initiative_rule_edge(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        rule_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        edge_state: dict[str, Any],
        expected_revision: int,
        due_at: int | None = None,
        now_ts: int | None = None,
    ) -> bool:
        """Persist a re-armed edge without changing what the rule means."""
        assignments = ["edge_state_json = ?", "updated_at = ?"]
        params: list[Any] = [
            json.dumps(dict(edge_state or {}), ensure_ascii=False, sort_keys=True),
            int(now_ts or time.time()),
        ]
        if due_at is not None:
            assignments.append("due_at = ?")
            params.append(int(due_at))
        params.extend(
            [
                str(rule_id),
                str(profile_user_id),
                str(session_id),
                str(character_pack_id or ""),
                str(channel or "qq_private"),
                int(expected_revision),
            ]
        )
        with self._connect() as conn:
            cursor = conn.execute(
                f"""
                UPDATE initiative_rules SET {", ".join(assignments)}
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                AND revision = ? AND state = 'armed'
                """,
                tuple(params),
            )
            return cursor.rowcount > 0

    def clear_initiative_rule_latch(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        rule_id: str,
        expected_revision: int,
        now_ts: int | None = None,
    ) -> bool:
        """Forget a crossing that never reached him.

        A failed wake-up must not consume the edge: while the condition stays
        true the rule would otherwise be latched forever and never retry.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            coordinates = (
                str(rule_id), str(profile_user_id), str(session_id),
                str(character_pack_id or ""), str(channel or "qq_private"), int(expected_revision),
            )
            record = conn.execute(
                """SELECT edge_state_json FROM initiative_rules
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ? AND revision = ? AND state = 'armed'""",
                coordinates,
            ).fetchone()
            if record is None:
                return False
            cursor = conn.execute(
                """
                UPDATE initiative_rules
                SET edge_state_json = ?, updated_at = ?
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                AND revision = ? AND state = 'armed'
                """,
                (
                    _unlatched_edge_json(record["edge_state_json"]),
                    int(now_ts or time.time()),
                    *coordinates,
                ),
            )
        return int(getattr(cursor, "rowcount", 0) or 0) > 0

    def mark_initiative_rule_fired(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        rule_id: str,
        next_due_at: int = 0,
        state: str = "armed",
        edge_state: dict[str, Any] | None = None,
        now_ts: int | None = None,
        character_pack_id: str = "",
        channel: str = "qq_private",
    ) -> dict[str, Any] | None:
        fired_at = int(now_ts or time.time())
        if state not in RULE_STATES:
            state = "armed"
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE initiative_rules
                SET state = ?, due_at = ?, last_fired_at = ?, fire_count = fire_count + 1,
                    edge_state_json = COALESCE(?, edge_state_json), updated_at = ?
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                """,
                (
                    state,
                    int(next_due_at or 0),
                    fired_at,
                    json.dumps(dict(edge_state), ensure_ascii=False, sort_keys=True)
                    if edge_state is not None
                    else None,
                    fired_at,
                    str(rule_id),
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                ),
            )
        return self.get_initiative_rule(
            profile_user_id=profile_user_id,
            session_id=session_id,
            rule_id=rule_id,
            character_pack_id=character_pack_id,
            channel=channel,
        )

    def cancel_initiative_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        rule_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        now_ts: int | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_initiative_rule(
            profile_user_id=profile_user_id,
            session_id=session_id,
            rule_id=rule_id,
            character_pack_id=character_pack_id,
            channel=channel,
        )
        if existing is None:
            return None
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE initiative_rules SET state = 'cancelled', updated_at = ?
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                """,
                (
                    int(now_ts or time.time()),
                    str(rule_id),
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                ),
            )
        existing["state"] = "cancelled"
        return existing

    def delete_initiative_rule(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        rule_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
    ) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                DELETE FROM initiative_rules
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                """,
                (
                    str(rule_id),
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                ),
            )
        return int(getattr(cursor, "rowcount", 0) or 0) > 0

    def expire_initiative_rules(self, *, now_ts: int | None = None, limit: int = 200) -> int:
        """Retire rules whose accepted lifetime has ended; they never wake again."""
        moment = int(now_ts or time.time())
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE initiative_rules SET state = 'expired', updated_at = ?
                WHERE state = 'armed' AND expires_at > 0 AND expires_at <= ?
                """,
                (moment, moment),
            )
        return int(getattr(cursor, "rowcount", 0) or 0)

    def _row_to_initiative_rule(self, row: dict[str, Any]) -> dict[str, Any]:
        trigger = safe_json_loads(row.get("trigger_json"), fallback={})
        edge_state = safe_json_loads(row.get("edge_state_json"), fallback={})
        return {
            "rule_id": str(row.get("rule_id") or ""),
            "profile_user_id": str(row.get("profile_user_id") or ""),
            "session_id": str(row.get("session_id") or ""),
            "character_pack_id": str(row.get("character_pack_id") or ""),
            "channel": str(row.get("channel") or "qq_private"),
            "trigger": trigger if isinstance(trigger, dict) else {},
            "reason": str(row.get("reason") or ""),
            "intent": str(row.get("intent") or ""),
            "target": str(row.get("target") or "chat"),
            "execution": safe_json_loads(row.get("execution_json"), fallback={}),
            "persistence": str(row.get("persistence") or "once"),
            "state": str(row.get("state") or "armed"),
            "due_at": int(row.get("due_at") or 0),
            "expires_at": int(row.get("expires_at") or 0),
            "last_fired_at": int(row.get("last_fired_at") or 0),
            "fire_count": int(row.get("fire_count") or 0),
            "revision": int(row.get("revision") or 1),
            "edge_state": edge_state if isinstance(edge_state, dict) else {},
            "created_at": int(row.get("created_at") or 0),
            "updated_at": int(row.get("updated_at") or 0),
        }

    # -- scopes ------------------------------------------------------------

    def list_initiative_scopes(
        self, *, limit: int = 100, after: tuple[str, str, str, str] | None = None
    ) -> list[dict[str, str]]:
        """Return the conversations that still hold at least one armed rule."""
        after_sql = (
            " AND (profile_user_id, session_id, character_pack_id, channel) > (?, ?, ?, ?)"
            if after is not None else ""
        )
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT profile_user_id, session_id, character_pack_id, channel
                FROM initiative_rules
                WHERE state = 'armed' {after_sql}
                GROUP BY profile_user_id, session_id, character_pack_id, channel
                ORDER BY profile_user_id ASC, session_id ASC, character_pack_id ASC, channel ASC
                LIMIT ?
                """,
                (*(after or ()), max(1, int(limit))),
            ).fetchall()
        return [
            {
                "profile_user_id": str(row["profile_user_id"] or ""),
                "session_id": str(row["session_id"] or ""),
                "character_pack_id": str(row["character_pack_id"] or ""),
                "channel": str(row["channel"] or "qq_private"),
            }
            for row in rows
        ]

    # -- switch ------------------------------------------------------------

    def get_initiative_enabled(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
    ) -> bool:
        """Return the per-conversation switch; an absent row means disabled."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT enabled FROM initiative_sessions
                WHERE profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                LIMIT 1
                """,
                (
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                ),
            ).fetchone()
        return bool(int(row["enabled"] or 0)) if row is not None else False

    def set_initiative_enabled(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        enabled: bool,
        now_ts: int | None = None,
    ) -> bool:
        moment = int(now_ts or time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO initiative_sessions (
                    profile_user_id, session_id, character_pack_id, channel, enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_user_id, session_id, character_pack_id, channel)
                DO UPDATE SET enabled = excluded.enabled, updated_at = excluded.updated_at
                """,
                (
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                    1 if enabled else 0,
                    moment,
                ),
            )
        return bool(enabled)

    # -- fires and decisions ----------------------------------------------

    def record_initiative_decision(
        self,
        *,
        rule_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        outcome: str,
        note: str = "",
        reason: str = "",
        item_id: str = "",
        execution: dict[str, Any] | None = None,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        record = {
            "decision_id": f"init_decision_{uuid.uuid4().hex}",
            "rule_id": str(rule_id),
            "profile_user_id": str(profile_user_id),
            "session_id": str(session_id),
            "character_pack_id": str(character_pack_id or ""),
            "channel": str(channel or "qq_private"),
            "outcome": str(outcome),
            "note": str(note or ""),
            "reason": str(reason or ""),
            "item_id": str(item_id or ""),
            "execution": dict(execution or {}),
            "created_at": int(now_ts or time.time()),
            "settled_at": 0 if str(outcome) == PENDING_OUTCOME else int(now_ts or time.time()),
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO initiative_decisions (
                    decision_id, rule_id, profile_user_id, session_id,
                    character_pack_id, channel, outcome, note, reason, item_id,
                    created_at, settled_at, execution_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["decision_id"],
                    record["rule_id"],
                    record["profile_user_id"],
                    record["session_id"],
                    record["character_pack_id"],
                    record["channel"],
                    record["outcome"],
                    record["note"],
                    record["reason"],
                    record["item_id"],
                    record["created_at"],
                    record["settled_at"],
                    json.dumps(record["execution"], sort_keys=True),
                ),
            )
        return record

    def attach_initiative_fire_item(
        self,
        *,
        decision_id: str,
        item_id: str,
        now_ts: int | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE initiative_decisions SET item_id = ? WHERE decision_id = ?",
                (str(item_id or ""), str(decision_id)),
            )

    def get_initiative_decision(self, decision_id: str, *, profile_user_id: str, session_id: str,
                                character_pack_id: str, channel: str = "qq_private") -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM initiative_decisions WHERE decision_id=? AND profile_user_id=? "
                "AND session_id=? AND character_pack_id=? AND channel=?",
                (decision_id, profile_user_id, session_id, character_pack_id, channel)).fetchone()
        if row is None:
            return None
        return {**dict(row), "execution": json.loads(row["execution_json"])}

    def pending_initiative_activities(self):
        """Only pre-upgrade independent activities need legacy Job reconciliation."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM initiative_decisions WHERE outcome='pending' AND "
                "json_extract(execution_json,'$.target') IN ('bilibili_browse','bilibili_notifications') "
                "AND COALESCE(json_extract(execution_json,'$.mode'),'') <> 'conversation' "
                "ORDER BY created_at,decision_id").fetchall()
        return [{**dict(row), "execution": json.loads(row["execution_json"])} for row in rows]

    def note_initiative_decision(self, *, decision_id: str, note: str) -> dict[str, Any] | None:
        """Annotate a pending wake; only its delivery can settle the attempt."""
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE initiative_decisions SET note = ? WHERE decision_id = ? AND outcome = 'pending'",
                (str(note)[:1000], str(decision_id)),
            )
            if updated.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM initiative_decisions WHERE decision_id = ?", (str(decision_id),)
            ).fetchone()
            return dict(row)

    def settle_initiative_fire(
        self,
        *,
        decision_id: str,
        rule_id: str,
        profile_user_id: str,
        session_id: str,
        outcome: str,
        expected_revision: int | None,
        character_pack_id: str = "",
        channel: str = "qq_private",
        note: str | None = None,
        rule_state: str = "armed",
        next_due_at: int = 0,
        edge_state: dict[str, Any] | None = None,
        now_ts: int | None = None,
    ) -> bool:
        """Settle an attempt once, without overwriting a later rule revision.

        Real delivery belongs in history even after an edit. Only the matching
        armed revision advances; failed/superseded/lost attempts return their
        unconsumed edge in this same transaction. Lost inbox items have no live
        payload revision, but remain the rule's sole pending attempt.
        """
        moment = int(now_ts or time.time())
        state = rule_state if rule_state in RULE_STATES else "armed"
        coordinates = (
            str(rule_id), str(profile_user_id), str(session_id),
            str(character_pack_id or ""), str(channel or "qq_private"),
        )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            closed = conn.execute(
                """
                UPDATE initiative_decisions
                SET outcome = ?,
                    note = CASE WHEN ? = 'silent' AND note <> '' THEN note ELSE COALESCE(?, note) END,
                    settled_at = ?
                WHERE decision_id = ? AND outcome = ?
                AND rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                """,
                (
                    str(outcome),
                    str(outcome),
                    None if note is None else str(note)[:1000],
                    moment,
                    str(decision_id),
                    PENDING_OUTCOME,
                    *coordinates,
                ),
            )
            if int(getattr(closed, "rowcount", 0) or 0) <= 0:
                return False
            revision_filter = " AND revision = ?" if expected_revision is not None else ""
            revision_params = (int(expected_revision),) if expected_revision is not None else ()
            current = conn.execute(
                """SELECT revision, edge_state_json FROM initiative_rules
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ? AND state = 'armed'""" + revision_filter,
                (*coordinates, *revision_params),
            ).fetchone()
            if current is None:
                return True
            if outcome not in {"spoke", "silent", "completed"}:
                conn.execute(
                    """UPDATE initiative_rules SET edge_state_json = ?, updated_at = ?
                    WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                    AND character_pack_id = ? AND channel = ? AND revision = ?""",
                    (_unlatched_edge_json(current["edge_state_json"]), moment, *coordinates, current["revision"]),
                )
                return True
            conn.execute(
                """
                UPDATE initiative_rules
                SET state = ?, due_at = ?, last_fired_at = ?, fire_count = fire_count + 1,
                    edge_state_json = COALESCE(?, edge_state_json), updated_at = ?
                WHERE rule_id = ? AND profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ?
                AND revision = ?
                """,
                (
                    state,
                    int(next_due_at or 0),
                    moment,
                    json.dumps(dict(edge_state), ensure_ascii=False, sort_keys=True)
                    if edge_state is not None
                    else None,
                    moment,
                    *coordinates,
                    current["revision"],
                ),
            )
        return True

    def list_initiative_decisions(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "",
        limit: int = 5,
        include_pending: bool = False,
    ) -> list[dict[str, Any]]:
        clauses = ["profile_user_id = ?", "session_id = ?"]
        params: list[Any] = [str(profile_user_id), str(session_id)]
        if character_pack_id:
            clauses.append("character_pack_id = ?")
            params.append(str(character_pack_id))
        if channel:
            clauses.append("channel = ?")
            params.append(str(channel))
        if not include_pending:
            clauses.append("outcome <> ?")
            params.append(PENDING_OUTCOME)
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM initiative_decisions
                WHERE {" AND ".join(clauses)}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [
            {
                "decision_id": str(row["decision_id"] or ""),
                "rule_id": str(row["rule_id"] or ""),
                "channel": str(row["channel"] or "qq_private"),
                "outcome": str(row["outcome"] or ""),
                "note": str(row["note"] or ""),
                "reason": str(row["reason"] or ""),
                "item_id": str(row["item_id"] or ""),
                "execution": json.loads(row["execution_json"]),
                "created_at": int(row["created_at"] or 0),
                "settled_at": int(row["settled_at"] or 0),
            }
            for row in rows
        ]

    def list_initiative_pending_fires(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        channel: str = "qq_private",
        older_than: int = 0,
    ) -> list[dict[str, Any]]:
        """Return wake-ups that were submitted but never settled."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM initiative_decisions
                WHERE profile_user_id = ? AND session_id = ?
                AND character_pack_id = ? AND channel = ? AND outcome = ?
                AND created_at <= ?
                ORDER BY created_at ASC
                """,
                (
                    str(profile_user_id),
                    str(session_id),
                    str(character_pack_id or ""),
                    str(channel or "qq_private"),
                    PENDING_OUTCOME,
                    int(older_than) if older_than else 2**53,
                ),
            ).fetchall()
        return [
            {
                "decision_id": str(row["decision_id"] or ""),
                "rule_id": str(row["rule_id"] or ""),
                "item_id": str(row["item_id"] or ""),
                "created_at": int(row["created_at"] or 0),
                "reason": str(row["reason"] or ""),
                "execution": json.loads(row["execution_json"]),
            }
            for row in rows
        ]

    def initiative_message_times(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
    ) -> dict[str, int]:
        """Return last user/assistant timestamps and unanswered own messages."""
        scope: list[Any] = [str(profile_user_id), str(session_id)]
        scope_sql = "profile_user_id = ? AND session_id = ?"
        if character_pack_id:
            scope_sql += " AND character_pack_id = ?"
            scope.append(str(character_pack_id))
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT
                    COALESCE(MAX(CASE WHEN role = 'user' THEN timestamp END), 0) AS last_user_at,
                    COALESCE(MAX(CASE WHEN role = 'assistant' THEN timestamp END), 0) AS last_own_at
                FROM chat_messages
                WHERE {scope_sql}
                """,
                scope,
            ).fetchone()
            last_user_at = int((row["last_user_at"] if row is not None else 0) or 0)
            last_own_at = int((row["last_own_at"] if row is not None else 0) or 0)
            unanswered = 0
            if last_user_at > 0:
                count_row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS total FROM chat_messages
                    WHERE {scope_sql} AND role = 'assistant' AND timestamp > ?
                    """,
                    (*scope, last_user_at),
                ).fetchone()
                unanswered = int((count_row["total"] if count_row is not None else 0) or 0)
        return {
            "last_user_at": last_user_at,
            "last_own_at": last_own_at,
            "unanswered_own_messages": unanswered,
        }
