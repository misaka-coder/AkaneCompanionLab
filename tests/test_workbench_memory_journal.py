"""Workbench REST DTOs over real, temporary MemCore storage and signed cursors."""
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.channels.desktop.workbench import memory_journal as journal
from tests import test_memcore_sources_batch as fixtures


class WorkbenchMemoryJournalTests(unittest.TestCase):
    setUp_fixture = fixtures.MemcoreSourcesBatchSmokeTests.setUp
    context = fixtures.MemcoreSourcesBatchSmokeTests.context
    seed = fixtures.MemcoreSourcesBatchSmokeTests.seed

    def setUp(self):
        self.setUp_fixture()
        self.workbench = SimpleNamespace(engine=SimpleNamespace(memory_read_policy=self.policy,
            _build_memory_timeline_tool_service=lambda: self.service))
        self.mock_context = patch.object(journal, "journal_context", return_value=self.origin)
        self.mock_context.start()
        self.addCleanup(self.mock_context.stop)

    def read(self, method, **kwargs):
        return method(self.workbench, None, "", conversation="group:200", **kwargs)

    def test_catalog_page_signed_and_scope_bound(self):
        self.seed("first")
        self.seed("second")
        with patch.object(self.system.store, "get_catalog_raw_coverage", side_effect=AssertionError("raw coverage")), \
             patch.object(self.system.store, "get_catalog_participant_refs", side_effect=AssertionError("raw participants")), \
             patch.object(self.service, "browse_memory", side_effect=AssertionError("native browse")):
            first = self.read(journal.read_cards, page_size=1, date_from="1970-01-01")
            second = self.read(journal.read_cards, cursor=first["next_cursor"])
        self.assertEqual(first["status"], "ready", first)
        self.assertEqual(first["matched_card_count"], 2)
        self.assertEqual(first["cards"][0]["memory_id"], "second")
        self.assertEqual(first["cards"][0]["title"], "发言回溯")
        self.assertEqual(first["coverage"], {"earliest_date": "1970-01-01", "latest_date": "1970-01-01", "total_cards": 2})
        self.assertEqual(first["initial_detail"], self.read(journal.read_card, memory_id="second")["card"])
        self.assertNotIn("initial_detail", second)
        self.assertFalse(first["page_complete"])
        cursor = first["next_cursor"]
        self.assertEqual(second["cards"][0]["memory_id"], "first")
        self.assertTrue(second["page_complete"])
        for options in ({"q": "原话"}, {"node_type": "semantic"}, {"page_size": 2}, {"date_to": "2025-01-01"}):
            with self.assertRaisesRegex(journal.JournalReadError, "cursor_"):
                self.read(journal.read_cards, cursor=cursor, **options)
        with self.assertRaisesRegex(journal.JournalReadError, "cursor_invalid"):
            journal.read_cards(self.workbench, None, "", conversation="current", cursor=cursor)
        with self.assertRaisesRegex(journal.JournalReadError, "cursor_invalid"):
            self.read(journal.read_sources, cursor=cursor, memory_id="first")
        with self.assertRaisesRegex(journal.JournalReadError, "cursor_invalid"):
            self.read(journal.read_cards, cursor=cursor + "tampered")

    def test_search_detail_and_sources(self):
        self.seed("first")
        with patch.object(self.service, "browse_memory", wraps=self.service.browse_memory) as native:
            filters = self.read(journal.read_cards, q="原话")
        self.assertEqual(native.call_count, 1)
        self.assertEqual(filters["cards"][0]["node_type"], "episodic", filters)
        self.assertIsInstance(filters["cards"][0]["match_preview"], str)
        self.assertEqual(self.read(journal.read_cards, date_from="2025-01-01")["cards"], [])
        detail = self.read(journal.read_card, memory_id="first")
        self.assertEqual(detail["card"]["summary"], "不应重复进入来源结果的摘要")
        self.assertEqual(detail["card"]["mood_tags"], [])
        with self.assertRaisesRegex(journal.JournalReadError, "memory_not_found"):
            self.read(journal.read_card, memory_id="unavailable")
        first = self.read(journal.read_sources, memory_id="first", page_size=1)
        self.assertEqual(first["kind"], "dialogue")
        self.assertIn("原话", first["items"][0]["text"])
        self.assertFalse(first["page_complete"])
        self.assertTrue(first["next_cursor"])
        second = self.read(journal.read_sources, memory_id="first", cursor=first["next_cursor"])
        self.assertNotEqual(first["items"][0]["source_id"], second["items"][0]["source_id"])
        with self.assertRaisesRegex(journal.JournalReadError, "cursor_invalid"):
            self.read(journal.read_sources, memory_id="another", cursor=first["next_cursor"])
        self.assertNotIn("_host_evidence", str(second))
        self.assertNotIn("state:", str(second))

    def test_summary_search_pages_both_types_without_raw_reads(self):
        self.seed("raw-only")
        for node_type in ("episodic", "semantic"):
            is_episode = node_type == "episodic"
            add = self.system.store.add_summary if is_episode else self.system.store.add_semantic_summary
            id_key, body_key = ("summary_id", "diary_summary") if is_episode else ("semantic_id", "semantic_summary")
            for suffix, ts, body, title, moods in (
                ("older", 100, "Ｃａｆé", "旧标题", ["warm"]),
                ("latest", 300, "只有正文里的 ＣＡＦÉ", "回忆馆", ["WARM"]),
                ("tie", 300, "另一条回忆", "同日另一条", ["warm"]),
                ("miss", 400, "并不匹配 Bearer demo-opaque-credential", "更新但不匹配", ["calm"]),
                ("other-day", 100_000, "回忆", "次日", ["warm"]),
            ):
                add(namespace=self.system.namespace, record={id_key: f"{node_type}-{suffix}", body_key: body,
                    "timestamp": ts, "memory_title": title, "memory_metadata": {"mood_tags": moods}})

            raw_reads = []

            def authorize(action, table, *_):
                if action == sqlite3.SQLITE_READ and table == "messages":
                    raw_reads.append(table)
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            conn = self.system.store._conn
            conn.set_authorizer(authorize)
            try:
                with patch.object(self.system.store, "get_catalog_raw_coverage", side_effect=AssertionError("raw coverage")), \
                     patch.object(self.system.store, "get_catalog_participant_refs", side_effect=AssertionError("raw participants")), \
                     patch.object(self.service, "browse_memory", side_effect=AssertionError("native browse")):
                    first = self.read(journal.read_cards, node_type=node_type, match_scope="summary", page_size=2,
                        q="ＣＡＦÉ\u3000café\t回忆  warm  no-hit", date_to="1970-01-01")
                    second = self.read(journal.read_cards, match_scope="summary", cursor=first["next_cursor"])
                    for token in ("原话", "demo-opaque-credential"):
                        self.assertEqual(self.read(journal.read_cards, node_type=node_type,
                            match_scope="summary", q=token)["cards"], [])
            finally:
                conn.set_authorizer(None)
            self.assertEqual(raw_reads, [])
            self.assertEqual((first["status"], first["conversation"], first["node_type"]), ("ready", "group:200", node_type))
            self.assertEqual([(card["memory_id"], card["matched_terms"], card["mood_tags"]) for card in first["cards"]], [
                (f"{node_type}-tie", ["回忆", "warm"], ["warm"]),
                (f"{node_type}-latest", ["CAFÉ", "回忆", "warm"], ["WARM"]),
            ])
            self.assertEqual(first["matched_card_count"], 3)
            self.assertEqual(first["remaining_card_count"], 1)
            self.assertTrue(second["page_complete"])
            self.assertEqual([card["memory_id"] for card in second["cards"]], [f"{node_type}-older"])
            self.assertEqual(second["cards"][0]["matched_terms"], ["CAFÉ", "warm"])
            if not is_episode:
                self.assertEqual(first["cards"][0]["detail"]["summary"], "另一条回忆")
        legacy = self.read(journal.read_cards, q="原话")
        self.assertEqual([card["memory_id"] for card in legacy["cards"]], ["raw-only"])
        self.assertEqual(legacy, self.read(journal.read_cards, q="原话", match_scope="full"))

    def test_summary_and_full_cursors_are_distinct_even_without_keywords(self):
        self.seed("first")
        self.seed("second")
        for mode in ("summary", "full"):
            cursor = self.read(journal.read_cards, page_size=1, match_scope=mode)["next_cursor"]
            other = "summary" if mode == "full" else "full"
            self.assertTrue(self.read(journal.read_cards, match_scope=mode, cursor=cursor)["page_complete"])
            for options in ({"match_scope": other}, {"match_scope": mode, "q": "changed"}):
                with self.assertRaisesRegex(journal.JournalReadError, "cursor_"):
                    self.read(journal.read_cards, cursor=cursor, **options)
            with self.assertRaisesRegex(journal.JournalReadError, "cursor_invalid"):
                self.read(journal.read_cards, match_scope=mode, cursor=cursor + "tampered")

    def test_semantic_projection(self):
        self.seed("first")
        self.system.store.add_semantic_summary(namespace=self.system.namespace, record={
            "semantic_id": "semantic-one", "timestamp": 350, "memory_title": "回顾",
            "semantic_summary": "已归纳。", "stable_facts": ["一个事实", "Bearer fixture-secret"], "open_loops": ["未结"],
            "memory_metadata": {"mood_tags": ["warm"]},
            "source_summary_ids": ["first"],
        })
        cards = self.read(journal.read_cards, node_type="semantic")
        self.assertEqual(cards["cards"][0]["memory_id"], "semantic-one", cards)
        self.assertEqual(cards["cards"][0]["mood_tags"], ["warm"])
        detail = self.read(journal.read_card, memory_id="semantic-one")["card"]
        self.assertEqual(cards["cards"][0]["detail"], detail)
        self.assertEqual((detail["summary"], detail["stable_facts"][0], detail["open_loops"]),
                         ("已归纳。", "一个事实", ["未结"]))
        self.assertEqual(detail["mood_tags"], ["warm"])
        self.assertNotIn("fixture-secret", str(cards))
        self.assertNotIn("source_summary_ids", str(cards))
        linked = self.read(journal.read_sources, memory_id="semantic-one")
        self.assertEqual(linked["kind"], "linked_cards", linked)
        self.assertEqual(linked["cards"][0]["memory_id"], "first")
