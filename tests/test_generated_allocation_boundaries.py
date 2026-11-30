"""Generated handle transaction and allocation regression tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from companion_v01.store import MemoryStore


class GeneratedAllocationBoundaryTests(unittest.TestCase):
    def test_concurrent_stores_reserve_writer_before_reading_sequence(self):
        with tempfile.TemporaryDirectory() as temporary:
            stores = [MemoryStore(Path(temporary)) for _ in range(6)]
            transactional_reads = []

            def observe_connections(store):
                original = store._connect

                @contextmanager
                def connect():
                    with original() as conn:
                        def trace(sql):
                            if "MAX(sequence_no)" in sql:
                                transactional_reads.append(conn.in_transaction)
                        conn.set_trace_callback(trace)
                        yield conn
                store._connect = connect

            for store in stores:
                observe_connections(store)
            start = threading.Barrier(len(stores))

            def register_batch(store):
                start.wait(timeout=5)
                return [store.add_generated_file(
                    profile_user_id="user", session_id="session", output_title="same title",
                    output_format="txt", storage_relpath=f"output-{index}.txt",
                ) for index in range(8)]

            with ThreadPoolExecutor(max_workers=len(stores)) as pool:
                results = [item for batch in pool.map(register_batch, stores) for item in batch]
            self.assertEqual(len(results), 48)
            self.assertEqual(len({item["generated_handle"] for item in results}), 48)
            self.assertEqual(sorted(item["sequence_no"] for item in results), list(range(1, 49)))
            self.assertEqual(transactional_reads, [True] * 48)
            self.assertEqual(len(stores[0].list_generated_files(
                profile_user_id="user", session_id="session", limit=100,
            )), 48)

    def test_explicit_conflicts_rollback_and_scope_sequences_remain_independent(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = MemoryStore(Path(temporary))
            args = dict(profile_user_id="user", session_id="session", output_title="result",
                        output_format="txt", storage_relpath="result.txt")
            first = store.add_generated_file(**args, generated_handle="gen_010", generated_id="original")
            with self.assertRaises(sqlite3.IntegrityError):
                store.add_generated_file(**args, generated_handle="gen_010")
            with self.assertRaises(sqlite3.IntegrityError):
                store.add_generated_file(**args, generated_id="original")
            second = store.add_generated_file(**args)
            self.assertEqual(first["generated_handle"], "gen_010")
            self.assertEqual(second["generated_handle"], "gen_011")
            for other in ({"profile_user_id": "other"}, {"session_id": "other"}):
                self.assertEqual(store.add_generated_file(**{**args, **other})["generated_handle"], "gen_001")


if __name__ == "__main__":
    unittest.main()
