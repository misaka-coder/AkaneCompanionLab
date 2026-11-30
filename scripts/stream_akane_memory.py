"""Stream a WAL-aware, memory-only snapshot over SSH without remote backup files.

This does not stop channels, copy deployment secrets or activate a destination.
Take a fresh snapshot after ingress/draining at the final cutover boundary.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack
from datetime import datetime, timezone
import gzip
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time


HOST_TABLES = (
    "chat_messages", "chat_sessions", "memory_summaries", "memory_semantic_summaries",
    "persona_cards", "persona_events", "persona_session_states", "vision_observations",
)
MEMCORE_TABLES = (
    "messages", "summaries", "semantic_summaries", "turns", "prompt_projections",
    "projection_audits", "conversation_states", "turn_projection_settlement",
    "settled_prompt_projection", "working_compaction_segments", "semantic_history_repairs",
)
DATABASES = {"akane_memory_v01.db": HOST_TABLES, "memcore_v01.db": MEMCORE_TABLES}
REQUIRED = {"akane_memory_v01.db": HOST_TABLES[:4], "memcore_v01.db": MEMCORE_TABLES[:3]}


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def row_bytes(row):
    values = [{"base64": base64.b64encode(value).decode("ascii")} if isinstance(value, bytes)
              else value for value in row]
    return json.dumps(values, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def export_snapshot(source_root, expected_instance, sink, *, max_seconds=900,
                    max_wal_growth=256 * 1024 * 1024, min_free=512 * 1024 * 1024):
    root = Path(source_root).resolve(strict=True)
    binding = json.loads((root / "instance-binding.json").read_text(encoding="utf-8"))
    if binding.get("instance_id") != expected_instance:
        raise ValueError("source_instance_mismatch")
    started = time.monotonic()
    engine = root / "users_data" / "akane_memory_v01"
    paths = {name: engine / name for name in DATABASES}
    for path in paths.values():
        if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
            raise ValueError("source_database_missing_or_linked")
        path.resolve(strict=True).relative_to(root)
    initial_wal = {name: Path(str(path) + "-wal").stat().st_size
                   if Path(str(path) + "-wal").exists() else 0 for name, path in paths.items()}
    last_guard = [0.0]

    def guard():
        now = time.monotonic()
        if now - started > max_seconds:
            raise TimeoutError("snapshot_deadline_exceeded")
        if now - last_guard[0] < 1:
            return 0
        last_guard[0] = now
        if shutil.disk_usage(root).free < min_free:
            raise RuntimeError("source_disk_headroom_low")
        growth = sum(max(0, Path(str(path) + "-wal").stat().st_size - initial_wal[name])
                     for name, path in paths.items() if Path(str(path) + "-wal").exists())
        if growth > max_wal_growth:
            raise RuntimeError("snapshot_wal_growth_limit")
        return 0

    with ExitStack() as stack:
        writers, readers = [], {}
        # Briefly block writers on BOTH databases, then pin BOTH WAL read views.
        # Release the write barriers before streaming; live writes may continue.
        try:
            for path in paths.values():
                connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.05)
                stack.callback(connection.close)
                writers.append(connection)
                if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    raise ValueError("source_requires_wal_for_online_snapshot")
            # Never hold the first database's writer barrier while waiting
            # seconds for a busy second writer (the application may need both).
            lock_deadline = time.monotonic() + 30
            while True:
                try:
                    for connection in writers:
                        connection.execute("BEGIN IMMEDIATE")
                    break
                except sqlite3.OperationalError as error:
                    for connection in writers:
                        connection.rollback()
                    if (getattr(error, "sqlite_errorcode", 0) & 255) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        raise
                    if time.monotonic() >= lock_deadline:
                        raise RuntimeError("source_write_barrier_busy") from error
                    time.sleep(0.1)
            captured = datetime.now(timezone.utc).isoformat()
            for name, path in paths.items():
                connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
                stack.callback(connection.close)
                connection.execute("PRAGMA query_only=ON")
                connection.execute("PRAGMA cache_size=-2048")
                connection.set_progress_handler(guard, 10000)
                connection.execute("BEGIN")
                connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
                readers[name] = connection
        finally:
            for connection in writers:
                connection.rollback()

        manifest = {"format": "akane-memory-stream-v1", "source_instance": expected_instance,
                    "snapshot_at_utc": captured, "databases": {}}
        for name, connection in readers.items():
            schema = {r[0]: r[1] for r in connection.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if not set(REQUIRED[name]).issubset(schema):
                raise ValueError("required_memory_tables_missing")
            if name == "memcore_v01.db" and set(schema) - set(MEMCORE_TABLES):
                raise ValueError("unknown_memcore_tables_require_review")
            tables = {}
            for table in DATABASES[name]:
                if table not in schema:
                    continue
                if "CREATE VIRTUAL TABLE" in schema[table].upper() or "WITHOUT ROWID" in schema[table].upper():
                    raise ValueError("unsupported_memory_table_layout")
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?", (table,)).fetchone():
                    raise ValueError("memory_table_trigger_requires_review")
                columns = [r[1] for r in connection.execute("PRAGMA table_info(" + quoted(table) + ")")]
                indexes = [r[0] for r in connection.execute(
                    "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL ORDER BY name", (table,))]
                tables[table] = {"schema": schema[table], "columns": columns, "indexes": indexes,
                                 "count": connection.execute("SELECT count(*) FROM " + quoted(table)).fetchone()[0]}
            manifest["databases"][name] = {
                "user_version": connection.execute("PRAGMA user_version").fetchone()[0],
                "source_bytes": paths[name].stat().st_size, "tables": tables,
                "excluded_tables": sorted(set(schema) - set(tables)),
            }
        with gzip.GzipFile(fileobj=sink, mode="wb", compresslevel=6, mtime=0) as stream:
            def emit(value):
                guard()
                stream.write(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n")

            emit(["manifest", manifest])
            for name, connection in readers.items():
                for table, spec in manifest["databases"][name]["tables"].items():
                    digest, count = hashlib.sha256(), 0
                    for row in connection.execute("SELECT rowid,* FROM " + quoted(table) + " ORDER BY rowid"):
                        payload = row_bytes(row)
                        digest.update(payload + b"\n")
                        guard()
                        stream.write(b'["row",' + json.dumps(name).encode() + b',' + json.dumps(table).encode()
                                     + b',' + payload + b']\n')
                        count += 1
                    if count != spec["count"]:
                        raise RuntimeError("snapshot_row_count_changed")
                    emit(["table_end", name, table, count, digest.hexdigest()])
            emit(["complete"])


def import_snapshot(archive, output_dir):
    """Rebuild and verify a NEW staging directory; never touch a live instance."""
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=False)
    marker = output / "migration-incomplete.json"
    marker.write_text('{"status":"importing"}\n', encoding="utf-8")
    report = {}
    with ExitStack() as stack, gzip.open(archive, "rb") as stream:
        first = json.loads(next(stream))
        if first[0] != "manifest" or first[1].get("format") != "akane-memory-stream-v1":
            raise ValueError("invalid_snapshot_manifest")
        manifest = first[1]
        if set(manifest["databases"]) != set(DATABASES):
            raise ValueError("invalid_snapshot_databases")
        connections, digests, counts, ended = {}, {}, {}, set()
        for name, spec in manifest["databases"].items():
            if not set(REQUIRED[name]).issubset(spec["tables"]) or set(spec["tables"]) - set(DATABASES[name]):
                raise ValueError("invalid_snapshot_tables")
            connection = sqlite3.connect(output / name)
            stack.callback(connection.close)
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN")
            connections[name] = connection
            for table, table_spec in spec["tables"].items():
                connection.execute(table_spec["schema"])
                digests[name, table] = hashlib.sha256()
                counts[name, table] = 0
        complete = False
        for raw in stream:
            item = json.loads(raw)
            if item[0] == "row":
                _, name, table, row = item
                key = (name, table)
                if complete or key in ended or key not in counts:
                    raise ValueError("unexpected_snapshot_row")
                digests[key].update(json.dumps(row, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n")
                values = [base64.b64decode(v["base64"], validate=True) if isinstance(v, dict) else v for v in row]
                columns = ["rowid", *manifest["databases"][name]["tables"][table]["columns"]]
                connections[name].execute("INSERT INTO " + quoted(table) + "(" + ",".join(map(quoted, columns))
                                          + ") VALUES (" + ",".join("?" for _ in values) + ")", values)
                counts[key] += 1
            elif item[0] == "table_end":
                _, name, table, count, digest = item
                key = (name, table)
                if complete or key in ended or key not in counts or count != counts[key] or digest != digests[key].hexdigest():
                    raise ValueError("snapshot_table_checksum_mismatch")
                if count != manifest["databases"][name]["tables"][table]["count"]:
                    raise ValueError("snapshot_manifest_count_mismatch")
                ended.add(key)
                report.setdefault(name, {})[table] = {"count": count, "sha256": digest}
            elif item == ["complete"] and not complete and ended == set(counts):
                complete = True
            else:
                raise ValueError("unexpected_snapshot_record")
        if not complete:
            raise ValueError("snapshot_incomplete")
        for name, connection in connections.items():
            for spec in manifest["databases"][name]["tables"].values():
                for index in spec["indexes"]:
                    connection.execute(index)
            connection.execute("PRAGMA user_version=" + str(int(manifest["databases"][name]["user_version"])))
            connection.commit()
            if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("destination_integrity_check_failed")
            if connection.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("destination_foreign_key_check_failed")
            # Re-read SQLite values, not just transported bytes, to prove fidelity.
            for table in manifest["databases"][name]["tables"]:
                digest = hashlib.sha256()
                for row in connection.execute("SELECT rowid,* FROM " + quoted(table) + " ORDER BY rowid"):
                    digest.update(row_bytes(row) + b"\n")
                if digest.hexdigest() != report[name][table]["sha256"]:
                    raise ValueError("destination_row_checksum_mismatch")
    result = {"status": "verified", "snapshot": manifest, "row_checksums": report}
    temporary = output / "verification.json.tmp"
    temporary.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, output / "verification.json")
    marker.unlink()
    return result


def remote_program(root, instance, max_seconds=900):
    definitions = "\n\n".join(inspect.getsource(fn) for fn in (quoted, row_bytes, export_snapshot))
    return ("import base64,gzip,hashlib,json,os,shutil,signal,sqlite3,sys,time\n"
            "from pathlib import Path\nfrom datetime import datetime,timezone\nfrom contextlib import ExitStack\n"
            + "HOST_TABLES=" + repr(HOST_TABLES) + "\nMEMCORE_TABLES=" + repr(MEMCORE_TABLES)
            + "\nDATABASES=" + repr(DATABASES) + "\nREQUIRED=" + repr(REQUIRED) + "\n" + definitions
            + "\nsignal.alarm(" + repr(max_seconds + 30) + ")\nexport_snapshot(" + repr(root) + "," + repr(instance) + ",sys.stdout.buffer,max_seconds="
            + repr(max_seconds) + ")\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-host", required=True)
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--expected-instance", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--max-snapshot-seconds", type=int, default=900)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@:-]*", args.ssh_host):
        parser.error("invalid SSH host")
    if not 1 <= args.max_snapshot_seconds <= 3600:
        parser.error("max snapshot seconds must be between 1 and 3600")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    partial = args.output_dir / "snapshot.jsonl.gz.part"
    errors = args.output_dir / "transport.stderr.log"
    with partial.open("xb") as out, errors.open("xb") as err:
        process = subprocess.Popen(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                                    "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                                    args.ssh_host, "sudo -n python3.11 -"], stdin=subprocess.PIPE, stdout=out, stderr=err)
        try:
            process.stdin.write(remote_program(args.source_root, args.expected_instance,
                                               args.max_snapshot_seconds).encode("utf-8"))
            process.stdin.close()
            while process.poll() is None:
                print(json.dumps({"stage": "transfer", "received_bytes": partial.stat().st_size}), flush=True)
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    pass
            if process.returncode:
                raise RuntimeError("remote_snapshot_failed; inspect transport.stderr.log")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    archive = args.output_dir / "snapshot.jsonl.gz"
    os.replace(partial, archive)
    print(json.dumps({"stage": "import_and_verify", "received_bytes": archive.stat().st_size}), flush=True)
    result = import_snapshot(archive, args.output_dir / "memory")
    print(json.dumps({"stage": "complete", "status": result["status"],
                      "snapshot_at_utc": result["snapshot"]["snapshot_at_utc"],
                      "counts": {db: {table: value["count"] for table, value in tables.items()}
                                 for db, tables in result["row_checksums"].items()}}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
