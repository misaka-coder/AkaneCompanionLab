"""Durable note outbox; MemCore owns the published memory and its body."""

from __future__ import annotations

import hashlib
import json


class MemoryNoteStoreMixin:
    def accept_memory_note(self, *, profile_user_id, session_id, character_pack_id, turn_id,
                           invocation_id, content, sources, author, timestamp):
        coordinates = [profile_user_id, session_id, character_pack_id]
        identity = json.dumps([*coordinates, turn_id, invocation_id], ensure_ascii=False)
        source_id = "experience:" + hashlib.sha256(identity.encode()).hexdigest()
        note = {"content": content, "sources": sources, "author": author}
        payload = json.dumps(note,
                             ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self._connect() as db:
            db.execute("INSERT INTO memory_note_outbox "
                       "(source_id,profile_user_id,session_id,character_pack_id,turn_id,payload,payload_hash,created_at) "
                       "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source_id) DO NOTHING",
                       (source_id, *coordinates, turn_id, payload, digest, timestamp))
            row = db.execute("SELECT state,payload_hash FROM memory_note_outbox WHERE source_id=?", (source_id,)).fetchone()
            if row["payload_hash"] != digest:
                raise ValueError("memory_note_source_conflict")
        return {"status": "saved" if row["state"] == "published" else "accepted"}

    def pending_memory_notes(self, *, profile_user_id, session_id, character_pack_id, turn_id=""):
        with self._connect() as db:
            rows = db.execute("SELECT * FROM memory_note_outbox WHERE profile_user_id=? AND session_id=? "
                              "AND character_pack_id=? AND state='pending' "
                              + ("AND turn_id=? " if turn_id else "") + "ORDER BY created_at,source_id",
                              (profile_user_id, session_id, character_pack_id, *([turn_id] if turn_id else []))).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def pending_memory_note_scopes(self):
        with self._connect() as db:
            return [dict(row) for row in db.execute("SELECT DISTINCT profile_user_id,session_id,character_pack_id "
                                                  "FROM memory_note_outbox WHERE state='pending'")]

    def settle_memory_note(self, source_id, *, error="", published_at=0):
        with self._connect() as db:
            if error:
                db.execute("UPDATE memory_note_outbox SET last_error=? WHERE source_id=? AND state='pending'",
                           (error, source_id))
            else:
                # Retain the idempotency receipt, not a second long-term memory body.
                db.execute("UPDATE memory_note_outbox SET state='published',payload='',last_error='',published_at=? "
                           "WHERE source_id=? AND state='pending'", (published_at, source_id))

    def delete_memory_note_outbox(self, *, profile_user_id, session_id, character_pack_id):
        with self._connect() as db:
            db.execute("DELETE FROM memory_note_outbox WHERE profile_user_id=? AND session_id=? AND character_pack_id=?",
                       (profile_user_id, session_id, character_pack_id))
