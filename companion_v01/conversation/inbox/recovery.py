"""Recover unstarted input and settle already-started unknown outcomes without replay."""
from __future__ import annotations

import sqlite3


class InboxRecoveryMixin:
    """Recover unstarted input and settle already-started unknown outcomes without replay."""

    def pending_session_keys(self) -> list[str]:
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._release_expired_claims(connection, now=now)
            rows = connection.execute(
                """
                SELECT session_key, MIN(sequence) AS first_sequence
                FROM session_inbox_items
                WHERE status = 'queued'
                GROUP BY session_key
                ORDER BY first_sequence ASC
                """
            ).fetchall()
        return [str(row["session_key"] or "") for row in rows if str(row["session_key"] or "")]

    def recover_abandoned_claims(self) -> int:
        """Release claims from a previous host process during single-owner startup."""

        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """
                UPDATE session_inbox_items
                SET status = CASE WHEN processing_started_at > 0 THEN 'failed' ELSE 'queued' END,
                    last_error = CASE WHEN processing_started_at > 0 THEN 'session_turn_outcome_unknown' ELSE last_error END,
                    lease_until = 0, claim_token = '', claimed_by = '', updated_at = ?
                WHERE status = 'claimed'
                """,
                (now,),
            ).rowcount
        return int(changed or 0)

    @staticmethod
    def _release_expired_claims(connection: sqlite3.Connection, *, now: float) -> int:
        return int(
            connection.execute(
                """
                UPDATE session_inbox_items
                SET status = CASE WHEN processing_started_at > 0 THEN 'failed' ELSE 'queued' END,
                    last_error = CASE WHEN processing_started_at > 0 THEN 'session_turn_outcome_unknown' ELSE last_error END,
                    lease_until = 0, claim_token = '', claimed_by = '', updated_at = ?
                WHERE status = 'claimed' AND lease_until <= ?
                """,
                (now, now),
            ).rowcount
            or 0
        )
