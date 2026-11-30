"""Scoped questions, immutable revisions and transactional answer idempotency."""
from __future__ import annotations

import json
import uuid

_SCOPE = "profile_user_id = ? AND session_id = ? AND character_pack_id = ?"


def initialize_question_schema(conn) -> None:
    """Called by the shared Store schema initializer; never opens another DB."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS questions (
            question_id TEXT PRIMARY KEY,
            profile_user_id TEXT NOT NULL, session_id TEXT NOT NULL,
            character_pack_id TEXT NOT NULL DEFAULT '',
            revision INTEGER NOT NULL CHECK (revision > 0),
            status TEXT NOT NULL CHECK (status IN ('pending','answered','withdrawn','closed')),
            snapshot_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS questions_scope ON questions
            (profile_user_id,session_id,character_pack_id);
        CREATE TABLE IF NOT EXISTS question_revisions (
            question_id TEXT NOT NULL, revision INTEGER NOT NULL,
            snapshot_json TEXT NOT NULL, PRIMARY KEY(question_id,revision)
        );
        CREATE TABLE IF NOT EXISTS question_answers (
            answer_id TEXT PRIMARY KEY, question_id TEXT NOT NULL,
            fingerprint_json TEXT NOT NULL, receipt_json TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS question_answers_question ON question_answers (question_id);
    """)


def _decode(row):
    if row is None:
        return None
    question = json.loads(row["snapshot_json"])
    if "receipt_json" in row.keys() and row["receipt_json"]:
        # Transport delivery is separate from immutable question revisions.
        question["answer"] = json.loads(row["receipt_json"])["answer"]
    return question


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _save(conn, question, *, create=False):
    values = (question["revision"], question["status"], _encoded(question), question["question_id"])
    if create:
        conn.execute("INSERT INTO questions (revision,status,snapshot_json,question_id,"
                     "profile_user_id,session_id,character_pack_id) VALUES (?,?,?,?,?,?,?)",
                     (*values, question["profile_user_id"], question["session_id"], question["character_pack_id"]))
    else:
        conn.execute("UPDATE questions SET revision=?,status=?,snapshot_json=? WHERE question_id=?", values)
    conn.execute("INSERT INTO question_revisions (question_id,revision,snapshot_json) VALUES (?,?,?)",
                 (question["question_id"], question["revision"], _encoded(question)))


class QuestionStoreMixin:
    def get_question(self, question_id, *, profile_user_id, session_id, character_pack_id=""):
        with self._connect() as conn:
            return _decode(conn.execute(f"SELECT snapshot_json, (SELECT receipt_json FROM question_answers a "
                f"WHERE a.question_id=questions.question_id) AS receipt_json FROM questions WHERE question_id=? AND {_SCOPE}",
                (question_id, profile_user_id, session_id, character_pack_id)).fetchone())

    def list_questions(self, *, limit=20, offset=0, include_terminal=True, attention_only=False,
                       profile_user_id, session_id, character_pack_id=""):
        with self._connect() as conn:
            pending = "" if include_terminal else " AND status='pending'"
            if attention_only:
                pending = (" AND (status='pending' OR (status='answered' AND EXISTS ("
                    "SELECT 1 FROM question_answers a WHERE a.question_id=questions.question_id "
                    "AND COALESCE(json_extract(a.receipt_json, '$.answer.delivery_status'), 'pending') != 'accepted')))")
            return [_decode(row) for row in conn.execute(
                f"SELECT snapshot_json, (SELECT receipt_json FROM question_answers a WHERE a.question_id=questions.question_id) "
                f"AS receipt_json FROM questions WHERE {_SCOPE}{pending} ORDER BY rowid DESC LIMIT ? OFFSET ?",
                (profile_user_id, session_id, character_pack_id, limit, offset))]

    def get_question_revision(self, question_id, revision, *, profile_user_id, session_id, character_pack_id=""):
        with self._connect() as conn:
            return _decode(conn.execute("SELECT r.snapshot_json FROM question_revisions r JOIN questions q "
                "ON q.question_id=r.question_id WHERE q.question_id=? AND r.revision=? AND "
                "q.profile_user_id=? AND q.session_id=? AND q.character_pack_id=?",
                (question_id, revision, profile_user_id, session_id, character_pack_id)).fetchone())

    def create_question(self, *, fields, timestamp, profile_user_id, session_id, character_pack_id=""):
        question = dict(question_id=f"question_{uuid.uuid4().hex}", profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id, revision=1, status="pending",
            created_at=timestamp, updated_at=timestamp, answer=None, **fields)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _save(conn, question, create=True)
        return {"ok": True, "status": "pending", "question": question}

    def change_question(self, question_id, *, expected_revision, changes, timestamp,
                        profile_user_id, session_id, character_pack_id=""):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _decode(conn.execute(f"SELECT snapshot_json FROM questions WHERE question_id=? AND {_SCOPE}",
                (question_id, profile_user_id, session_id, character_pack_id)).fetchone())
            failure = self._question_write_failure(current, expected_revision)
            if failure:
                return failure
            question = {**current, **changes, "revision": expected_revision + 1, "updated_at": timestamp}
            _save(conn, question)
        return {"ok": True, "status": question["status"], "question": question}

    @staticmethod
    def _question_write_failure(current, expected_revision):
        if current is None:
            return {"ok": False, "status": "not_found", "reason": "question_not_found"}
        if current["revision"] != expected_revision:
            return {"ok": False, "status": "revision_conflict", "reason": "question_revision_conflict", "question": current}
        if current["status"] != "pending":
            return {"ok": False, "status": "terminal", "reason": "question_not_pending", "question": current}
        return None

    def accept_question_answer(self, question_id, *, expected_revision, selected, custom,
                               answer_id, actor_id, timestamp, validate_answer, make_event,
                               profile_user_id, session_id, character_pack_id=""):
        fingerprint = _encoded(dict(question_id=question_id, expected_revision=expected_revision,
            selected=selected, custom=custom, actor_id=actor_id, profile_user_id=profile_user_id,
            session_id=session_id, character_pack_id=character_pack_id))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _decode(conn.execute(f"SELECT snapshot_json FROM questions WHERE question_id=? AND {_SCOPE}",
                (question_id, profile_user_id, session_id, character_pack_id)).fetchone())
            if current is None:
                return {"ok": False, "status": "not_found", "reason": "question_not_found"}
            previous = conn.execute("SELECT fingerprint_json,receipt_json FROM question_answers WHERE answer_id=?",
                                    (answer_id,)).fetchone()
            if previous:
                if previous["fingerprint_json"] != fingerprint:
                    return {"ok": False, "status": "conflict", "reason": "question_answer_id_conflict"}
                return {**json.loads(previous["receipt_json"]), "duplicate": True}
            failure = self._question_write_failure(current, expected_revision)
            if failure:
                return failure
            validate_answer(current, selected, custom)
            answer = dict(answer_id=answer_id, question_id=question_id, question_revision=expected_revision,
                          selected=selected, custom=custom, actor_id=actor_id, accepted_at=timestamp,
                          status="accepted", delivery_status="pending")
            question = {**current, "status": "answered", "revision": expected_revision + 1,
                        "updated_at": timestamp, "answer": answer}
            receipt = {"ok": True, "status": "accepted", "question": question, "answer": answer,
                       "event_text": make_event(current, answer), "source_id": f"question_answer:{answer_id}",
                       "duplicate": False}
            _save(conn, question)
            conn.execute("INSERT INTO question_answers (answer_id,question_id,fingerprint_json,receipt_json) VALUES (?,?,?,?)",
                         (answer_id, question_id, fingerprint, _encoded(receipt)))
        return receipt

    def mark_question_answer_delivery(self, question_id, answer_id, *, receipt, timestamp,
                                      profile_user_id, session_id, character_pack_id=""):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _decode(conn.execute(f"SELECT snapshot_json FROM questions WHERE question_id=? AND {_SCOPE}",
                (question_id, profile_user_id, session_id, character_pack_id)).fetchone())
            if current is None:
                return {"ok": False, "status": "not_found", "reason": "question_not_found"}
            row = conn.execute("SELECT receipt_json FROM question_answers WHERE question_id=? AND answer_id=?",
                               (question_id, answer_id)).fetchone()
            if row is None:
                return {"ok": False, "status": "not_found", "reason": "question_answer_not_found"}
            original = json.loads(row["receipt_json"])
            answer = original["answer"]
            # An older failure may finish after a successful idempotent retry.
            # Accepted means input submission, not model consumption.
            if answer["delivery_status"] == "accepted" or answer.get("delivery_receipt") == receipt:
                return {**original, "duplicate": True}
            answer = {**answer, "delivery_status": receipt["status"], "delivery_receipt": receipt,
                      "delivery_updated_at": timestamp}
            question = {**current, "answer": answer}
            result = {**original, "question": question, "answer": answer, "duplicate": False}
            conn.execute("UPDATE question_answers SET receipt_json=? WHERE answer_id=?", (_encoded(result), answer_id))
            return result
