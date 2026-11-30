"""Retired media gifts must neither run nor erase historical local data."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from companion_v01.configuration import catalog
from companion_v01.configuration.overrides import SettingsOverrideStore, load_saved_overrides
from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.store import MemoryStore


class MediaGiftRetirementTests(unittest.TestCase):
    def test_new_store_does_not_create_media_gifts_or_session_focus(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = MemoryStore(root)
            session = store.ensure_session(profile_user_id="owner", session_id="desktop", timestamp=100)
            with store._connect() as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                fields = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
            self.assertNotIn("user_media_assets", tables)
            self.assertFalse(any("gift" in name for name in fields))
            self.assertEqual(session["profile_user_id"], "owner")
            self.assertFalse((root / "user_assets").exists())
            # Reset must also work when the historical table never existed.
            store.reset()
            self.assertIsNone(store.get_session("owner", "desktop"))

    def test_existing_media_rows_schema_and_files_survive_open_and_reset(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = MemoryStore(root)
            store.ensure_session(profile_user_id="owner", session_id="desktop", timestamp=100)
            with store._connect() as conn:
                conn.executescript("""
                    CREATE TABLE user_media_assets (
                        asset_id TEXT PRIMARY KEY,
                        status TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        historical_bytes BLOB NOT NULL
                    );
                    ALTER TABLE chat_sessions ADD COLUMN current_gift_focus_asset_id TEXT NOT NULL DEFAULT '';
                    ALTER TABLE chat_sessions ADD COLUMN current_gift_focus_updated_at INTEGER NOT NULL DEFAULT 0;
                    UPDATE chat_sessions SET current_gift_focus_asset_id = 'old-image', current_gift_focus_updated_at = 99;
                """)
                conn.executemany("INSERT INTO user_media_assets VALUES (?, ?, ?, ?)", [
                    ("old-image", "offered", '{ "caption": "保留旧格式" }', b"\x00\xff"),
                    ("old-audio", "saved", '{"container_type":"music_box"}', b"\x01\xfe"),
                ])
                rows = [tuple(r) for r in conn.execute("SELECT * FROM user_media_assets ORDER BY asset_id")]
                schema = [tuple(r) for r in conn.execute("PRAGMA table_info(user_media_assets)")]
            old_file = root / "user_assets" / "images" / "old-image.png"
            old_file.parent.mkdir(parents=True)
            old_file.write_bytes(b"historical-original-image")

            reopened = MemoryStore(root)
            renamed = reopened.ensure_session(
                profile_user_id="owner", session_id="desktop", display_title="仍可聊天", timestamp=101,
            )
            self.assertEqual(renamed["display_title"], "仍可聊天")
            self.assertNotIn("current_gift_focus_asset_id", renamed)
            with reopened._connect() as conn:
                focus = conn.execute("SELECT current_gift_focus_asset_id FROM chat_sessions").fetchone()[0]
            self.assertEqual(focus, "old-image")

            engine = AkaneMemoryEngine(root, settings=BotSettingsView(vision_enabled=False))
            try:
                self.assertFalse(hasattr(engine, "gift_service"))
                self.assertFalse(hasattr(engine, "artifact_service"))
                engine.store.reset()
            finally:
                engine.close()
            with closing(sqlite3.connect(store.db_path)) as conn:
                self.assertEqual(conn.execute("SELECT * FROM user_media_assets ORDER BY asset_id").fetchall(), rows)
                self.assertEqual(conn.execute("PRAGMA table_info(user_media_assets)").fetchall(), schema)
            self.assertEqual(old_file.read_bytes(), b"historical-original-image")

    def test_saved_retired_switch_is_ignored_without_rewriting_user_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SettingsOverrideStore(Path(temporary) / "settings.json")
            store.save({"VISION_AUTO_GIFT_OBSERVE": True, "TOOL_ROUND_HARD_LIMIT": 7})
            original = store.path.read_bytes()
            self.assertEqual(load_saved_overrides(store), {"TOOL_ROUND_HARD_LIMIT": 7})
            self.assertEqual(store.path.read_bytes(), original)
        self.assertNotIn("VISION_AUTO_GIFT_OBSERVE", catalog.declared_keys())
        settings = BotSettingsView.from_config(SimpleNamespace(VISION_AUTO_GIFT_OBSERVE=True))
        self.assertFalse(hasattr(settings, "vision_auto_gift_observe"))
        with self.assertRaisesRegex(ValueError, "bot_settings_unknown_field"):
            settings.overlay({"vision_auto_gift_observe": True})


if __name__ == "__main__":
    unittest.main()
