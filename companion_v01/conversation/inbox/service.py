"""Own the existing inbox database, schema, connection and read snapshots."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from .admission import InboxAdmissionMixin
from .contracts import SessionInboxItem
from .recovery import InboxRecoveryMixin
from .settlement import InboxSettlementMixin


class SessionInboxStore(InboxAdmissionMixin, InboxSettlementMixin, InboxRecoveryMixin):
    """SQLite-backed session work queue stored beside the MemCore tables."""

    def __init__(self, database_path: str | Path, *, clock: Callable[[], float] | None = None) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.time
        self._ensure_schema()

    def get(self, item_id: Any) -> SessionInboxItem | None:
        normalized = str(item_id or "").strip()
        if not normalized:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM session_inbox_items WHERE item_id = ?",
                (normalized,),
            ).fetchone()
        return self._row_to_item(row) if row is not None else None

    def item_by_source_event_id(self, source: str, source_event_id: str) -> SessionInboxItem | None:
        """Read one already admitted item by its stable source identity."""

        normalized_source = str(source or "").strip()
        normalized_event = str(source_event_id or "").strip()
        if not normalized_source or not normalized_event:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM session_inbox_items WHERE source = ? AND source_event_id = ?",
                (normalized_source, normalized_event),
            ).fetchone()
        return self._row_to_item(row) if row is not None else None

    def owned_claim_count(self, worker_id: str) -> int:
        """Read-only shutdown fence, including claims handed to active turns."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM session_inbox_items WHERE status = 'claimed' AND claimed_by = ?",
                (worker_id,),
            ).fetchone()
        return int(row[0])

    @staticmethod
    def _desktop_scope_selector(*, profile_user_id, session_id, character_pack_id,
                                sources=("desktop_workbench", "desktop_pet")):
        """Physical inbox scope, not a private-memory alias or QQ owner scope."""
        scope = (profile_user_id, session_id, character_pack_id)
        if any(not isinstance(value, str) or not value.strip() or "\0" in value for value in scope):
            raise ValueError("desktop_input_scope_required")
        if (not isinstance(sources, (tuple, list)) or not sources
                or any(source not in {"desktop_workbench", "desktop_pet"} for source in sources)):
            raise ValueError("desktop_input_source_invalid")
        selector = ("profile_user_id=? AND session_id=? AND source IN ("
                    + ",".join("?" for _ in sources) + ") "
                    "AND json_extract(payload_json,'$.turn_payload.character_pack_id')=?")
        return selector, (profile_user_id, session_id, *sources, character_pack_id)

    def list_desktop_inputs(self, *, profile_user_id, session_id, character_pack_id,
                            sources=("desktop_workbench", "desktop_pet")) -> list[SessionInboxItem]:
        """Read pending facts only; an expired cooldown deadline is not admission."""
        selector, values = self._desktop_scope_selector(profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id, sources=sources)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM session_inbox_items WHERE {selector} "
                "AND status IN ('queued','claimed') ORDER BY sequence", values).fetchall()
        return [self._row_to_item(row) for row in rows]

    def get_desktop_input(self, item_id, *, profile_user_id, session_id, character_pack_id,
                          sources=("desktop_workbench", "desktop_pet")) -> SessionInboxItem | None:
        """Read one same-scope input, including its durable terminal result."""
        selector, values = self._desktop_scope_selector(profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id, sources=sources)
        with self._connect() as connection:
            row = connection.execute(f"SELECT * FROM session_inbox_items WHERE item_id=? AND {selector}",
                (str(item_id or ""), *values)).fetchone()
        return self._row_to_item(row) if row is not None else None

    def pending_count(self, session_key: Any) -> int:
        normalized = str(session_key or "").strip()
        if not normalized:
            return 0
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count FROM session_inbox_items
                WHERE session_key = ? AND status IN ('queued', 'claimed')
                """,
                (normalized,),
            ).fetchone()
        return int(row["count"] or 0) if row is not None else 0

    def record_turn_stop(self, session_key: str) -> None:
        with self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            self._fence_auto_wakes(connection, session_key)

    @staticmethod
    def _fence_auto_wakes(connection, session_key: str) -> None:
        # Include already admitted inputs. The fence survives restart; newer
        # ordinary/explicit work can run, but a stale post cannot cross it.
        connection.execute('INSERT OR REPLACE INTO session_auto_wake_stops(session_key, through_sequence) '
            'VALUES (?, (SELECT COALESCE(MAX(sequence), 0) FROM session_inbox_items WHERE session_key=?))',
            (session_key, session_key))

    def auto_wake_stopped(self, item: SessionInboxItem) -> bool:
        with self._connect() as connection:
            return connection.execute('SELECT 1 FROM session_auto_wake_stops '
                'WHERE session_key=? AND through_sequence>=?', (item.session_key, item.sequence)).fetchone() is not None

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _ensure_schema(self) -> None:
        with self._connect() as connection:
            journal_mode = str(connection.execute("PRAGMA journal_mode = WAL").fetchone()[0] or "").lower()
            if journal_mode != "wal":
                raise sqlite3.OperationalError("session_inbox_wal_unavailable")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS session_inbox_items (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id TEXT NOT NULL UNIQUE,
                    session_key TEXT NOT NULL,
                    profile_user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_event_id TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    claimed_at REAL NOT NULL DEFAULT 0,
                    lease_until REAL NOT NULL DEFAULT 0,
                    claim_token TEXT NOT NULL DEFAULT '',
                    claimed_by TEXT NOT NULL DEFAULT '',
                    completed_at REAL NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT ''
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_session_inbox_source_event
                ON session_inbox_items(source, source_event_id)
                WHERE source_event_id != '';

                CREATE INDEX IF NOT EXISTS idx_session_inbox_ready
                ON session_inbox_items(session_key, status, available_at, sequence);

                CREATE INDEX IF NOT EXISTS idx_session_inbox_latest ON session_inbox_items(session_key,sequence);
                CREATE TABLE IF NOT EXISTS session_auto_wake_stops (
                    session_key TEXT PRIMARY KEY, through_sequence INTEGER NOT NULL
                ) WITHOUT ROWID;

                -- Global lease recovery and pending-work queries must not scan
                -- completed payloads while holding the database write lock.
                CREATE INDEX IF NOT EXISTS idx_session_inbox_status_lease
                ON session_inbox_items(status, lease_until);
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(session_inbox_items)")}
            if "batch_id" not in columns:
                connection.execute("ALTER TABLE session_inbox_items ADD COLUMN batch_id TEXT NOT NULL DEFAULT ''")
            if "processing_started_at" not in columns:
                connection.execute(
                    "ALTER TABLE session_inbox_items ADD COLUMN processing_started_at REAL NOT NULL DEFAULT 0"
                )
            if "input_fingerprint" not in columns:
                connection.execute(
                    "ALTER TABLE session_inbox_items ADD COLUMN input_fingerprint TEXT NOT NULL DEFAULT ''"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_inbox_batch ON session_inbox_items(batch_id) WHERE batch_id != ''"
            )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> SessionInboxItem:
        raw_payload = json.loads(str(row["payload_json"] or "{}"))
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        return SessionInboxItem(
            item_id=str(row["item_id"] or ""),
            sequence=int(row["sequence"] or 0),
            session_key=str(row["session_key"] or ""),
            profile_user_id=str(row["profile_user_id"] or ""),
            session_id=str(row["session_id"] or ""),
            kind=str(row["kind"] or ""),
            source=str(row["source"] or ""),
            source_event_id=str(row["source_event_id"] or ""),
            payload=payload,
            status=str(row["status"] or ""),
            attempts=int(row["attempts"] or 0),
            available_at=float(row["available_at"] or 0),
            created_at=float(row["created_at"] or 0),
            claimed_at=float(row["claimed_at"] or 0),
            lease_until=float(row["lease_until"] or 0),
            claim_token=str(row["claim_token"] or ""),
            last_error=str(row["last_error"] or ""),
            batch_id=str(row["batch_id"] or ""),
            processing_started_at=float(row["processing_started_at"] or 0),
            updated_at=float(row["updated_at"] or 0),
        )
