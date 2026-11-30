"""Upgrading a database that was written before channels and revisions existed."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from companion_v01.initiative.service import InitiativeRuleService
from companion_v01.store import MemoryStore

NOW = 1_760_000_000

OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS initiative_rules (
    rule_id TEXT PRIMARY KEY,
    profile_user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    character_pack_id TEXT NOT NULL DEFAULT '',
    trigger_json TEXT NOT NULL,
    reason TEXT NOT NULL,
    intent TEXT NOT NULL DEFAULT '',
    persistence TEXT NOT NULL DEFAULT 'once',
    state TEXT NOT NULL DEFAULT 'armed',
    due_at INTEGER NOT NULL DEFAULT 0,
    expires_at INTEGER NOT NULL DEFAULT 0,
    last_fired_at INTEGER NOT NULL DEFAULT 0,
    fire_count INTEGER NOT NULL DEFAULT 0,
    edge_state_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_initiative_rules_scope
ON initiative_rules(profile_user_id, session_id, state, due_at);
CREATE TABLE IF NOT EXISTS initiative_sessions (
    profile_user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    character_pack_id TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (profile_user_id, session_id, character_pack_id)
);
CREATE TABLE IF NOT EXISTS initiative_decisions (
    decision_id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    profile_user_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    character_pack_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_initiative_decisions_scope
ON initiative_decisions(profile_user_id, session_id, created_at);
"""

_LEGACY_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_initiative_rules_scope\n"
    "ON initiative_rules(profile_user_id, session_id, state, due_at);",
    "CREATE INDEX IF NOT EXISTS idx_initiative_decisions_scope\n"
    "ON initiative_decisions(profile_user_id, session_id, created_at);",
)


def _strip_legacy_indexes(script: str) -> str:
    """Drop the old index statements to model a database that never had them."""
    for statement in _LEGACY_INDEX_STATEMENTS:
        script = script.replace(statement, "")
    return script


class InitiativeUpgradeTests(unittest.TestCase):
    def _rebuild_legacy_database(self, *, with_indexes: bool = True) -> None:
        self._temp.cleanup()
        self._temp = tempfile.TemporaryDirectory()
        self.base = Path(self._temp.name)
        self._write_legacy_database(with_indexes=with_indexes)

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.base = Path(self._temp.name)
        self._write_legacy_database()

    def _write_legacy_database(self, *, with_indexes: bool = True) -> None:
        """Lay down the pre-channel tables the way the old build created them."""
        db_path = self.base / "akane_memory_v01.db"
        conn = sqlite3.connect(db_path)
        conn.executescript(OLD_SCHEMA if with_indexes else _strip_legacy_indexes(OLD_SCHEMA))
        conn.execute(
            "INSERT INTO initiative_rules (rule_id, profile_user_id, session_id, character_pack_id,"
            " trigger_json, reason, state, due_at, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'armed', ?, ?, ?)",
            (
                "init::old",
                "master",
                "qq_pri_900060006",
                "cecilia",
                '{"kind": "timer", "after_minutes": 30}',
                "升级前写下的规则",
                NOW + 1800,
                NOW - 100,
                NOW - 100,
            ),
        )
        conn.execute(
            "INSERT INTO initiative_sessions"
            " (profile_user_id, session_id, character_pack_id, enabled, updated_at)"
            " VALUES ('master', 'qq_pri_900060006', 'cecilia', 1, ?)",
            (NOW - 100,),
        )
        conn.commit()
        conn.close()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_old_rows_gain_a_channel_and_keep_working(self) -> None:
        store = MemoryStore(self.base)
        record = store.get_initiative_rule(
            profile_user_id="master",
            session_id="qq_pri_900060006",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id="init::old",
        )
        self.assertIsNotNone(record, "an upgraded rule must stay readable")
        self.assertEqual(record["channel"], "qq_private")
        self.assertEqual(record["revision"], 1)
        self.assertEqual(record["target"], "chat")
        self.assertEqual(record["execution"], {})
        self.assertEqual(record["reason"], "升级前写下的规则")

        # The old switch row becomes a QQ private switch, not a silent reset.
        self.assertTrue(
            store.get_initiative_enabled(
                profile_user_id="master",
                session_id="qq_pri_900060006",
                character_pack_id="cecilia",
                channel="qq_private",
            )
        )
        self.assertFalse(
            store.get_initiative_enabled(
                profile_user_id="master",
                session_id="qq_pri_900060006",
                character_pack_id="cecilia",
                channel="desktop_pet",
            )
        )

    def test_upgraded_store_accepts_new_rules_and_decisions(self) -> None:
        store = MemoryStore(self.base)
        service = InitiativeRuleService(store=store)
        rule = service.add_rule(
            profile_user_id="master",
            session_id="qq_pri_900060006",
            character_pack_id="cecilia",
            channel="qq_private",
            trigger={"kind": "clock", "at": "22:30", "repeat": "daily"},
            reason="升级之后新写的规则",
            now_ts=NOW,
        )
        self.assertEqual(rule["channel"], "qq_private")
        decision = service.decide(
            profile_user_id="master",
            session_id="qq_pri_900060006",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id=rule["rule_id"],
            note="升级后的第一次决定",
            now_ts=NOW + 5,
        )
        self.assertEqual(decision["outcome"], "silent")
        self.assertEqual(decision["channel"], "qq_private")

    def test_upgrade_without_the_old_indexes_still_opens(self) -> None:
        """An older database may lack the pre-channel indexes by name.

        The table script used to build `idx_initiative_rules_scope` over
        `channel`; that statement resolves columns before the widening
        migration runs, so a database without an index of that name would
        fail to open at all.
        """
        self._rebuild_legacy_database(with_indexes=False)

        store = MemoryStore(self.base)
        record = store.get_initiative_rule(
            profile_user_id="master",
            session_id="qq_pri_900060006",
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id="init::old",
        )
        self.assertEqual(record["reason"], "升级前写下的规则")

    def test_fresh_store_builds_the_channel_indexes(self) -> None:
        self._temp.cleanup()
        self._temp = tempfile.TemporaryDirectory()
        empty = Path(self._temp.name)
        MemoryStore(empty)
        conn = sqlite3.connect(empty / "akane_memory_v01.db")
        try:
            names = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
        finally:
            conn.close()
        self.assertIn("idx_initiative_rules_channel_scope", names)
        self.assertIn("idx_initiative_decisions_channel_scope", names)

    def test_saved_activity_duration_and_pending_snapshot_upgrade_without_rearming(self):
        store = MemoryStore(self.base)
        scope = dict(profile_user_id="master", session_id="master", character_pack_id="cecilia", channel="qq_private")
        record = store.create_initiative_rule(**scope, rule_id="old-activity", target="bilibili_browse",
            trigger={"kind": "timer", "after_minutes": 10}, reason="旧活动", now_ts=NOW,
            execution={"max_duration_minutes": 12, "read_only": True})
        decision = store.record_initiative_decision(**scope, rule_id=record["rule_id"], outcome="pending", reason="旧活动",
            execution={"target": "bilibili_browse", "revision": record["revision"],
                       "options": {"max_duration_minutes": 12, "read_only": True}}, now_ts=NOW)
        for _ in range(2):
            store = MemoryStore(self.base)
            rule = store.get_initiative_rule(**scope, rule_id=record["rule_id"])
            self.assertEqual(rule["execution"], {"wrap_up_after_minutes": 12, "read_only": True})
            self.assertEqual((rule["state"], rule["revision"], rule["fire_count"]), ("armed", 1, 0))
            pending = store.get_initiative_decision(decision["decision_id"], **scope)
            self.assertEqual(pending["outcome"], "pending")
            self.assertEqual(pending["execution"]["options"], rule["execution"])


if __name__ == "__main__":
    unittest.main()
