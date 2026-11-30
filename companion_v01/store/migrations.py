"""Add existing compatibility columns before the post-upgrade indexes."""
from __future__ import annotations

import json
import sqlite3


def ensure_existing_columns(conn: sqlite3.Connection) -> None:
    """Reapply the original column checks; never rebuild or drop user tables."""
    _ensure_column(
        conn=conn,
        table_name="project_workspaces",
        column_name="root_kind",
        column_definition="TEXT NOT NULL DEFAULT 'managed'",
    )
    _ensure_column(
        conn=conn,
        table_name="project_workspaces",
        column_name="host_root_path",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="chat_sessions",
        column_name="character_pack_id",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="chat_messages",
        column_name="character_pack_id",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="chat_messages",
        column_name="index_in_vector",
        column_definition="INTEGER NOT NULL DEFAULT 1",
    )
    _ensure_column(
        conn=conn,
        table_name="chat_messages",
        column_name="memory_metadata_json",
        column_definition="TEXT NOT NULL DEFAULT '{}'",
    )
    _ensure_column(
        conn=conn,
        table_name="chat_messages",
        column_name="prompt_envelope_text",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="memory_summaries",
        column_name="character_pack_id",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="memory_summaries",
        column_name="is_semanticized",
        column_definition="INTEGER NOT NULL DEFAULT 0",
    )
    _ensure_column(
        conn=conn,
        table_name="memory_summaries",
        column_name="semantic_id",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="memory_summaries",
        column_name="memory_metadata_json",
        column_definition="TEXT NOT NULL DEFAULT '{}'",
    )
    _ensure_column(
        conn=conn,
        table_name="memory_semantic_summaries",
        column_name="character_pack_id",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="memory_semantic_summaries",
        column_name="memory_metadata_json",
        column_definition="TEXT NOT NULL DEFAULT '{}'",
    )
    _ensure_column(
        conn=conn,
        table_name="eval_turns",
        column_name="character_pack_id",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="persona_cards",
        column_name="unsuitable_contexts",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="attachment_inbox_items",
        column_name="attachment_handle",
        column_definition="TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        conn=conn,
        table_name="attachment_inbox_items",
        column_name="sequence_no",
        column_definition="INTEGER NOT NULL DEFAULT 0",
    )
    _ensure_column(
        conn=conn,
        table_name="attachment_inbox_items",
        column_name="focus_rank",
        column_definition="INTEGER NOT NULL DEFAULT 0",
    )
    generated_columns = [
        ("generated_handle", "TEXT NOT NULL DEFAULT ''"),
        ("sequence_no", "INTEGER NOT NULL DEFAULT 0"),
        ("status", "TEXT NOT NULL DEFAULT 'ready'"),
        ("output_title", "TEXT NOT NULL DEFAULT ''"),
        ("output_format", "TEXT NOT NULL DEFAULT ''"),
        ("mime_type", "TEXT NOT NULL DEFAULT ''"),
        ("file_ext", "TEXT NOT NULL DEFAULT ''"),
        ("file_size", "INTEGER NOT NULL DEFAULT 0"),
        ("storage_relpath", "TEXT NOT NULL DEFAULT ''"),
        ("source_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("content_card_json", "TEXT NOT NULL DEFAULT '{}'"),
        ("summary", "TEXT NOT NULL DEFAULT ''"),
        ("created_by_tool", "TEXT NOT NULL DEFAULT ''"),
        ("version_of_generated_id", "TEXT NOT NULL DEFAULT ''"),
        ("version_no", "INTEGER NOT NULL DEFAULT 1"),
        ("delivery_status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("last_used_at", "INTEGER NOT NULL DEFAULT 0"),
    ]
    for column_name, column_definition in generated_columns:
        _ensure_column(
            conn=conn,
            table_name="generated_files",
            column_name=column_name,
            column_definition=column_definition,
        )
    _initiative_columns(conn)


def _ensure_column(
    *,
    conn: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    existing_columns = {str(row["name"]) for row in rows}
    if column_name in existing_columns:
        return
    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}")


def _initiative_columns(conn: sqlite3.Connection) -> None:
    """Widen the initiative tables that predate channel/revision bookkeeping.

    `initiative_sessions` only stores one switch per conversation, so widening
    its primary key rebuilds it instead of guessing which channel an existing
    row belonged to; every rule and decision row keeps its own lifetime.
    """

    session_columns = {
        str(row["name"]) for row in conn.execute("PRAGMA table_info(initiative_sessions)").fetchall()
    }
    if session_columns and "channel" not in session_columns:
        conn.execute("ALTER TABLE initiative_sessions RENAME TO initiative_sessions_legacy")
        conn.execute(
            """
            CREATE TABLE initiative_sessions (
                profile_user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                character_pack_id TEXT NOT NULL DEFAULT '',
                channel TEXT NOT NULL DEFAULT 'qq_private',
                enabled INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (profile_user_id, session_id, character_pack_id, channel)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO initiative_sessions (
                profile_user_id, session_id, character_pack_id, channel, enabled, updated_at
            )
            SELECT profile_user_id, session_id, character_pack_id, 'qq_private', enabled, updated_at
            FROM initiative_sessions_legacy
            """
        )
        conn.execute("DROP TABLE initiative_sessions_legacy")
    for table_name, columns in (
        (
            "initiative_rules",
            (
                ("channel", "TEXT NOT NULL DEFAULT 'qq_private'"),
                ("revision", "INTEGER NOT NULL DEFAULT 1"),
                ("target", "TEXT NOT NULL DEFAULT 'chat'"),
                ("execution_json", "TEXT NOT NULL DEFAULT '{}'"),
            ),
        ),
        (
            "initiative_decisions",
            (
                ("channel", "TEXT NOT NULL DEFAULT 'qq_private'"),
                ("item_id", "TEXT NOT NULL DEFAULT ''"),
                ("settled_at", "INTEGER NOT NULL DEFAULT 0"),
                ("execution_json", "TEXT NOT NULL DEFAULT '{}'"),
            ),
        ),
    ):
        if not conn.execute(f"PRAGMA table_info({table_name})").fetchall():
            continue
        for column_name, column_definition in columns:
            _ensure_column(
                conn=conn,
                table_name=table_name,
                column_name=column_name,
                column_definition=column_definition,
            )
    # These indexes must be built after the columns exist: on an older database
    # the tables predate `channel`, so the plain CREATE INDEX in schema.py would
    # fail before the columns are widened.
    for stale in ("idx_initiative_rules_scope", "idx_initiative_decisions_scope"):
        conn.execute(f"DROP INDEX IF EXISTS {stale}")
    if conn.execute("PRAGMA table_info(initiative_rules)").fetchall():
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_initiative_rules_channel_scope
            ON initiative_rules(
                profile_user_id, session_id, character_pack_id, channel, state, created_at
            )
            """
        )
    if conn.execute("PRAGMA table_info(initiative_decisions)").fetchall():
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_initiative_decisions_channel_scope
            ON initiative_decisions(
                profile_user_id, session_id, character_pack_id, channel, outcome, created_at
            )
            """
        )
    _activity_duration_settings(conn)


def _activity_duration_settings(conn: sqlite3.Connection) -> None:
    """Retain saved durations as soft reminders, including pending snapshots."""
    for table, identity in (("initiative_rules", "rule_id"), ("initiative_decisions", "decision_id")):
        if not conn.execute(f"PRAGMA table_info({table})").fetchall():
            continue
        rows = conn.execute(f"SELECT {identity},execution_json FROM {table} "
                            "WHERE execution_json LIKE '%\"max_duration_minutes\"%'").fetchall()
        for row in rows:
            execution = json.loads(row["execution_json"])
            options = execution if table == "initiative_rules" else execution.get("options", {})
            if "max_duration_minutes" not in options:
                continue
            old_duration = options.pop("max_duration_minutes")
            options.setdefault("wrap_up_after_minutes", old_duration)
            conn.execute(f"UPDATE {table} SET execution_json=? WHERE {identity}=?",
                         (json.dumps(execution, ensure_ascii=False, sort_keys=True), row[identity]))
