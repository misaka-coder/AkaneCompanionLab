"""Room ledgers in the host database, with a narrow transaction boundary."""
from __future__ import annotations

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


ROOM_DDL = """
CREATE TABLE IF NOT EXISTS rooms (
    room_id TEXT PRIMARY KEY,
    space_key TEXT NOT NULL,
    owner_participant_key TEXT NOT NULL,
    owner_ref TEXT NOT NULL,
    title TEXT NOT NULL,
    announcement TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK(status IN ('active','archived','dissolved')),
    revision INTEGER NOT NULL DEFAULT 1,
    last_seq INTEGER NOT NULL DEFAULT 0,
    close_seq INTEGER,
    member_count INTEGER NOT NULL DEFAULT 0 CHECK(member_count >= 0),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    CHECK((status = 'active' AND close_seq IS NULL) OR
          (status <> 'active' AND close_seq = last_seq AND close_seq IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_rooms_space_status_updated
    ON rooms(space_key, status, updated_at DESC, room_id DESC);
CREATE INDEX IF NOT EXISTS idx_rooms_space_updated
    ON rooms(space_key, updated_at DESC, room_id DESC);

-- Model-facing numbers survive reorder, removal, closure and service restarts.
CREATE TABLE IF NOT EXISTS room_aliases (
    room_id TEXT PRIMARY KEY REFERENCES rooms(room_id),
    space_key TEXT NOT NULL,
    short_number INTEGER NOT NULL CHECK(short_number > 0),
    UNIQUE(space_key, short_number)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS assign_room_short_number AFTER INSERT ON rooms
BEGIN
    INSERT INTO room_aliases(room_id, space_key, short_number)
    SELECT NEW.room_id, NEW.space_key, COALESCE(MAX(short_number), 0) + 1
    FROM room_aliases WHERE space_key = NEW.space_key;
END;
-- Add numbers only to legacy rooms; never recompute an existing reference.
INSERT INTO room_aliases(room_id, space_key, short_number)
SELECT r.room_id, r.space_key,
       COALESCE((SELECT MAX(a.short_number) FROM room_aliases a WHERE a.space_key=r.space_key), 0)
       + ROW_NUMBER() OVER (PARTITION BY r.space_key ORDER BY r.created_at, r.room_id)
FROM rooms r WHERE NOT EXISTS (SELECT 1 FROM room_aliases a WHERE a.room_id=r.room_id);

CREATE TABLE IF NOT EXISTS room_memberships (
    membership_id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(room_id),
    participant_key TEXT NOT NULL,
    participant_ref TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('owner','moderator','member')),
    joined_seq INTEGER NOT NULL CHECK(joined_seq > 0),
    left_seq INTEGER,
    last_delivered_seq INTEGER NOT NULL,
    close_ack INTEGER NOT NULL DEFAULT 0 CHECK(close_ack IN (0,1)),
    joined_at INTEGER NOT NULL,
    left_at INTEGER,
    UNIQUE(room_id, participant_key, joined_seq),
    CHECK(left_seq IS NULL OR left_seq >= joined_seq),
    CHECK(last_delivered_seq >= joined_seq - 1 AND (left_seq IS NULL OR last_delivered_seq <= left_seq)),
    CHECK(left_seq IS NOT NULL OR close_ack = 0)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_room_one_active_membership
    ON room_memberships(room_id, participant_key) WHERE left_seq IS NULL;
CREATE INDEX IF NOT EXISTS idx_room_membership_inbox_active
    ON room_memberships(participant_key, room_id, joined_seq) WHERE left_seq IS NULL;
CREATE INDEX IF NOT EXISTS idx_room_membership_inbox_terminal
    ON room_memberships(participant_key, room_id, left_seq) WHERE left_seq IS NOT NULL AND close_ack = 0;
CREATE INDEX IF NOT EXISTS idx_room_membership_roster
    ON room_memberships(room_id, joined_seq, membership_id) WHERE left_seq IS NULL;

CREATE TABLE IF NOT EXISTS room_messages (
    room_id TEXT NOT NULL REFERENCES rooms(room_id),
    seq INTEGER NOT NULL CHECK(seq > 0),
    event_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('room_created','message','announcement_changed','member_joined',
                                     'member_left','archived','dissolved','speak_requested')),
    sender_key TEXT NOT NULL,
    sender_ref TEXT NOT NULL,
    sender_label_at_send TEXT NOT NULL,
    subject_membership_id TEXT REFERENCES room_memberships(membership_id),
    body TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    caused_by_seq INTEGER,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(room_id, seq),
    FOREIGN KEY(room_id, caused_by_seq) REFERENCES room_messages(room_id, seq),
    CHECK(caused_by_seq IS NULL OR caused_by_seq < seq)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS room_space_bindings (
    space_key TEXT PRIMARY KEY,
    bot_id TEXT NOT NULL,
    profile_user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    character_pack_id TEXT NOT NULL,
    updated_at INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_room_space_bindings_scope
    ON room_space_bindings(profile_user_id, session_id, character_pack_id);

CREATE TABLE IF NOT EXISTS room_wakes (
    room_id TEXT NOT NULL,
    event_seq INTEGER NOT NULL,
    membership_id TEXT NOT NULL REFERENCES room_memberships(membership_id),
    intent_id TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK(state IN ('pending','claimed','admitted','observed','settled','cancelled','rejected')),
    depends_on_intent_id TEXT REFERENCES room_wakes(intent_id),
    claimed_by TEXT,
    claim_until INTEGER,
    job_or_item_id TEXT,
    settled_at INTEGER,
    reason TEXT,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    order_mode TEXT NOT NULL DEFAULT 'parallel',
    posted INTEGER NOT NULL DEFAULT 0 CHECK(posted IN (0,1)),
    PRIMARY KEY(room_id, event_seq, membership_id),
    FOREIGN KEY(room_id, event_seq) REFERENCES room_messages(room_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_room_wakes_due ON room_wakes(state, claim_until, intent_id)
    WHERE state IN ('pending','claimed');
CREATE INDEX IF NOT EXISTS idx_room_wakes_pending_membership ON room_wakes(room_id, membership_id, event_seq)
    WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS idx_room_wakes_job_item ON room_wakes(job_or_item_id)
    WHERE job_or_item_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_room_wakes_depends ON room_wakes(depends_on_intent_id)
    WHERE depends_on_intent_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_room_wakes_active_member ON room_wakes(room_id, membership_id, event_seq)
    WHERE state IN ('admitted','observed');

CREATE TABLE IF NOT EXISTS room_mutation_receipts (
    space_key TEXT NOT NULL,
    principal_key TEXT NOT NULL,
    request_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    room_id TEXT NOT NULL,
    event_seq INTEGER NOT NULL,
    response_min TEXT NOT NULL,
    PRIMARY KEY(space_key, principal_key, request_id),
    FOREIGN KEY(room_id, event_seq) REFERENCES room_messages(room_id, seq)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS room_artifact_grants (
    room_grant_id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL,
    event_seq INTEGER NOT NULL,
    source_resource_id TEXT NOT NULL,
    source_scope TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    FOREIGN KEY(room_id, event_seq) REFERENCES room_messages(room_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_room_artifact_event ON room_artifact_grants(room_id, event_seq);
"""


ROOM_INBOX_SQL = """
    SELECT m.room_id, m.membership_id, m.last_delivered_seq, r.last_seq AS upper_seq, 0 AS terminal,
           m.joined_seq, r.title, a.short_number
    FROM room_memberships AS m INDEXED BY idx_room_membership_inbox_active
    CROSS JOIN rooms AS r ON r.room_id = m.room_id
    JOIN room_aliases AS a ON a.room_id=r.room_id AND a.space_key=r.space_key
    WHERE m.participant_key = :participant AND r.space_key = :space
      AND m.left_seq IS NULL AND m.last_delivered_seq < r.last_seq AND r.status = 'active'
    UNION ALL
    SELECT m.room_id, m.membership_id, m.last_delivered_seq, m.left_seq AS upper_seq, 1 AS terminal,
           m.joined_seq, r.title, a.short_number
    FROM room_memberships AS m INDEXED BY idx_room_membership_inbox_terminal
    CROSS JOIN rooms AS r ON r.room_id = m.room_id
    JOIN room_aliases AS a ON a.room_id=r.room_id AND a.space_key=r.space_key
    WHERE m.participant_key = :participant AND r.space_key = :space
      AND m.left_seq IS NOT NULL AND m.close_ack = 0
    ORDER BY 5 DESC, 3, 1, 2 LIMIT :limit
"""

ROOM_EVENTS_SQL = """
    SELECT seq, event_id, kind, sender_ref, sender_label_at_send, subject_membership_id,
           body, payload_json, caused_by_seq, created_at
    FROM room_messages WHERE room_id = ? AND seq > ? AND seq <= ? ORDER BY seq LIMIT ?
"""

ROOM_WAKES_SQL = """
    SELECT w.intent_id AS wake_id, w.room_id, w.event_seq, w.membership_id,
           m.participant_ref, m.display_name, w.state,
           w.depends_on_intent_id AS depends_on_wake_id,
           COALESCE(w.reason, '') AS reason,
           CASE WHEN w.updated_at > 0 THEN w.updated_at ELSE COALESCE(w.settled_at, 0) END AS updated_at
    FROM room_wakes AS w
    JOIN room_memberships AS m ON m.membership_id = w.membership_id
    WHERE w.room_id = ? AND w.event_seq > ?
    ORDER BY w.event_seq ASC, w.membership_id ASC
    LIMIT ?
"""

ROOM_ACTIVE_MEMBERSHIP_EXISTS_SQL = """
    SELECT 1
    FROM room_memberships AS m INDEXED BY idx_room_membership_inbox_active
    CROSS JOIN rooms AS r ON r.room_id = m.room_id
    WHERE m.participant_key = ? AND r.space_key = ?
      AND m.left_seq IS NULL AND r.status = 'active'
    LIMIT 1
"""


def ensure_collaboration_columns(conn: sqlite3.Connection) -> None:
    """Upgrade Slice 1 room_wakes tables additively without touching existing rows."""
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(room_wakes)").fetchall()}
    additions = (
        ("created_at", "INTEGER NOT NULL DEFAULT 0"),
        ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ("order_mode", "TEXT NOT NULL DEFAULT 'parallel'"),
        ("posted", "INTEGER NOT NULL DEFAULT 0 CHECK(posted IN (0,1))"),
    )
    for col, col_def in additions:
        if col not in existing:
            conn.execute(f"ALTER TABLE room_wakes ADD COLUMN {col} {col_def}")


class CollaborationStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def read(self):
        # One short read snapshot for ACL/epoch checks and indexed event ranges.
        uri = self.db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=3, isolation_level=None)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            conn.execute("BEGIN")
            yield conn

    @contextmanager
    def write(self):
        with closing(sqlite3.connect(self.db_path, timeout=5, isolation_level=None)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn
