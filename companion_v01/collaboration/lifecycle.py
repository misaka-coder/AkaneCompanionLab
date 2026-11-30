"""Atomic collaboration room cleanup on working-session deletion fence."""
from __future__ import annotations

import sqlite3
from uuid import uuid4

from .models import MAX_JS_INT, canonical_json, participant_key


def _ref(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _cascade_cancelled_wakes(conn: sqlite3.Connection, *, room_id: str, seed_intent_ids: list[str], now_ms: int) -> None:
    frontier = [item for item in seed_intent_ids if item]
    visited = set(frontier)
    while frontier:
        placeholders = ",".join("?" for _ in frontier)
        children = conn.execute(
            f"SELECT intent_id FROM room_wakes "
            f"WHERE room_id = ? AND state IN ('pending', 'claimed') AND depends_on_intent_id IN ({placeholders})",
            (room_id, *frontier),
        ).fetchall()
        next_frontier: list[str] = []
        for child in children:
            intent_id = str(child["intent_id"])
            if intent_id in visited:
                continue
            visited.add(intent_id)
            next_frontier.append(intent_id)
        if next_frontier:
            child_placeholders = ",".join("?" for _ in next_frontier)
            conn.execute(
                f"UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                f"reason = 'predecessor_cancelled', claimed_by = NULL, claim_until = NULL "
                f"WHERE intent_id IN ({child_placeholders}) AND state IN ('pending', 'claimed')",
                (now_ms, now_ms, *next_frontier),
            )
        frontier = next_frontier


def close_subagent_memberships_in_tx(
    conn: sqlite3.Connection,
    *,
    profile_user_id: str,
    session_id: str,
    character_pack_id: str,
    agent_id: str,
    now_ms: int,
) -> list[dict]:
    """Close active room memberships for a deleting desktop subagent inside the deletion fence tx.

    Archive never calls this hook. Only begin_subagent_deletion (which sets subagent_deleting=1)
    invokes this helper atomically inside the same SQLite BEGIN IMMEDIATE transaction.
    """
    if not agent_id or not _table_exists(conn, "room_space_bindings") or not _table_exists(conn, "rooms"):
        return []
    spaces = conn.execute(
        "SELECT space_key FROM room_space_bindings "
        "WHERE profile_user_id = ? AND session_id = ? AND character_pack_id = ?",
        (profile_user_id, session_id, character_pack_id),
    ).fetchall()
    if not spaces:
        return []

    affected: list[dict] = []
    for space_row in spaces:
        space_key = str(space_row["space_key"])
        p_key = participant_key(space_key, agent_id)
        memberships = conn.execute(
            "SELECT m.*, r.title, r.status, r.last_seq, r.revision, r.member_count, r.updated_at, "
            "       r.owner_participant_key, r.owner_ref "
            "FROM room_memberships AS m "
            "JOIN rooms AS r ON r.room_id = m.room_id "
            "WHERE m.participant_key = ? AND m.left_seq IS NULL "
            "  AND r.space_key = ? AND r.status = 'active'",
            (p_key, space_key),
        ).fetchall()
        for row in memberships:
            room_id = str(row["room_id"])
            membership_id = str(row["membership_id"])
            seq = int(row["last_seq"]) + 1
            revision = int(row["revision"]) + 1
            remaining_members = max(0, int(row["member_count"]) - 1)
            if seq > MAX_JS_INT or revision > MAX_JS_INT:
                continue

            # Close membership immediately with close_ack=1 (deleted session will never reopen).
            conn.execute(
                "UPDATE room_memberships SET left_seq = ?, left_at = ?, close_ack = 1 WHERE membership_id = ?",
                (seq, now_ms, membership_id),
            )

            # Cancel pending/claimed wakes for this membership and cascade any serial successors.
            cancelled_rows = conn.execute(
                "SELECT intent_id FROM room_wakes "
                "WHERE room_id = ? AND membership_id = ? AND state IN ('pending', 'claimed')",
                (room_id, membership_id),
            ).fetchall()
            cancelled_ids = [str(item["intent_id"]) for item in cancelled_rows]
            if cancelled_ids:
                conn.execute(
                    "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                    "reason = 'subagent_deleted', claimed_by = NULL, claim_until = NULL "
                    "WHERE room_id = ? AND membership_id = ? AND state IN ('pending', 'claimed')",
                    (now_ms, now_ms, room_id, membership_id),
                )
                _cascade_cancelled_wakes(conn, room_id=room_id, seed_intent_ids=cancelled_ids, now_ms=now_ms)

            owner_transferred_to = ""
            archived = False
            new_owner_key = str(row["owner_participant_key"])
            new_owner_ref = str(row["owner_ref"])

            if row["role"] == "owner":
                human_key = participant_key(space_key, "human")
                human_member = conn.execute(
                    "SELECT membership_id FROM room_memberships "
                    "WHERE room_id = ? AND participant_key = ? AND left_seq IS NULL",
                    (room_id, human_key),
                ).fetchone()
                if remaining_members > 0:
                    new_owner_key = human_key
                    new_owner_ref = "human"
                    owner_transferred_to = "human"
                    if human_member is not None:
                        conn.execute(
                            "UPDATE room_memberships SET role = 'owner' WHERE membership_id = ?",
                            (human_member["membership_id"],),
                        )
                else:
                    archived = True

            updated_at = max(now_ms, int(row["updated_at"]))
            conn.execute(
                "UPDATE rooms SET last_seq = ?, revision = ?, updated_at = ?, member_count = ?, "
                "owner_participant_key = ?, owner_ref = ? WHERE room_id = ?",
                (seq, revision, updated_at, remaining_members, new_owner_key, new_owner_ref, room_id),
            )
            left_data = {
                "participant_ref": agent_id,
                "display_name": str(row["display_name"]),
                "title": str(row["title"]),
                "reason": "subagent_deleted",
            }
            if owner_transferred_to:
                left_data["owner_transferred_to"] = owner_transferred_to
            conn.execute(
                "INSERT INTO room_messages (room_id, seq, event_id, kind, sender_key, sender_ref, "
                "sender_label_at_send, subject_membership_id, body, payload_json, caused_by_seq, created_at) "
                "VALUES (?, ?, ?, 'member_left', 'host:lifecycle', 'host', '系统', ?, '', ?, NULL, ?)",
                (room_id, seq, _ref("rmsg"), membership_id, canonical_json(left_data), now_ms),
            )

            if archived:
                archive_seq = seq + 1
                archive_rev = revision + 1
                conn.execute(
                    "UPDATE rooms SET last_seq = ?, revision = ?, updated_at = ?, member_count = 0, "
                    "status = 'archived', close_seq = ? WHERE room_id = ?",
                    (archive_seq, archive_rev, updated_at, archive_seq, room_id),
                )
                # Cancel any remaining room wakes just in case.
                conn.execute(
                    "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                    "reason = 'room_closed', claimed_by = NULL, claim_until = NULL "
                    "WHERE room_id = ? AND state IN ('pending', 'claimed')",
                    (now_ms, now_ms, room_id),
                )
                conn.execute(
                    "INSERT INTO room_messages (room_id, seq, event_id, kind, sender_key, sender_ref, "
                    "sender_label_at_send, subject_membership_id, body, payload_json, caused_by_seq, created_at) "
                    "VALUES (?, ?, ?, 'archived', 'host:lifecycle', 'host', '系统', NULL, '', ?, NULL, ?)",
                    (
                        room_id,
                        archive_seq,
                        _ref("rmsg"),
                        canonical_json({"title": str(row["title"]), "reason": "room_owner_deleted"}),
                        now_ms,
                    ),
                )

            affected.append({
                "room_id": room_id,
                "membership_id": membership_id,
                "seq": seq,
                "owner_transferred_to": owner_transferred_to,
                "archived": archived,
            })
    return affected
