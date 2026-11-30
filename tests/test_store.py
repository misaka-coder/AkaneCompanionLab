from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from companion_v01.store import MemoryStore, MessageSourceIdCollisionError


class MemoryStoreEvalTurnTests(unittest.TestCase):
    def test_database_uses_wal_and_allows_writer_while_reader_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            with store._connect() as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
                connection.execute("CREATE TABLE wal_probe (value INTEGER NOT NULL)")

            with closing(sqlite3.connect(store.db_path, timeout=0.1)) as reader:
                reader.execute("BEGIN")
                reader.execute("SELECT value FROM wal_probe").fetchall()
                with store._connect() as writer:
                    writer.execute("PRAGMA busy_timeout = 100")
                    writer.execute("INSERT INTO wal_probe (value) VALUES (1)")
                reader.rollback()

    def test_failed_write_rolls_back_and_releases_the_connection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            with store._connect() as conn:
                conn.execute("CREATE TABLE transaction_probe (value INTEGER NOT NULL)")

            with self.assertRaisesRegex(RuntimeError, "write_failed"):
                with store._connect() as failed_connection:
                    failed_connection.execute("INSERT INTO transaction_probe VALUES (1)")
                    raise RuntimeError("write_failed")

            with self.assertRaises(sqlite3.ProgrammingError):
                failed_connection.execute("SELECT value FROM transaction_probe")
            with store._connect() as conn:
                conn.execute("PRAGMA busy_timeout = 100")
                conn.execute("INSERT INTO transaction_probe VALUES (2)")
                values = [row[0] for row in conn.execute("SELECT value FROM transaction_probe")]
            self.assertEqual(values, [2])

    def test_reopening_preserves_schema_and_records_and_purges_only_expired_locators(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            message = store.add_message(
                profile_user_id="user_a",
                session_id="session_a",
                character_pack_id="akane_v1",
                role="user",
                content="保留原消息和元数据",
                memory_metadata={"topic": "reopen"},
                timestamp=100,
            )
            now = int(time.time())
            for attachment_id, expires_at in (("expired", now - 60), ("valid", now + 3600), ("permanent", 0)):
                store.set_attachment_private_source(
                    profile_user_id="user_a",
                    session_id="session_a",
                    attachment_id=attachment_id,
                    source_kind="fixture",
                    locator={"file_token": attachment_id},
                    expires_at=expires_at,
                    timestamp=100,
                )
            with store._connect() as conn:
                # Old/retired tables are user data too; opening a Store must not drop them.
                conn.execute("CREATE TABLE retired_fixture (value TEXT NOT NULL)")
                conn.execute("INSERT INTO retired_fixture VALUES ('keep')")
                schema_before = [tuple(row) for row in conn.execute(
                    "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
                )]

            for _ in range(2):
                reopened = MemoryStore(Path(temp_dir))
                self.assertEqual(reopened.db_path, store.db_path)
                self.assertEqual(reopened.get_message_by_source_id(message["source_id"]), message)
                with reopened._connect() as conn:
                    self.assertEqual([tuple(row) for row in conn.execute(
                        "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
                    )], schema_before)
                    self.assertEqual(conn.execute("SELECT value FROM retired_fixture").fetchone()[0], "keep")
                    sources = {row["attachment_id"]: dict(row) for row in conn.execute(
                        "SELECT * FROM attachment_inbox_private_sources"
                    )}
                self.assertEqual(sources["expired"]["locator_json"], "{}")
                self.assertIn('"valid"', sources["valid"]["locator_json"])
                self.assertIn('"permanent"', sources["permanent"]["locator_json"])
                self.assertTrue(all(row["updated_at"] == 100 for row in sources.values()))

    def test_reset_keeps_saved_outputs_and_workspaces_while_clearing_chat_and_attachments(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            message = store.add_message(
                profile_user_id="user_a", session_id="session_a", role="user", content="清理聊天", timestamp=100
            )
            store.add_attachment_inbox_item(
                profile_user_id="user_a", session_id="session_a", attachment_id="attachment::reset", timestamp=100
            )
            store.add_generated_file(
                profile_user_id="user_a", session_id="session_a", generated_id="generated::keep",
                output_title="saved", output_format="txt", storage_relpath="saved.txt", timestamp=100,
            )
            task = store.add_task_workspace(
                profile_user_id="user_a", session_id="session_a", normalized_goal="保留工作记录", timestamp=100
            )
            project = store.add_project_workspace(
                workspace_id="project::keep", display_name="saved", owner_kind="profile", owner_id="user_a",
                actor_scope="user_a", root_relpath="saved", timestamp=100,
            )

            store.reset()

            self.assertIsNone(store.get_message_by_source_id(message["source_id"]))
            self.assertIsNone(store.get_session("user_a", "session_a"))
            self.assertEqual(store.get_task_workspace(task["task_id"]), task)
            self.assertEqual(store.get_project_workspace(project["workspace_id"]), project)
            with store._connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM attachment_inbox_items").fetchone()[0], 0)
                self.assertEqual(conn.execute("SELECT generated_id FROM generated_files").fetchone()[0], "generated::keep")

    def test_attachment_private_source_expires_and_purges_raw_locator(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            store.set_attachment_private_source(
                profile_user_id="user_a",
                session_id="session_a",
                attachment_id="attachment::private_1",
                source_kind="onebot+remote_url",
                locator={
                    "file_token": "opaque-token",
                    "url": "https://media.example/a?signature=private",
                },
                expires_at=101,
                timestamp=100,
            )

            source = store.get_attachment_private_source(
                profile_user_id="user_a",
                session_id="session_a",
                attachment_id="attachment::private_1",
                now=102,
            )
            status = store.get_attachment_private_source_status(
                profile_user_id="user_a",
                session_id="session_a",
                attachment_id="attachment::private_1",
                now=102,
            )
            with store._connect() as conn:
                row = conn.execute(
                    "SELECT locator_json FROM attachment_inbox_private_sources WHERE attachment_id = ?",
                    ("attachment::private_1",),
                ).fetchone()

            self.assertEqual(source["locator"], {})
            self.assertFalse(status["locator_available"])
            self.assertEqual(row["locator_json"], "{}")

    def test_prompt_envelope_column_has_no_runtime_authority_api(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            for method_name in (
                "upsert_message_prompt_envelope",
                "get_message_prompt_envelopes",
                "delete_message_prompt_envelope",
                "prune_message_prompt_envelopes",
            ):
                self.assertFalse(hasattr(store, method_name), method_name)

    def test_legacy_database_adds_character_scope_columns_before_indexes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "akane_memory_v01.db"
            with closing(sqlite3.connect(db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE chat_messages (
                        source_id TEXT PRIMARY KEY,
                        profile_user_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        seq_no INTEGER NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        timestamp INTEGER NOT NULL,
                        date_label TEXT NOT NULL,
                        time_of_day TEXT NOT NULL,
                        semantic_tags_json TEXT NOT NULL,
                        is_summarized INTEGER NOT NULL DEFAULT 0,
                        summary_id TEXT NOT NULL DEFAULT ''
                    );

                    CREATE TABLE memory_summaries (
                        summary_id TEXT PRIMARY KEY,
                        profile_user_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        timestamp INTEGER NOT NULL,
                        date_label TEXT NOT NULL,
                        time_of_day TEXT NOT NULL,
                        period_label TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        importance REAL NOT NULL,
                        diary_summary TEXT NOT NULL,
                        key_events_json TEXT NOT NULL,
                        core_facts_json TEXT NOT NULL,
                        semantic_tags_json TEXT NOT NULL,
                        source_start_seq INTEGER NOT NULL,
                        source_end_seq INTEGER NOT NULL,
                        source_ids_json TEXT NOT NULL
                    );

                    CREATE TABLE memory_semantic_summaries (
                        semantic_id TEXT PRIMARY KEY,
                        profile_user_id TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        created_at INTEGER NOT NULL,
                        timestamp INTEGER NOT NULL,
                        period_start_ts INTEGER NOT NULL,
                        period_end_ts INTEGER NOT NULL,
                        date_label TEXT NOT NULL,
                        time_of_day TEXT NOT NULL,
                        importance REAL NOT NULL,
                        semantic_summary TEXT NOT NULL,
                        stable_facts_json TEXT NOT NULL,
                        recurring_topics_json TEXT NOT NULL,
                        important_people_json TEXT NOT NULL,
                        open_loops_json TEXT NOT NULL,
                        semantic_tags_json TEXT NOT NULL,
                        source_summary_ids_json TEXT NOT NULL,
                        reinforcement_count INTEGER NOT NULL DEFAULT 1,
                        last_reinforced_ts INTEGER NOT NULL
                    );

                    CREATE TABLE eval_turns (
                        trace_id TEXT PRIMARY KEY,
                        created_at INTEGER NOT NULL,
                        session_id TEXT NOT NULL,
                        profile_user_id TEXT NOT NULL,
                        user_message TEXT NOT NULL,
                        router_json TEXT NOT NULL,
                        verifier_json TEXT NOT NULL,
                        final_json TEXT NOT NULL
                    );

                    CREATE TABLE chat_sessions (
                        session_id TEXT PRIMARY KEY,
                        profile_user_id TEXT NOT NULL,
                        display_title TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO chat_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("legacy::message", "user_a", "session_a", 1, "user", "原有内容", 100, "2026-01-01", "night", "[]", 0, ""),
                )
                conn.execute(
                    "INSERT INTO chat_sessions VALUES (?, ?, ?, ?, ?)",
                    ("session_a", "user_a", "原有标题", 100, 100),
                )
                conn.commit()

            store = MemoryStore(Path(temp_dir))
            legacy_message = store.get_message_by_source_id("legacy::message")
            self.assertEqual(legacy_message["content"], "原有内容")
            self.assertEqual(legacy_message["character_pack_id"], "")
            self.assertEqual(legacy_message["memory_metadata"], {})
            self.assertEqual(store.get_session("user_a", "session_a")["display_title"], "原有标题")

            with closing(sqlite3.connect(db_path)) as conn:
                for table_name in (
                    "chat_messages",
                    "memory_summaries",
                    "memory_semantic_summaries",
                    "eval_turns",
                    "chat_sessions",
                ):
                    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
                    self.assertIn("character_pack_id", columns)
                    if table_name in {"chat_messages", "memory_summaries", "memory_semantic_summaries"}:
                        self.assertIn("memory_metadata_json", columns)
                    if table_name == "chat_messages":
                        self.assertIn("prompt_envelope_text", columns)

                summary_columns = {row[1] for row in conn.execute("PRAGMA table_info(memory_summaries)").fetchall()}
                self.assertIn("is_semanticized", summary_columns)

                indexes = {
                    row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
                }
                self.assertIn("idx_chat_profile_character_time", indexes)
                self.assertIn("idx_summary_profile_character_time", indexes)
                self.assertIn("idx_summary_semanticized", indexes)
                self.assertIn("idx_semantic_profile_character_time", indexes)
                self.assertIn("idx_chat_sessions_profile_character_updated", indexes)

    def test_attachment_handle_sequence_uses_visible_prefix_not_kind(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            document_item = store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="master",
                kind="document",
                origin_name="notes.pdf",
                timestamp=100,
            )

            file_item = store.add_attachment_inbox_item(
                profile_user_id="master",
                session_id="master",
                kind="file",
                origin_name="video.mp4",
                timestamp=101,
            )

            self.assertEqual(document_item["attachment_handle"], "file_001")
            self.assertEqual(file_item["attachment_handle"], "file_002")

    def test_session_titles_can_be_listed_and_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            first = store.ensure_session(profile_user_id="user_a", session_id="session_a", timestamp=100)
            second = store.ensure_session(profile_user_id="user_a", session_id="session_b", timestamp=200)

            sessions = store.list_sessions("user_a")

            self.assertEqual(first["display_title"], "新的对话")
            self.assertEqual(second["display_title"], "新的对话 2")
            self.assertEqual([item["session_id"] for item in sessions], ["session_b", "session_a"])

            renamed = store.rename_session(
                profile_user_id="user_a",
                session_id="session_a",
                display_title="蓝桥杯复习",
                timestamp=300,
            )
            self.assertIsNotNone(renamed)
            self.assertEqual(renamed["display_title"], "蓝桥杯复习")
            self.assertEqual(store.get_session("user_a", "session_a")["display_title"], "蓝桥杯复习")

    def test_get_session_messages_returns_most_recent_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            for index in range(1, 6):
                store.add_message(
                    profile_user_id="user_a",
                    session_id="session_a",
                    role="user" if index % 2 else "assistant",
                    content=f"message-{index}",
                    timestamp=100 + index,
                )

            recent_messages = store.get_session_messages(
                profile_user_id="user_a",
                session_id="session_a",
                limit=3,
            )

            self.assertEqual([item["seq_no"] for item in recent_messages], [3, 4, 5])
            self.assertEqual([item["content"] for item in recent_messages], ["message-3", "message-4", "message-5"])

            older_messages = store.get_session_messages(
                profile_user_id="user_a",
                session_id="session_a",
                before_seq=4,
                limit=2,
            )

            self.assertEqual([item["seq_no"] for item in older_messages], [2, 3])

    def test_add_message_reuses_matching_caller_source_id_without_duplicate_notification(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            notifications: list[dict[str, object]] = []
            store.set_message_write_callback(lambda message: notifications.append(message))
            kwargs = {
                "profile_user_id": "user_a",
                "session_id": "session_a",
                "character_pack_id": "akane_v1",
                "role": "user",
                "content": "同一条财经事件",
                "source_id": "plugin-event:stable-source",
            }

            first = store.add_message(**kwargs, timestamp=100)
            duplicate = store.add_message(**kwargs, timestamp=200)
            messages = store.get_session_messages(
                profile_user_id="user_a",
                session_id="session_a",
                character_pack_id="akane_v1",
                limit=10,
            )

            self.assertEqual(first, duplicate)
            self.assertEqual(duplicate["timestamp"], 100)
            self.assertEqual(len(messages), 1)
            self.assertEqual(len(notifications), 1)

    def test_add_message_rejects_caller_source_id_collision_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            original = store.add_message(
                profile_user_id="user_a",
                session_id="session_a",
                character_pack_id="akane_v1",
                role="user",
                content="原始财经事件",
                source_id="plugin-event:collision",
                timestamp=100,
            )
            collisions = (
                {"profile_user_id": "user_b"},
                {"session_id": "session_b"},
                {"character_pack_id": "other_character"},
                {"role": "assistant"},
                {"content": "被篡改的财经事件"},
            )

            for overrides in collisions:
                kwargs = {
                    "profile_user_id": "user_a",
                    "session_id": "session_a",
                    "character_pack_id": "akane_v1",
                    "role": "user",
                    "content": "原始财经事件",
                    "source_id": "plugin-event:collision",
                    **overrides,
                }
                with self.subTest(overrides=overrides):
                    with self.assertRaises(MessageSourceIdCollisionError) as raised:
                        store.add_message(**kwargs, timestamp=200)
                    self.assertEqual(raised.exception.status, "collision")
                    self.assertEqual(raised.exception.reason, "message_source_id_collision")

            self.assertEqual(store.get_message_by_source_id("plugin-event:collision"), original)

    def test_memory_metadata_round_trips_across_memory_layers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            raw_metadata = {
                "keywords": ["可乐", "饮料"],
                "subject_scopes": ["user"],
                "categories": ["preference"],
                "importance": 0.7,
                "confidence": 0.8,
            }
            summary_metadata = {
                "keywords": ["学习规划"],
                "subject_scopes": ["user"],
                "categories": ["plan_goal"],
                "importance": 0.82,
                "confidence": 0.84,
            }
            semantic_metadata = {
                "keywords": ["长期学习"],
                "subject_scopes": ["user"],
                "categories": ["plan_goal"],
                "importance": 0.9,
                "confidence": 0.86,
            }

            raw = store.add_message(
                profile_user_id="master",
                session_id="session-1",
                role="user",
                content="我喜欢喝可乐。",
                timestamp=100,
                memory_metadata=raw_metadata,
            )
            summary = store.add_summary(
                profile_user_id="master",
                session_id="session-1",
                timestamp=200,
                date_label="2026-06-05",
                time_of_day="night",
                period_label="学习片段",
                event_type="学习",
                importance=0.82,
                diary_summary="主人聊了学习规划。",
                key_events=["整理复习计划"],
                core_facts=["用户在整理复习计划"],
                semantic_tags=["学习", "规划"],
                source_start_seq=1,
                source_end_seq=1,
                source_ids=[raw["source_id"]],
                memory_metadata=summary_metadata,
            )
            semantic = store.add_semantic_summary(
                profile_user_id="master",
                session_id="session-1",
                timestamp=300,
                period_start_ts=200,
                period_end_ts=300,
                date_label="2026-06-05",
                time_of_day="night",
                importance=0.9,
                semantic_summary="主人长期关注学习规划。",
                stable_facts=["用户长期关注学习规划"],
                recurring_topics=["学习规划"],
                important_people=[],
                open_loops=[],
                semantic_tags=["学习", "规划"],
                source_summary_ids=[summary["summary_id"]],
                memory_metadata=semantic_metadata,
            )

            self.assertEqual(store.get_message_by_source_id(raw["source_id"])["memory_metadata"], raw_metadata)
            self.assertEqual(store.get_summary_by_id(summary["summary_id"])["memory_metadata"], summary_metadata)
            self.assertEqual(
                store.get_semantic_summary_by_id(semantic["semantic_id"])["memory_metadata"], semantic_metadata
            )

    def test_character_pack_id_scopes_raw_and_visible_memory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            store.add_message(
                profile_user_id="master",
                session_id="shared_session",
                character_pack_id="akane",
                role="user",
                content="Akane remembers the blue notebook.",
                timestamp=100,
            )
            store.add_message(
                profile_user_id="master",
                session_id="shared_session",
                character_pack_id="kaju",
                role="user",
                content="Kaju remembers the lunchbox.",
                timestamp=101,
            )
            store.add_summary(
                profile_user_id="master",
                session_id="session_akane",
                character_pack_id="akane",
                timestamp=200,
                date_label="2026-06-05",
                time_of_day="night",
                period_label="night chat",
                event_type="daily",
                importance=0.7,
                diary_summary="Akane talked about a blue notebook.",
                key_events=["blue notebook"],
                core_facts=["blue notebook"],
                semantic_tags=["notebook"],
                source_start_seq=1,
                source_end_seq=1,
                source_ids=["akane-msg"],
            )
            store.add_summary(
                profile_user_id="master",
                session_id="session_kaju",
                character_pack_id="kaju",
                timestamp=201,
                date_label="2026-06-05",
                time_of_day="night",
                period_label="night chat",
                event_type="daily",
                importance=0.7,
                diary_summary="Kaju talked about a lunchbox.",
                key_events=["lunchbox"],
                core_facts=["lunchbox"],
                semantic_tags=["lunchbox"],
                source_start_seq=1,
                source_end_seq=1,
                source_ids=["kaju-msg"],
            )
            store.add_semantic_summary(
                profile_user_id="master",
                session_id="session_akane",
                character_pack_id="akane",
                timestamp=300,
                period_start_ts=200,
                period_end_ts=300,
                date_label="2026-06-05",
                time_of_day="night",
                importance=0.8,
                semantic_summary="Akane has a blue notebook memory.",
                stable_facts=["blue notebook"],
                recurring_topics=["stationery"],
                important_people=[],
                open_loops=[],
                semantic_tags=["notebook"],
                source_summary_ids=["akane-summary"],
            )
            store.add_semantic_summary(
                profile_user_id="master",
                session_id="session_kaju",
                character_pack_id="kaju",
                timestamp=301,
                period_start_ts=201,
                period_end_ts=301,
                date_label="2026-06-05",
                time_of_day="night",
                importance=0.8,
                semantic_summary="Kaju has a lunchbox memory.",
                stable_facts=["lunchbox"],
                recurring_topics=["food"],
                important_people=[],
                open_loops=[],
                semantic_tags=["lunchbox"],
                source_summary_ids=["kaju-summary"],
            )

            akane_raw = store.get_unsummarized_messages("shared_session", character_pack_id="akane")
            kaju_raw = store.get_unsummarized_messages("shared_session", character_pack_id="kaju")
            akane_episodic = store.get_visible_episodic_summaries("master", character_pack_id="akane")
            kaju_semantic = store.get_recent_semantic_summaries("master", character_pack_id="kaju")

            self.assertEqual([item["content"] for item in akane_raw], ["Akane remembers the blue notebook."])
            self.assertEqual([item["content"] for item in kaju_raw], ["Kaju remembers the lunchbox."])
            self.assertEqual([item["character_pack_id"] for item in akane_episodic], ["akane"])
            self.assertEqual([item["semantic_summary"] for item in kaju_semantic], ["Kaju has a lunchbox memory."])

    def test_context_slice_can_scope_same_session_character_pack_sequences(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            akane_first = store.add_message(
                profile_user_id="master",
                session_id="shared_session",
                character_pack_id="akane",
                role="user",
                content="akane first",
                timestamp=100,
            )
            store.add_message(
                profile_user_id="master",
                session_id="shared_session",
                character_pack_id="akane",
                role="assistant",
                content="akane second",
                timestamp=101,
            )
            store.add_message(
                profile_user_id="master",
                session_id="shared_session",
                character_pack_id="kaju",
                role="user",
                content="kaju first",
                timestamp=102,
            )
            store.add_message(
                profile_user_id="master",
                session_id="shared_session",
                character_pack_id="kaju",
                role="assistant",
                content="kaju second",
                timestamp=103,
            )

            akane_slice = store.get_context_slice(
                "shared_session",
                akane_first["seq_no"],
                window=1,
                profile_user_id="master",
                character_pack_id="akane",
            )
            kaju_first = store.get_message_by_seq_no(
                "shared_session",
                1,
                profile_user_id="master",
                character_pack_id="kaju",
            )

            self.assertEqual([item["content"] for item in akane_slice], ["akane first", "akane second"])
            self.assertEqual(kaju_first["content"], "kaju first")

    def test_get_latest_eval_turn_returns_most_recent_final_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            store.append_eval_turn(
                trace_id="trace_1",
                session_id="session_a",
                profile_user_id="user_a",
                user_message="first",
                router_json={"route": "direct_answer"},
                verifier_json={"match_result": "skip"},
                final_json={
                    "emotion": "normal",
                    "character": {"outfit": "校服"},
                    "scene": {"major": "school", "minor": "classroom", "background": "evening", "bgm": "evening"},
                },
            )
            store.append_eval_turn(
                trace_id="trace_2",
                session_id="session_a",
                profile_user_id="user_a",
                user_message="second",
                router_json={"route": "direct_answer"},
                verifier_json={"match_result": "skip"},
                final_json={
                    "emotion": "battle_focus",
                    "character": {"outfit": "armor"},
                    "scene": {
                        "major": "battlefield",
                        "minor": "frontline",
                        "background": "siege_fire",
                        "bgm": "war_drums",
                    },
                },
            )

            latest = store.get_latest_eval_turn("session_a")

            self.assertIsNotNone(latest)
            self.assertEqual(latest["trace_id"], "trace_2")
            self.assertEqual(latest["final_json"]["character"]["outfit"], "armor")
            self.assertEqual(latest["final_json"]["scene"]["bgm"], "war_drums")

    def test_get_latest_eval_turn_for_session_is_profile_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            store.append_eval_turn(
                trace_id="trace_user_a",
                session_id="session_shared",
                profile_user_id="user_a",
                user_message="hello",
                router_json={"route": "direct_answer"},
                verifier_json={"match_result": "skip"},
                final_json={"speech": "给 user_a 的回复"},
            )
            store.append_eval_turn(
                trace_id="trace_user_b",
                session_id="session_shared",
                profile_user_id="user_b",
                user_message="hello",
                router_json={"route": "direct_answer"},
                verifier_json={"match_result": "skip"},
                final_json={"speech": "给 user_b 的回复"},
            )

            latest = store.get_latest_eval_turn_for_session(
                profile_user_id="user_a",
                session_id="session_shared",
            )

            self.assertIsNotNone(latest)
            self.assertEqual(latest["trace_id"], "trace_user_a")
            self.assertEqual(latest["final_json"]["speech"], "给 user_a 的回复")

    def test_claim_due_reminders_marks_rows_as_fired(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            reminder = store.add_reminder(
                profile_user_id="user_a",
                session_id="session_a",
                content="复习微积分",
                due_ts=100,
                raw_time_text="明天晚上八点",
            )

            claimed = store.claim_due_reminders(
                profile_user_id="user_a",
                session_id="session_a",
                now_ts=120,
            )

            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0]["reminder_id"], reminder["reminder_id"])
            self.assertEqual(claimed[0]["status"], "fired")
            self.assertEqual(claimed[0]["fired_at"], 120)

            claimed_again = store.claim_due_reminders(
                profile_user_id="user_a",
                session_id="session_a",
                now_ts=130,
            )
            self.assertEqual(claimed_again, [])

    def test_list_and_cancel_pending_reminders(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            reminder = store.add_reminder(
                profile_user_id="user_a",
                session_id="session_a",
                content="背单词",
                due_ts=200,
                raw_time_text="明天早上",
            )

            pending = store.list_reminders(
                profile_user_id="user_a",
                session_id="session_a",
                status="pending",
            )
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["reminder_id"], reminder["reminder_id"])

            cancelled = store.cancel_reminder(
                profile_user_id="user_a",
                session_id="session_a",
                reminder_id=reminder["reminder_id"],
                cancelled_at=250,
            )
            self.assertIsNotNone(cancelled)
            self.assertEqual(cancelled["status"], "cancelled")

            pending_after = store.list_reminders(
                profile_user_id="user_a",
                session_id="session_a",
                status="pending",
            )
            self.assertEqual(pending_after, [])

    def test_historical_index_flag_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            kept = store.add_message(
                profile_user_id="user_a",
                session_id="session_a",
                role="user",
                content="普通聊天",
                timestamp=100,
                semantic_tags=["普通"],
                index_in_vector=True,
            )
            skipped = store.add_message(
                profile_user_id="user_a",
                session_id="session_a",
                role="user",
                content="你还记得吗",
                timestamp=101,
                semantic_tags=["测试"],
                index_in_vector=False,
            )

            kept_row = store.get_message_by_source_id(kept["source_id"])
            skipped_row = store.get_message_by_source_id(skipped["source_id"])

            self.assertIsNotNone(kept_row)
            self.assertIsNotNone(skipped_row)
            self.assertTrue(kept_row["index_in_vector"])
            self.assertFalse(skipped_row["index_in_vector"])

    def test_semantic_summary_round_trip_and_visible_episodic_filter(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            summary_1 = store.add_summary(
                profile_user_id="user_a",
                session_id="session_a",
                timestamp=100,
                date_label="2026-04-10",
                time_of_day="afternoon",
                period_label="上课前",
                event_type="日常",
                importance=0.6,
                diary_summary="主人提到下午要去上课。",
                key_events=["准备去教室"],
                core_facts=["下午有课"],
                semantic_tags=["上课", "下午"],
                source_start_seq=1,
                source_end_seq=4,
                source_ids=["msg-1", "msg-2"],
            )
            summary_2 = store.add_summary(
                profile_user_id="user_a",
                session_id="session_a",
                timestamp=200,
                date_label="2026-04-10",
                time_of_day="night",
                period_label="下课后",
                event_type="日常",
                importance=0.7,
                diary_summary="主人回来说课上得还行。",
                key_events=["回来报平安"],
                core_facts=["晚上回来了"],
                semantic_tags=["回来", "课程"],
                source_start_seq=5,
                source_end_seq=8,
                source_ids=["msg-3", "msg-4"],
            )

            semantic = store.add_semantic_summary(
                profile_user_id="user_a",
                session_id="session_a",
                timestamp=200,
                period_start_ts=90,
                period_end_ts=200,
                date_label="2026-04-10",
                time_of_day="night",
                importance=0.8,
                semantic_summary="主人这段时间反复提到课程安排，我记住他最近确实在忙学习。",
                stable_facts=["最近有课", "学习安排重要"],
                recurring_topics=["上课", "复习"],
                important_people=[],
                open_loops=["还要继续复习"],
                semantic_tags=["课程", "学习"],
                source_summary_ids=[summary_1["summary_id"]],
            )
            store.mark_summaries_semanticized([summary_1["summary_id"]], semantic["semantic_id"])

            visible_episodic = store.get_visible_episodic_summaries("user_a", limit=10)
            recent_semantic = store.get_recent_semantic_summaries("user_a", limit=3)
            summary_1_reloaded = store.get_summary_by_id(summary_1["summary_id"])
            semantic_record = store.get_record_by_source_id(semantic["semantic_id"])

            self.assertEqual([item["summary_id"] for item in visible_episodic], [summary_2["summary_id"]])
            self.assertEqual(len(recent_semantic), 1)
            self.assertEqual(recent_semantic[0]["semantic_id"], semantic["semantic_id"])
            self.assertEqual(summary_1_reloaded["is_semanticized"], 1)
            self.assertEqual(summary_1_reloaded["semantic_id"], semantic["semantic_id"])
            self.assertEqual(semantic_record["entry_type"], "semantic_summary")
            self.assertIn("学习安排重要", semantic_record["stable_facts"])

    def test_update_semantic_summary_persists_reinforcement_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            semantic = store.add_semantic_summary(
                profile_user_id="user_a",
                session_id="session_a",
                timestamp=200,
                period_start_ts=90,
                period_end_ts=200,
                date_label="2026-04-10",
                time_of_day="night",
                importance=0.7,
                semantic_summary="主人最近总在聊学习安排。",
                stable_facts=["最近在学习"],
                recurring_topics=["复习"],
                important_people=[],
                open_loops=["还要继续复习"],
                semantic_tags=["学习", "复习"],
                source_summary_ids=["summary::1"],
            )

            updated = store.update_semantic_summary(
                semantic_id=semantic["semantic_id"],
                timestamp=260,
                period_start_ts=90,
                period_end_ts=260,
                date_label="2026-04-11",
                time_of_day="morning",
                importance=0.85,
                semantic_summary="主人最近持续在推进学习安排，而且复习节奏更明确了。",
                stable_facts=["最近在学习", "复习节奏更明确"],
                recurring_topics=["复习", "课程安排"],
                important_people=["老师"],
                open_loops=["还要继续复习"],
                semantic_tags=["学习", "复习", "课程安排"],
                source_summary_ids=["summary::1", "summary::2"],
                reinforcement_count=2,
                last_reinforced_ts=260,
            )

            self.assertIsNotNone(updated)
            self.assertEqual(updated["reinforcement_count"], 2)
            self.assertEqual(updated["last_reinforced_ts"], 260)
            self.assertEqual(updated["period_end_ts"], 260)
            self.assertIn("老师", updated["important_people"])
            self.assertEqual(updated["source_summary_ids"], ["summary::1", "summary::2"])

    def test_session_character_mismatch_does_not_overwrite_existing_session_owner(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))
            created = store.ensure_session(
                profile_user_id="user_a",
                session_id="session_a",
                character_pack_id="reimu",
                timestamp=100,
            )

            reused = store.ensure_session(
                profile_user_id="user_a",
                session_id="session_a",
                character_pack_id="akane_v1",
                timestamp=110,
            )

            fetched = store.get_session("user_a", "session_a")
            self.assertEqual(created["character_pack_id"], "reimu")
            self.assertEqual(reused["character_pack_id"], "reimu")
            self.assertEqual(fetched["character_pack_id"], "reimu")

    def test_vision_observation_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = MemoryStore(Path(temp_dir))

            created = store.upsert_vision_observation(
                observation_type="scene",
                resource_fingerprint="fingerprint_1",
                target_id="school::classroom::evening",
                source_path="assets/scenes/school/classroom/evening.png",
                public_path="/assets/scenes/school/classroom/evening.png",
                prompt_version="v1",
                provider="override",
                model_name="override",
                status="ready",
                summary="黄昏教室，窗边有暖光。",
                observation={
                    "type": "scene_observation",
                    "summary": "黄昏教室，窗边有暖光。",
                    "entities": ["教室", "窗边"],
                    "mood_tags": ["黄昏", "安静"],
                    "uncertainty": [],
                },
                timestamp=100,
            )
            fetched = store.get_vision_observation(
                observation_type="scene",
                resource_fingerprint="fingerprint_1",
                prompt_version="v1",
            )

            self.assertEqual(created["status"], "ready")
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched["target_id"], "school::classroom::evening")
            self.assertEqual(fetched["provider"], "override")
            self.assertEqual(fetched["observation"]["mood_tags"], ["黄昏", "安静"])


if __name__ == "__main__":
    unittest.main()
