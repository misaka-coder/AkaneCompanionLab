"""Preserve processing fences, claim ownership, leases and atomic settlement."""
from __future__ import annotations

import sqlite3
from typing import Any

from .contracts import SessionInboxItem


class InboxSettlementMixin:
    def cancel_queued_desktop_input(self, item_id, *, profile_user_id, session_id,
                                    character_pack_id, expected_status, expected_attempts,
                                    expected_revision, sources=("desktop_workbench", "desktop_pet")):
        """Stop one unstarted row; serialize CAS against original worker claims."""
        if (expected_status != "queued" or type(expected_attempts) is not int
                or expected_attempts < 0 or not isinstance(expected_revision, str)
                or not expected_revision):
            return {"ok": False, "status": "invalid", "reason": "desktop_input_expectation_required"}
        selector, values = self._desktop_scope_selector(profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id, sources=sources)
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(f"SELECT * FROM session_inbox_items WHERE item_id=? AND {selector}",
                (str(item_id or ""), *values)).fetchone()
            if row is None:
                return {"ok": False, "status": "not_found", "reason": "desktop_input_not_found"}
            item = self._row_to_item(row)
            if (item.status != expected_status or item.attempts != expected_attempts
                    or item.revision != expected_revision):
                return {"ok": False, "status": "stale", "reason": "desktop_input_changed"}
            if item.processing_started_at or item.batch_id:
                return {"ok": False, "status": "blocked", "reason": "desktop_input_not_independently_cancellable"}
            connection.execute(
                "UPDATE session_inbox_items SET status='cancelled',last_error='user_stop',"
                "updated_at=?,completed_at=? WHERE item_id=?", (now, now, item.item_id))
            self._fence_auto_wakes(connection, item.session_key)
            cancelled = connection.execute("SELECT * FROM session_inbox_items WHERE item_id=?",
                (item.item_id,)).fetchone()
        return {"ok": True, "status": "cancelled", "reason": "desktop_input_cancelled",
                "item": self._row_to_item(cancelled)}

    def cancel_queued_workbench_inputs(self, *, profile_user_id, session_id, character_pack_id):
        """An edit supersedes only this desktop route's unstarted inputs."""
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            values = (profile_user_id, session_id, character_pack_id)
            selector = ("profile_user_id=? AND session_id=? AND source='desktop_workbench' "
                "AND json_extract(payload_json,'$.turn_payload.character_pack_id')=?")
            queued = connection.execute(f"SELECT * FROM session_inbox_items WHERE {selector} AND status='queued'",
                values).fetchall()
            connection.execute(f"UPDATE session_inbox_items SET status='cancelled',last_error='message_superseded',"
                f"updated_at=?,completed_at=? WHERE {selector} AND status='queued'", (now, now, *values))
            claimed = connection.execute(f"SELECT count(*) FROM session_inbox_items WHERE {selector} AND status='claimed'",
                values).fetchone()[0]
        return {'cancelled': [self._row_to_item(row) for row in queued], 'claimed': claimed}

    """Preserve processing fences, claim ownership, leases and atomic settlement."""

    def settle_claims(
        self,
        items: list[SessionInboxItem],
        *,
        status: str,
        error: str = "",
        retry_delay_seconds: float = 0.0,
    ) -> dict[str, Any]:
        """Commit or fail a claimed envelope atomically, retaining each input fact."""
        if status not in {"committed", "queued", "failed"} or not items:
            return {"ok": False, "status": "invalid", "reason": "invalid_session_settlement"}
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not self._owns_claims(connection, items):
                return {"ok": False, "status": "stale", "reason": "session_item_claim_not_owned"}
            if status == "queued" and any(
                connection.execute(
                    "SELECT processing_started_at FROM session_inbox_items WHERE item_id = ?",
                    (item.item_id,),
                ).fetchone()[0]
                for item in items
            ):
                # The model may already have performed external actions. A
                # retryable transport exception is not proof it is safe to replay.
                status, error = "failed", "session_turn_outcome_unknown"
            for item in items:
                connection.execute(
                    """UPDATE session_inbox_items
                       SET status = ?, available_at = ?, lease_until = 0, claim_token = '', claimed_by = '',
                           updated_at = ?, completed_at = ?, last_error = ? WHERE item_id = ?""",
                    (
                        status,
                        now + max(0.0, retry_delay_seconds) if status == "queued" else now,
                        now,
                        0 if status == "queued" else now,
                        str(error)[:500],
                        item.item_id,
                    ),
                )
        return {"ok": True, "status": status, "reason": "session_claims_settled"}

    def begin_processing(self, items: list[SessionInboxItem]) -> dict[str, Any]:
        """Fence model-side effects before entering a non-replayable Agent turn."""
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not items or not self._owns_claims(connection, items):
                return {"ok": False, "status": "stale", "reason": "session_item_claim_not_owned"}
            for item in items:
                started = connection.execute(
                    "SELECT processing_started_at FROM session_inbox_items WHERE item_id = ?",
                    (item.item_id,),
                ).fetchone()[0]
                if started:
                    return {"ok": False, "status": "blocked", "reason": "session_turn_already_started"}
            for item in items:
                connection.execute(
                    "UPDATE session_inbox_items SET processing_started_at = ?, updated_at = ? WHERE item_id = ?",
                    (now, now, item.item_id),
                )
        return {"ok": True, "status": "started", "reason": "session_processing_fenced"}

    def renew_claims(self, items: list[SessionInboxItem], *, lease_seconds: float) -> dict[str, Any]:
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not items or not self._owns_claims(connection, items):
                return {"ok": False, "status": "stale", "reason": "session_item_claim_not_owned"}
            for item in items:
                connection.execute(
                    "UPDATE session_inbox_items SET lease_until = ?, updated_at = ? WHERE item_id = ?",
                    (now + max(1.0, lease_seconds), now, item.item_id),
                )
        return {"ok": True, "status": "renewed", "reason": "session_claims_renewed"}

    @staticmethod
    def _owns_claims(connection: sqlite3.Connection, items: list[SessionInboxItem]) -> bool:
        if len({item.item_id for item in items}) != len(items):
            return False
        for item in items:
            row = connection.execute(
                "SELECT status, claim_token, batch_id FROM session_inbox_items WHERE item_id = ?",
                (item.item_id,),
            ).fetchone()
            if (
                row is None
                or row["status"] != "claimed"
                or not item.claim_token
                or row["claim_token"] != item.claim_token
                or str(row["batch_id"] or "") != item.batch_id
            ):
                return False
        for batch_id in {item.batch_id for item in items if item.batch_id}:
            expected = {
                row["item_id"]
                for row in connection.execute(
                    "SELECT item_id FROM session_inbox_items WHERE batch_id = ?",
                    (batch_id,),
                )
            }
            if expected != {item.item_id for item in items if item.batch_id == batch_id}:
                return False
        return True

    def commit(self, item_id: Any, *, claim_token: Any) -> dict[str, Any]:
        return self._finish_claim(
            item_id=item_id,
            claim_token=claim_token,
            status="committed",
            last_error="",
        )

    def fail(
        self,
        item_id: Any,
        *,
        claim_token: Any,
        error: Any,
        retryable: bool,
        retry_delay_seconds: float = 0.0,
    ) -> dict[str, Any]:
        normalized_item_id = str(item_id or "").strip()
        normalized_token = str(claim_token or "").strip()
        if not normalized_item_id or not normalized_token:
            return {"ok": False, "status": "invalid", "reason": "item_id_and_claim_token_required"}
        now = float(self._clock())
        next_status = "queued" if retryable else "failed"
        available_at = now + max(0.0, float(retry_delay_seconds)) if retryable else now
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE session_inbox_items
                SET status = ?, available_at = ?, lease_until = 0,
                    claim_token = '', claimed_by = '', updated_at = ?,
                    completed_at = CASE WHEN ? = 'failed' THEN ? ELSE 0 END,
                    last_error = ?
                WHERE item_id = ? AND status = 'claimed' AND claim_token = ? AND batch_id = ''
                """,
                (
                    next_status,
                    available_at,
                    now,
                    next_status,
                    now,
                    str(error or "").strip()[:500],
                    normalized_item_id,
                    normalized_token,
                ),
            ).rowcount
        if changed != 1:
            return {"ok": False, "status": "stale", "reason": "session_item_claim_not_owned"}
        return {
            "ok": True,
            "status": "retryable" if retryable else "failed",
            "reason": "session_item_requeued" if retryable else "session_item_failed",
        }

    def _finish_claim(
        self,
        *,
        item_id: Any,
        claim_token: Any,
        status: str,
        last_error: str,
    ) -> dict[str, Any]:
        normalized_item_id = str(item_id or "").strip()
        normalized_token = str(claim_token or "").strip()
        if not normalized_item_id or not normalized_token:
            return {"ok": False, "status": "invalid", "reason": "item_id_and_claim_token_required"}
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE session_inbox_items
                SET status = ?, lease_until = 0, claim_token = '', claimed_by = '',
                    updated_at = ?, completed_at = ?, last_error = ?
                WHERE item_id = ? AND status = 'claimed' AND claim_token = ? AND batch_id = ''
                """,
                (status, now, now, last_error, normalized_item_id, normalized_token),
            ).rowcount
        if changed != 1:
            return {"ok": False, "status": "stale", "reason": "session_item_claim_not_owned"}
        return {"ok": True, "status": status, "reason": f"session_item_{status}"}
