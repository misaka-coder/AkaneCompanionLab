"""Register input facts and claim the original ordered, frozen envelopes."""
from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Callable

from .contracts import SessionInboxItem


class InboxAdmissionMixin:
    """Register input facts and claim the original ordered, frozen envelopes."""

    def enqueue(
        self,
        *,
        session_key: Any,
        profile_user_id: Any,
        session_id: Any,
        kind: Any,
        payload: Any,
        source: Any,
        source_event_id: Any = "",
        available_at: float | None = None,
        input_fingerprint: str = "",
        idle_guard: Callable[[sqlite3.Connection], str] | None = None,
        idle_resume_sources: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        normalized_key = str(session_key or "").strip()
        normalized_profile = str(profile_user_id or "").strip()
        normalized_session = str(session_id or "").strip()
        normalized_kind = str(kind or "").strip()
        normalized_source = str(source or "").strip()
        normalized_event_id = str(source_event_id or "").strip()
        if (
            not isinstance(input_fingerprint, str)
            or input_fingerprint
            and (len(input_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in input_fingerprint))
        ):
            return {"ok": False, "status": "invalid", "reason": "invalid_inbox_input_fingerprint"}
        if not all((normalized_key, normalized_profile, normalized_session, normalized_kind, normalized_source)):
            return {"ok": False, "status": "invalid", "reason": "session_inbox_identity_required"}
        if not isinstance(payload, dict):
            return {"ok": False, "status": "invalid", "reason": "session_inbox_payload_object_required"}
        try:
            payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        except (TypeError, ValueError):
            return {"ok": False, "status": "invalid", "reason": "session_inbox_payload_not_json_safe"}

        now = float(self._clock())
        item_id = f"inbox_{uuid.uuid4().hex}"
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if normalized_event_id:
                existing = connection.execute(
                    """
                    SELECT * FROM session_inbox_items
                    WHERE source = ? AND source_event_id = ?
                    LIMIT 1
                    """,
                    (normalized_source, normalized_event_id),
                ).fetchone()
                if existing is not None:
                    item = self._row_to_item(existing)
                    immutable_match = (
                        item.session_key == normalized_key
                        and item.profile_user_id == normalized_profile
                        and item.session_id == normalized_session
                        and item.kind == normalized_kind
                        and (
                            bool(input_fingerprint)
                            and existing["input_fingerprint"] == input_fingerprint
                            or not input_fingerprint
                            and not existing["input_fingerprint"]
                            and item.payload == payload
                        )
                    )
                    if not immutable_match:
                        return {
                            "ok": False,
                            "status": "collision",
                            "reason": "source_event_identity_collision",
                            "item_id": item.item_id,
                            "sequence": item.sequence,
                        }
                    return {
                        "ok": True,
                        "status": "duplicate",
                        "reason": "source_event_already_registered",
                        "item": item,
                        "item_id": item.item_id,
                        "sequence": item.sequence,
                    }
            if idle_guard is not None:
                # Probe inside the same write transaction as the insert, after
                # duplicate resolution. No separate has_work()/enqueue window.
                reason = idle_guard(connection)
                if not reason and connection.execute("SELECT 1 FROM session_inbox_items WHERE session_key=? "
                        "AND status IN ('queued','claimed') LIMIT 1", (normalized_key,)).fetchone():
                    reason = 'target_busy'
                if not reason:
                    fence = connection.execute('SELECT through_sequence FROM session_auto_wake_stops WHERE session_key=?',
                                               (normalized_key,)).fetchone()
                    if fence is not None:
                        # Unrelated background work, failed/cancelled input and
                        # mere time passing cannot undo a user's explicit stop.
                        sources = ','.join('?' for _ in idle_resume_sources)
                        if not sources or not connection.execute(f"SELECT 1 FROM session_inbox_items WHERE session_key=? "
                                f"AND sequence>? AND status='committed' AND source IN ({sources}) LIMIT 1",
                                (normalized_key, fence[0], *idle_resume_sources)).fetchone():
                            reason = 'target_stopped'
                if reason:
                    return {'ok': False, 'status': 'skipped', 'reason': reason}
            cursor = connection.execute(
                """
                INSERT INTO session_inbox_items (
                    item_id, session_key, profile_user_id, session_id, kind,
                    source, source_event_id, payload_json, status, attempts,
                    available_at, created_at, updated_at, input_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    normalized_key,
                    normalized_profile,
                    normalized_session,
                    normalized_kind,
                    normalized_source,
                    normalized_event_id,
                    payload_json,
                    max(now, float(available_at if available_at is not None else now)),
                    now,
                    now,
                    input_fingerprint,
                ),
            )
            sequence = int(cursor.lastrowid or 0)
        return {
            "ok": True,
            "status": "queued",
            "reason": "session_inbox_persisted",
            "item_id": item_id,
            "sequence": sequence,
        }

    def claim_next(
        self,
        session_key: Any,
        *,
        worker_id: Any,
        lease_seconds: float = 60.0,
        expected_item_id: Any = "",
        batch_key: Callable[[SessionInboxItem], str] | None = None,
        can_yield_retry: Callable[[SessionInboxItem], bool] | None = None,
        max_batch_items: int = 32,
        max_batch_bytes: int = 65_536,
    ) -> dict[str, Any]:
        normalized_key = str(session_key or "").strip()
        normalized_worker = str(worker_id or "").strip()
        if not normalized_key or not normalized_worker:
            return {"ok": False, "status": "invalid", "reason": "session_key_and_worker_required"}
        now = float(self._clock())
        lease_until = now + max(1.0, float(lease_seconds))
        claim_token = f"claim_{uuid.uuid4().hex}"
        expected_id = str(expected_item_id or "").strip()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._release_expired_claims(connection, now=now)
            # An expected item reserves input for the already-active turn.
            # Steering is a control message, so ordinary queued work must not
            # delay it. The caller checks the actor before accepting it; a
            # rejected steer returns to its original FIFO position.
            # Ordinary runner claims remain strictly single-owner.
            if not expected_id:
                active = connection.execute(
                    """
                    SELECT item_id FROM session_inbox_items
                    WHERE session_key = ? AND status = 'claimed' AND lease_until > ?
                    LIMIT 1
                    """,
                    (normalized_key, now),
                ).fetchone()
                if active is not None:
                    return {"ok": False, "status": "busy", "reason": "session_item_already_claimed"}
            if expected_id:
                row = connection.execute(
                    """SELECT * FROM session_inbox_items
                       WHERE session_key = ? AND item_id = ? AND status = 'queued'""",
                    (normalized_key, expected_id),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    SELECT * FROM session_inbox_items
                    WHERE session_key = ? AND status = 'queued'
                    ORDER BY sequence ASC
                    LIMIT 1
                    """,
                    (normalized_key,),
                ).fetchone()
            if row is None:
                return {"ok": False, "status": "idle", "reason": "no_ready_session_item"}
            retry_wait = None
            if not expected_id and can_yield_retry is not None:
                while row is not None and float(row["available_at"]) > now and can_yield_retry(self._row_to_item(row)):
                    delay = float(row["available_at"]) - now
                    retry_wait = delay if retry_wait is None else min(retry_wait, delay)
                    row = connection.execute(
                        """SELECT * FROM session_inbox_items
                           WHERE session_key = ? AND status = 'queued' AND sequence > ?
                           ORDER BY sequence LIMIT 1""",
                        (normalized_key, row["sequence"]),
                    ).fetchone()
                if row is None:
                    return {"ok": False, "status": "deferred", "reason": "session_retry_waiting",
                            "retry_after": retry_wait}
            if float(row["available_at"]) > now:
                return {
                    "ok": False,
                    "status": "deferred",
                    "reason": "session_item_deferred" if expected_id else "earlier_session_item_deferred",
                    "retry_after": min(float(row["available_at"]) - now, retry_wait)
                    if retry_wait is not None else float(row["available_at"]) - now,
                }
            rows = [row]
            frozen_batch = str(row["batch_id"] or "")
            if frozen_batch:
                # Membership is fixed by the first claim, not by retry timing.
                # Replaying a batch must retain its model/delivery identity.
                rows = connection.execute(
                    "SELECT * FROM session_inbox_items WHERE batch_id = ? ORDER BY sequence",
                    (frozen_batch,),
                ).fetchall()
                if expected_id or any(item["status"] != "queued" for item in rows):
                    return {"ok": False, "status": "blocked", "reason": "session_batch_not_claimable"}
            elif batch_key is not None and not expected_id:
                first = self._row_to_item(row)
                key = batch_key(first)
                if key:
                    size = len(str(row["payload_json"]).encode("utf-8"))
                    candidates = connection.execute(
                        """SELECT * FROM session_inbox_items
                           WHERE session_key = ? AND sequence > ? AND status IN ('queued', 'claimed')
                           ORDER BY sequence LIMIT ?""",
                        (normalized_key, row["sequence"], max(0, int(max_batch_items) - 1)),
                    ).fetchall()
                    for candidate in candidates:
                        item = self._row_to_item(candidate)
                        item_size = len(str(candidate["payload_json"]).encode("utf-8"))
                        if (
                            item.status != "queued"
                            or item.available_at > now
                            or item.batch_id
                            or item.source != first.source
                            or item.kind != first.kind
                            or item.profile_user_id != first.profile_user_id
                            or item.session_id != first.session_id
                            or size + item_size > max_batch_bytes
                            or batch_key(item) != key
                        ):
                            break
                        rows.append(candidate)
                        size += item_size
                    # Freeze even a singleton: a retry may not absorb later work.
                    frozen_batch = f"batch_{uuid.uuid4().hex}"
            claimed_items = []
            for selected in rows:
                connection.execute(
                    """UPDATE session_inbox_items
                       SET status = 'claimed', attempts = attempts + 1, claimed_at = ?,
                           lease_until = ?, claim_token = ?, claimed_by = ?, updated_at = ?, batch_id = ?
                       WHERE item_id = ? AND status = 'queued'""",
                    (now, lease_until, claim_token, normalized_worker, now, frozen_batch, selected["item_id"]),
                )
                claimed_items.append(
                    self._row_to_item(
                        connection.execute(
                            "SELECT * FROM session_inbox_items WHERE item_id = ?",
                            (selected["item_id"],),
                        ).fetchone()
                    )
                )
        return {
            "ok": True,
            "status": "claimed",
            "reason": "session_item_claimed",
            "item": claimed_items[0],
            "items": claimed_items,
            "claim_token": claim_token,
        }
