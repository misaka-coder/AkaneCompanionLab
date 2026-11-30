"""Real SQLite/WAL checks for the SSH memory-only snapshot boundary."""
import gzip
import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest

from scripts.stream_akane_memory import DATABASES, REQUIRED, export_snapshot, import_snapshot, remote_program


class MemoryStreamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.engine = self.source / "users_data/akane_memory_v01"
        self.engine.mkdir(parents=True)
        (self.source / "instance-binding.json").write_text('{"instance_id":"personal"}')
        self.connections = {}
        for name in DATABASES:
            c = sqlite3.connect(self.engine / name)
            c.execute("PRAGMA journal_mode=WAL")
            for table in REQUIRED[name]:
                c.execute(f'CREATE TABLE "{table}"(source_id TEXT PRIMARY KEY, content TEXT, bytes BLOB, number INTEGER, optional TEXT)')
                c.execute(f'INSERT INTO "{table}" VALUES(?,?,?,?,?)', ("id", "记忆\x00台词\n", b"\x00\xff", 3, None))
            c.execute("CREATE TABLE host_jobs(content TEXT)") if name.startswith("akane") else None
            c.execute("PRAGMA user_version=7")
            c.commit()
            self.connections[name] = c
            self.addCleanup(c.close)

    def archive(self, sink=None):
        sink = sink or io.BytesIO()
        export_snapshot(self.source, "personal", sink, min_free=0)
        path = self.root / "snapshot.gz"
        path.write_bytes(sink.getvalue())
        return path

    def test_wal_data_roundtrip_and_operational_tables_excluded(self):
        result = import_snapshot(self.archive(), self.root / "out")
        self.assertEqual(result["status"], "verified")
        self.assertIn("host_jobs", result["snapshot"]["databases"]["akane_memory_v01.db"]["excluded_tables"])
        for name in DATABASES:
            with closing(sqlite3.connect(self.root / "out" / name)) as c:
                self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], 7)
                self.assertEqual(c.execute('SELECT content,bytes FROM "'+REQUIRED[name][0]+'"').fetchone(), ("记忆\x00台词\n", b"\x00\xff"))
                self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='host_jobs'").fetchone())

    def test_both_read_snapshots_are_pinned_before_concurrent_writes(self):
        parent = self
        class ConcurrentSink(io.BytesIO):
            written = False
            def write(self, data):
                if not self.written:
                    self.written = True
                    for name, c in parent.connections.items():
                        c.execute('INSERT INTO "'+REQUIRED[name][0]+'" VALUES(?,?,?,?,?)', ("later", "newer", b"", 4, None))
                        c.commit()
                return super().write(data)
        result = import_snapshot(self.archive(ConcurrentSink()), self.root / "out")
        for name in DATABASES:
            self.assertEqual(result["row_checksums"][name][REQUIRED[name][0]]["count"], 1)
            self.assertEqual(self.connections[name].execute('SELECT count(*) FROM "'+REQUIRED[name][0]+'"').fetchone()[0], 2)

    def test_wrong_identity_and_existing_destination_refused(self):
        with self.assertRaisesRegex(ValueError, "source_instance_mismatch"):
            export_snapshot(self.source, "finance", io.BytesIO(), min_free=0)
        archive = self.archive()
        output = self.root / "out"
        output.mkdir()
        sentinel = output / "existing.db"
        sentinel.write_bytes(b"do not replace")
        with self.assertRaises(FileExistsError):
            import_snapshot(archive, output)
        self.assertEqual(sentinel.read_bytes(), b"do not replace")

    def test_truncation_and_tampering_keep_incomplete_marker(self):
        archive = self.archive()
        records = gzip.decompress(archive.read_bytes()).splitlines()
        archive.write_bytes(gzip.compress(b"\n".join(records[:-1])+b"\n"))
        with self.assertRaisesRegex(ValueError, "snapshot_incomplete"):
            import_snapshot(archive, self.root / "out")
        self.assertTrue((self.root / "out/migration-incomplete.json").exists())
        row = json.loads(records[1]); row[3][2] = "tampered"
        records[1] = json.dumps(row).encode()
        archive.write_bytes(gzip.compress(b"\n".join(records)+b"\n"))
        with self.assertRaisesRegex(ValueError, "checksum_mismatch"):
            import_snapshot(archive, self.root / "out2")

    def test_resource_guard_and_unknown_memcore_table_fail_closed(self):
        with self.assertRaisesRegex(RuntimeError, "source_disk_headroom_low"):
            export_snapshot(self.source, "personal", io.BytesIO(), min_free=10**20)
        c = self.connections["memcore_v01.db"]
        c.execute("CREATE TABLE unrelated_plugin_state(secret TEXT)")
        c.commit()
        with self.assertRaisesRegex(ValueError, "unknown_memcore_tables"):
            self.archive()

    def test_remote_program_compiles_without_project_dependencies(self):
        compile(remote_program("/var/lib/akane/personal", "personal"), "<remote>", "exec")

    def test_non_wal_online_source_refused(self):
        name = "akane_memory_v01.db"
        c = self.connections[name]
        c.close()
        with closing(sqlite3.connect(self.engine / name)) as other:
            other.execute("PRAGMA journal_mode=DELETE")
        with self.assertRaisesRegex(ValueError, "source_requires_wal"):
            self.archive()

    def test_busy_writer_is_retried_without_long_dual_database_hold(self):
        locked = threading.Event()
        def writer():
            with closing(sqlite3.connect(self.engine / "memcore_v01.db")) as c:
                c.execute("BEGIN IMMEDIATE")
                locked.set()
                time.sleep(0.3)
                c.rollback()
        thread = threading.Thread(target=writer)
        thread.start()
        try:
            self.assertTrue(locked.wait(2))
            self.archive()
        finally:
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
