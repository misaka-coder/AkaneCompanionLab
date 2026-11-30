"""Exercise the fast journal catalog using a temporary real MemCore store."""
import sqlite3
import tempfile
import unittest

from companion_v01.memcore_integration.retrieval.journal_catalog import read_journal_catalog
from tests.test_memcore_retention_anchor_slice import _manager


class WorkbenchMemoryCatalogTests(unittest.TestCase):
    def setUp(self):
        self.manager = _manager(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(self.manager.close)
        self.coords = dict(profile_user_id="fixture", session_id="journal", character_pack_id="pack")
        self.system = self.manager._get_system(**self.coords, warm_index=False)

    def add(self, sid, start, end, *, semantic=False, other=False, **fields):
        system = (self.manager._get_system(**{**self.coords, "session_id": "other"}, warm_index=False)
                  if other else self.system)
        store = system.store
        record = dict(timestamp=fields.pop("timestamp", end), period_start_ts=start, period_end_ts=end,
                      memory_metadata={"mood_tags": ["暖"]}, **fields)
        if semantic:
            return store.add_semantic_summary(namespace=system.namespace,
                record={**record, "semantic_id": sid, "semantic_summary": sid, "recurring_topics": ["topic"]})
        return store.add_summary(namespace=system.namespace,
            record={**record, "summary_id": sid, "diary_summary": sid, "key_events": ["event"]})

    def read(self, **override):
        return read_journal_catalog(self.manager, **{**self.coords, "node_type": "episodic", "date_from": None,
            "date_to": None, "page_size": 2, "after": None, **override})

    def test_scope_visibility_kind_and_native_decode(self):
        self.add("a", 10, 20)
        self.add("b", 10, 20)
        self.add("c", 10, 20)
        self.add("older", 5, 10)
        self.add("foreign", 1, 100, other=True)
        self.add("hidden", 1, 100, retrieval_visibility="explicit")
        self.add("work", 1, 100, kind="memory.working_summary")
        traces = []
        self.system.store._conn.set_trace_callback(traces.append)
        try:
            first = self.read()
            second = self.read(after=first["next_key"])
        finally:
            self.system.store._conn.set_trace_callback(None)
        self.assertEqual([row["summary_id"] for row in first["rows"]], ["c", "b"])
        self.assertEqual([row["summary_id"] for row in second["rows"]], ["a", "older"])
        self.assertEqual(first["next_key"], [20, 10, "b"])
        self.assertIsNone(second["next_key"])
        self.assertEqual(first["matched_card_count"], 4)
        self.assertEqual(second["matched_card_count"], 4)
        self.assertEqual(first["remaining_card_count"], 2)
        self.assertEqual(second["remaining_card_count"], 0)
        self.assertEqual(first["coverage"]["total_cards"], 4)
        self.assertEqual(first["timezone"], self.system.timezone)
        self.assertEqual(first["rows"][0]["memory_metadata"]["mood_tags"], ["暖"])
        self.assertEqual(first["rows"][0]["key_events"], ["event"])
        self.assertFalse(any(" messages" in query.lower() for query in traces), traces)

    def test_local_overlap_and_negative_epoch(self):
        self.add("pre-epoch", -40_000, -30_000)
        self.add("overlap", -40_000, -20_000)
        self.add("next-day", 100_000, 100_100)
        page = self.read(date_from="1970-01-01", date_to="1970-01-01")
        # The fixture MemCore's Asia/Shanghai midnight is -28800 UTC seconds.
        self.assertEqual(page["timezone"], "Asia/Shanghai")
        self.assertEqual([row["summary_id"] for row in page["rows"]], ["overlap"])
        self.assertEqual(page["coverage"], {"earliest_date": "1969-12-31", "latest_date": "1970-01-02", "total_cards": 3})

    def test_legacy_missing_period_columns_fall_back_to_timestamp(self):
        self.system.store.add_summary(namespace=self.system.namespace,
            record={"summary_id": "legacy", "timestamp": 100_000, "diary_summary": "old schema"})
        self.add("earlier", 10, 20)
        page = self.read(page_size=1, date_from="1970-01-02")
        self.assertEqual([row["summary_id"] for row in page["rows"]], ["legacy"])
        self.assertEqual(page["coverage"]["latest_date"], "1970-01-02")
        self.assertEqual(self.read(page_size=1)["next_key"], [100_000, 100_000, "legacy"])

    def test_semantic_sort_is_recency_then_timestamp_then_id(self):
        self.add("a", 10, 40, semantic=True, last_reinforced_ts=200)
        self.add("b", 10, 40, semantic=True, last_reinforced_ts=200)
        self.add("newly-reinforced", 10, 20, semantic=True, last_reinforced_ts=300)
        self.add("older", 30, 50, semantic=True, last_reinforced_ts=100)
        first = self.read(node_type="semantic")
        second = self.read(node_type="semantic", after=first["next_key"])
        self.assertEqual(first["next_key"], [200, 40, "b"])
        self.assertEqual([row["semantic_id"] for row in first["rows"]], ["newly-reinforced", "b"])
        self.assertEqual([row["semantic_id"] for row in second["rows"]], ["a", "older"])
        self.assertEqual(first["rows"][0]["recurring_topics"], ["topic"])

    def test_empty_and_unavailable(self):
        result = self.read()
        self.assertEqual(result["coverage"], {"earliest_date": None, "latest_date": None, "total_cards": 0})
        self.assertEqual(result["rows"], [])
        self.assertIsNone(read_journal_catalog(None, **self.coords, node_type="semantic", date_from=None,
                                               date_to=None, page_size=1, after=None))
        with self.assertRaises(ValueError):
            self.read(after=[0, 0, False])
