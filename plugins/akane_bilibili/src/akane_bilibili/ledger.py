"""Private account records and exact read snapshots in the plugin data directory."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .client import BilibiliError


class BilibiliStore:
    def __init__(self, directory: Path):
        self.path = directory / "bilibili.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    scope TEXT PRIMARY KEY, uid TEXT NOT NULL, name TEXT NOT NULL,
                    credential TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sequences (
                    kind TEXT PRIMARY KEY, number INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS read_snapshots (
                    ref TEXT PRIMARY KEY, scope TEXT NOT NULL, uid TEXT NOT NULL,
                    target TEXT NOT NULL, body TEXT NOT NULL, metadata TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS notifications (
                    scope TEXT NOT NULL, uid TEXT NOT NULL, kind TEXT NOT NULL,
                    source_id TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'unread',
                    PRIMARY KEY(scope, uid, kind, source_id));
                CREATE TABLE IF NOT EXISTS comment_sources (
                    ref TEXT PRIMARY KEY, scope TEXT NOT NULL, uid TEXT NOT NULL,
                    aid INTEGER NOT NULL, rpid TEXT NOT NULL, payload TEXT NOT NULL,
                    UNIQUE(scope,uid,aid,rpid));
                CREATE TABLE IF NOT EXISTS content_sources (
                    ref TEXT PRIMARY KEY, scope TEXT NOT NULL, uid TEXT NOT NULL,
                    kind TEXT NOT NULL, target TEXT NOT NULL, payload TEXT NOT NULL,
                    UNIQUE(scope,uid,kind,target));
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def reference(self, kind: str) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO sequences(kind,number) VALUES (?,1) "
                       "ON CONFLICT(kind) DO UPDATE SET number=number+1", (kind,))
            number = db.execute("SELECT number FROM sequences WHERE kind=?", (kind,)).fetchone()[0]
        return f"{kind}{number}"

    def account(self, scope: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM accounts WHERE scope=?", (scope,)).fetchone()
        if row is None:
            return None
        return {"uid": row["uid"], "name": row["name"], "credentials": json.loads(row["credential"])}

    def save_account(self, scope: str, uid: str, name: str, credentials: dict):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT uid FROM accounts WHERE scope=?", (scope,)).fetchone()
            if previous is not None and previous["uid"] != uid:
                raise BilibiliError("account_binding_conflict")
            db.execute("INSERT INTO accounts VALUES (?,?,?,?) ON CONFLICT(scope) DO UPDATE "
                       "SET name=excluded.name,credential=excluded.credential",
                       (scope, uid, name, json.dumps(credentials)))

    def save_text(self, scope: str, uid: str, target: str, text: str, *, metadata: dict | None = None) -> str:
        ref = self.reference("bpage")
        with self.connect() as db:
            db.execute("INSERT INTO read_snapshots VALUES (?,?,?,?,?,?)",
                       (ref, scope, uid, target, text, json.dumps(metadata or {})))
        return ref + ":1:0"

    def text_page(self, scope: str, uid: str, target: str, cursor: str, *, max_chars: int = 5500) -> dict:
        match = re.fullmatch(r"(bpage[1-9][0-9]{0,17}):([1-9][0-9]{0,17}):([0-9]{1,18})", cursor)
        if not match:
            raise BilibiliError("read_cursor_invalid")
        with self.connect() as db:
            row = db.execute("SELECT body,metadata FROM read_snapshots WHERE ref=? AND scope=? AND uid=? AND target=?",
                             (match[1], scope, uid, target)).fetchone()
        if row is None:
            raise BilibiliError("read_cursor_unknown")
        lines = row["body"].splitlines()
        start = int(match[2]) - 1
        offset = int(match[3])
        if start >= len(lines) or offset > len(lines[start]):
            raise BilibiliError("read_cursor_out_of_range")
        selected, size = [], 0
        end, partial = start, False
        for line in lines[start:]:
            line = line[offset:] if end == start else line
            if selected and size + len(line) + 1 > max_chars:
                break
            if not selected and len(line) > max_chars:
                selected.append(line[:max_chars])
                offset += max_chars
                partial = True
                break
            selected.append(line)
            size += len(line) + 1
            end += 1
        next_cursor = (f"{match[1]}:{start + 1}:{offset}" if partial else
                       f"{match[1]}:{end + 1}:0" if end < len(lines) else "")
        return {"text": "\n".join(f"{i + 1}: {line}" for i, line in enumerate(selected, start)),
                "start_line": start + 1, "end_line": end + int(partial), "total_lines": len(lines),
                "partial_line": partial or int(match[3]) > 0, "start_column": int(match[3]) + 1,
                "complete": not next_cursor, "cursor": next_cursor, "source_metadata": json.loads(row["metadata"])}

    def save_notifications(self, scope: str, uid: str, kind: str, items: list[dict]):
        with self.connect() as db:
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("id"), (str, int)):
                    raise BilibiliError("notification_response_invalid")
                db.execute("INSERT INTO notifications(scope,uid,kind,source_id,payload) VALUES (?,?,?,?,?) "
                           "ON CONFLICT DO NOTHING", (scope, uid, kind, str(item["id"]), json.dumps(item)))

    def notification(self, scope: str, uid: str, kind: str, source_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT payload,state FROM notifications WHERE scope=? AND uid=? AND kind=? AND source_id=?",
                             (scope, uid, kind, source_id)).fetchone()
        return {"payload": json.loads(row["payload"]), "state": row["state"]} if row else None

    def notification_state(self, scope: str, uid: str, kind: str, source_id: str, state: str):
        with self.connect() as db:
            result = db.execute("UPDATE notifications SET state=? WHERE scope=? AND uid=? AND kind=? AND source_id=?",
                                (state, scope, uid, kind, source_id))
            if result.rowcount != 1:
                raise BilibiliError("notification_unknown")

    def save_comment(self, scope: str, uid: str, aid: int, payload: dict) -> str:
        ref = self.reference("bcomment")
        rpid = str(payload["rpid"])
        with self.connect() as db:
            db.execute("INSERT INTO comment_sources VALUES (?,?,?,?,?,?) ON CONFLICT(scope,uid,aid,rpid) "
                       "DO UPDATE SET payload=excluded.payload", (ref, scope, uid, aid, rpid, json.dumps(payload)))
            return db.execute("SELECT ref FROM comment_sources WHERE scope=? AND uid=? AND aid=? AND rpid=?",
                              (scope, uid, aid, rpid)).fetchone()[0]

    def comment_source(self, scope: str, uid: str, ref: str, aid: int) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM comment_sources WHERE ref=? AND scope=? AND uid=? AND aid=?",
                             (ref, scope, uid, aid)).fetchone()
        if row is None:
            raise BilibiliError("reply_source_unknown")
        payload = json.loads(row["payload"])
        # Keep the legacy raw-source accessor stable; typed routing metadata is
        # returned by comment_by_ref for new reply and image operations.
        for key in ("resource_type", "resource_kind", "resource_id", "resource_oid"):
            payload.pop(key, None)
        return payload

    def comment_by_ref(self, scope: str, uid: str, ref: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT aid,payload FROM comment_sources WHERE ref=? AND scope=? AND uid=?",
                             (ref, scope, uid)).fetchone()
        if row is None:
            raise BilibiliError("reply_source_unknown")
        payload = json.loads(row["payload"])
        # Rows written before typed comments used the aid column for video AID.
        payload.setdefault("resource_type", 1)
        payload.setdefault("resource_kind", "video")
        payload.setdefault("resource_id", "")
        payload.setdefault("resource_oid", str(row["aid"]))
        return payload

    def save_content(self, scope: str, uid: str, kind: str, target: str, payload: dict) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO sequences(kind,number) VALUES ('bcontent',1) "
                       "ON CONFLICT(kind) DO UPDATE SET number=number+1")
            ref = "bcontent" + str(db.execute("SELECT number FROM sequences WHERE kind='bcontent'").fetchone()[0])
            db.execute("INSERT INTO content_sources VALUES (?,?,?,?,?,?) ON CONFLICT(scope,uid,kind,target) "
                       "DO UPDATE SET payload=excluded.payload", (ref, scope, uid, kind, target,
                        json.dumps(payload, ensure_ascii=False)))
            return db.execute("SELECT ref FROM content_sources WHERE scope=? AND uid=? AND kind=? AND target=?",
                              (scope, uid, kind, target)).fetchone()[0]

    def content_by_ref(self, scope: str, uid: str, ref: str, kind: str = "") -> dict:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM content_sources WHERE ref=? AND scope=? AND uid=? "
                             "AND (?='' OR kind=?)", (ref, scope, uid, kind, kind)).fetchone()
        if row is None:
            raise BilibiliError("content_source_unknown")
        return json.loads(row["payload"])
