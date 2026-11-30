"""Read-only Workbench projection of explicit Agent-to-Agent messages.

Jobs and MemCore still own admission and delivery. A signed *physical* desktop
binding is required to insert anything; the reader must supply a trusted space.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from companion_v01.conversation.agent_messages import AgentMessageRequest


# Schema is installed by the host MemoryStore. In particular, building or
# reopening an index does not touch the Jobs ledger or start a backfill.
P2P_DDL = """
CREATE TABLE IF NOT EXISTS agent_message_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    space_key TEXT NOT NULL,
    message_ref TEXT NOT NULL,
    message_id TEXT NOT NULL,
    thread_ref TEXT NOT NULL,
    lo_party TEXT NOT NULL,
    hi_party TEXT NOT NULL,
    sender_key TEXT NOT NULL,
    recipient_key TEXT NOT NULL,
    sender_label_at_send TEXT NOT NULL,
    recipient_label_at_send TEXT NOT NULL,
    disposition TEXT NOT NULL CHECK(disposition IN ('dialogue', 'memory_only')),
    reply_to TEXT,
    accepted_at INTEGER,
    state TEXT NOT NULL,
    state_revision INTEGER NOT NULL DEFAULT 1,
    snippet TEXT NOT NULL,
    body TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_job_id TEXT,
    queue_status_at_admission TEXT,
    UNIQUE(space_key, message_id),
    UNIQUE(space_key, message_ref)
);
CREATE INDEX IF NOT EXISTS idx_agent_message_space_recent
    ON agent_message_index(space_key, id DESC);
CREATE INDEX IF NOT EXISTS idx_agent_message_thread_recent
    ON agent_message_index(space_key, thread_ref, id DESC);

CREATE TABLE IF NOT EXISTS agent_message_threads (
    space_key TEXT NOT NULL,
    lo_party TEXT NOT NULL,
    hi_party TEXT NOT NULL,
    thread_ref TEXT NOT NULL,
    last_id INTEGER NOT NULL,
    message_count INTEGER NOT NULL,
    PRIMARY KEY(space_key, lo_party, hi_party)
);
CREATE INDEX IF NOT EXISTS idx_agent_message_threads_recent
    ON agent_message_threads(space_key, last_id DESC);

CREATE TABLE IF NOT EXISTS agent_message_backfill_state (
    bot_id TEXT PRIMARY KEY,
    generation INTEGER NOT NULL,
    upper_sequence INTEGER NOT NULL,
    last_sequence INTEGER NOT NULL DEFAULT 0,
    scanned_jobs INTEGER NOT NULL DEFAULT 0,
    coverage_gaps INTEGER NOT NULL DEFAULT 0
);
"""

_MAX_PAGE_SIZE = 100
_MAX_SQLITE_ID = (1 << 63) - 1
_BACKFILL_WRITE_SIZE = 64
_SUBAGENT_ID = re.compile(r"subagent_[0-9a-f]{32}")
_JOB_ID = re.compile(r"job_[0-9a-f]{32}")
_THREAD_REF = re.compile(r"p2pt_[0-9a-f]{64}")
_MESSAGE_REF = re.compile(r"p2pm_[0-9a-f]{64}")
_CURSOR = re.compile(r"p2pc_([0-9a-f]{64})\.([1-9][0-9]{0,18})")
_AGENT_KINDS = ("parent_model", "subagent")
ReferenceResolver = Callable[[str], Mapping[str, Any] | None]

_THREAD_SQL = """
    SELECT t.thread_ref,t.lo_party,t.hi_party,t.last_id,t.message_count,i.snippet
    FROM agent_message_threads AS t
    JOIN agent_message_index AS i ON i.id=t.last_id AND i.space_key=t.space_key
    WHERE t.space_key=?
"""
_DETAIL_SQL = "SELECT * FROM agent_message_index WHERE space_key=? AND message_ref=?"
# Start from a bounded, *unfiltered* range of INTEGER PRIMARY KEY entries. A
# LIMIT on sparse candidates could walk the whole host table to find one match.
_BACKFILL_SQL = """
    SELECT sequence,job_id,capability_source,capability_id,channel
    FROM host_jobs WHERE sequence>? AND sequence<=? ORDER BY sequence LIMIT ?
"""
_SOURCE_JOB_SQL = """
    SELECT job_id,profile_user_id,session_id,character_pack_id,channel,delivery_target,
           idempotency_key,payload_json,checkpoint_json,status,created_at
    FROM host_jobs WHERE job_id=? AND capability_source='subagent' AND capability_id='spawn_subagent'
    AND subagent_deleted_at=0 AND subagent_deleting=0 AND scope_revoked_reason=''
"""
_INSERT_MESSAGE_SQL = """
    INSERT INTO agent_message_index (
        space_key,message_ref,message_id,thread_ref,lo_party,hi_party,sender_key,recipient_key,
        sender_label_at_send,recipient_label_at_send,disposition,reply_to,accepted_at,state,
        snippet,body,source_kind,source_job_id,queue_status_at_admission
    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    ON CONFLICT(space_key,message_id) DO NOTHING
"""
_UPSERT_THREAD_SQL = """
    INSERT INTO agent_message_threads (space_key,lo_party,hi_party,thread_ref,last_id,message_count)
    VALUES (?,?,?,?,?,1)
    ON CONFLICT(space_key,lo_party,hi_party) DO UPDATE SET
        last_id=excluded.last_id,message_count=agent_message_threads.message_count+1
"""


def _safe_text(value: object, limit: int) -> bool:
    if not isinstance(value, str) or not 0 < len(value) <= limit or "\0" in value or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _mapping(value: object) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _items(value: object) -> list:
    return value if isinstance(value, list) else []


def _party(kind: str, party_id: str, character: str) -> str | None:
    if kind == "subagent" and isinstance(party_id, str) and _SUBAGENT_ID.fullmatch(party_id):
        return party_id
    if kind == "parent_model" and party_id in ("parent_model", character):
        return "parent_model"
    return None


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _message_ref(thread_ref: str, message_id: str) -> str:
    return "p2pm_" + _digest(thread_ref, message_id)


def _coordinates(row: sqlite3.Row) -> tuple[str, str, str]:
    return row["profile_user_id"], row["session_id"], row["character_pack_id"]


def _conflicting_execution_context(value: object, character: str) -> bool:
    context = _mapping(value)
    return (context.get("client_mode") not in (None, "", "desktop_pet")
            or context.get("character_pack_id") not in (None, "", character))


def _limit(limit: int) -> int:
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
        raise ValueError("p2p_limit_invalid")
    return limit


def _bounded_id(value: int, *, minimum: int) -> bool:
    return type(value) is int and minimum <= value <= _MAX_SQLITE_ID


@dataclass(frozen=True, slots=True)
class _Message:
    message_id: str
    sender: str
    recipient: str
    sender_label: str
    recipient_label: str
    body: str
    reply_to: str

    @classmethod
    def from_fields(cls, fields: Mapping, character: str) -> _Message | None:
        sender = _party(fields.get("agent_sender"), fields.get("agent_sender_id"), character)
        recipient = _party(fields.get("agent_recipient"), fields.get("agent_recipient_id"), character)
        message_id, body, reply_to = (fields.get(key) for key in ("message_id", "body", "reply_to"))
        if (sender is None or recipient is None or not _safe_text(message_id, 200)
                or not _safe_text(body, 24000) or (reply_to != "" and not _safe_text(reply_to, 200))):
            return None
        sender_label = fields.get("agent_sender_name")
        recipient_label = fields.get("agent_recipient_name")
        return cls(message_id, sender, recipient,
                   sender_label if _safe_text(sender_label, 256) else sender,
                   recipient_label if _safe_text(recipient_label, 256) else recipient,
                   body, reply_to)

    def identity(self) -> tuple[str, ...]:
        return self.message_id, self.sender, self.recipient, self.body, self.reply_to


@dataclass(frozen=True, slots=True)
class _JobFact:
    message: _Message
    kind: str
    state: str
    accepted_at: int | None = None
    # Appended inputs have their own frozen destination. The run head's signed
    # binding alone is not evidence about a different input's destination.
    input_ref: str | None = None
    deferred_job_id: str = ""

    @property
    def indexed_state(self) -> str:
        # A moved mailbox entry is marked consumed on its former run even
        # before the successor records it. The snapshot cannot claim more.
        return "accepted" if self.deferred_job_id else self.state


def _child_message(metadata: Mapping, task: object, child: str, character: str) -> _Message | None:
    event = _mapping(_mapping(metadata.get("input_record")).get("_agent_event"))
    if (metadata.get("origin") != "dialogue" or event.get("source") != "host.agent_messages"
            or event.get("event_type") != "agent.message"):
        return None
    fields = _mapping(event.get("data"))
    if (fields.get("agent_recipient") != "subagent" or fields.get("agent_recipient_id") != child
            or any(fields.get(key) != metadata.get(outer) for key, outer in (
                ("message_id", "message_id"), ("agent_sender", "sender_kind"),
                ("agent_sender_id", "sender_id"), ("reply_to", "reply_to")))
            or fields.get("body") != task):
        return None
    return _Message.from_fields(fields, character)


def _possibly_agent_dialogue(metadata: Mapping) -> bool:
    # A malformed/unknown sender may be a coverage gap, never an admitted
    # Agent fact. Known human/host dialogue is outside the index by design.
    return metadata.get("origin") == "dialogue" and metadata.get("sender_kind") not in ("human", "host")


def _job_facts(row: sqlite3.Row) -> tuple[dict[tuple[str, str], _JobFact], int]:
    """Decode a *single* indexed Jobs row. Never use a scope-wide receipt lookup."""
    try:
        payload = _mapping(json.loads(row["payload_json"]))
        raw_checkpoint = json.loads(row["checkpoint_json"] or "null")
    except (ValueError, RecursionError):
        return {}, 1
    checkpoint = _mapping(raw_checkpoint)
    profile, session, character = _coordinates(row)
    child = payload.get("child_session_id")
    if (not isinstance(child, str) or not _SUBAGENT_ID.fullmatch(child)
            or (payload.get("parent_profile_user_id"), payload.get("parent_session_id")) != (profile, session)
            or _conflicting_execution_context(payload.get("execution_context"), character)
            or (raw_checkpoint is not None and not isinstance(raw_checkpoint, dict))):
        return {}, 1

    facts: dict[tuple[str, str], _JobFact] = {}
    gaps = 0
    if _possibly_agent_dialogue(payload):
        message = _child_message(payload, payload.get("task"), child, character)
        stable_key = "agent-message:" + message.message_id if message is not None else ""
        idempotency = row["idempotency_key"]
        original = bool(stable_key and idempotency == stable_key)
        deferred = bool(stable_key and isinstance(idempotency, str)
                        and re.fullmatch(r"deferred:job_[0-9a-f]{32}:" + re.escape(stable_key), idempotency))
        if message is not None and (original or deferred):
            state = "recorded" if checkpoint.get("initial_input_recorded") is True else "accepted"
            created = row["created_at"]
            accepted_at = int(created) if original and isinstance(created, (int, float)) and 0 <= created < _MAX_SQLITE_ID else None
            facts[("child", message.message_id)] = _JobFact(
                message, "child", state, accepted_at)
        else:
            gaps += 1

    for item in _items(checkpoint.get("inputs")):
        entry = _mapping(item)
        metadata = _mapping(entry.get("message"))
        if not _possibly_agent_dialogue(metadata):
            continue
        message = _child_message(metadata, entry.get("task"), child, character)
        if message is None or entry.get("source_id") != "agent-message:" + message.message_id:
            gaps += 1
            continue
        key = "child", message.message_id
        if key in facts:
            # A deferred run's copied mailbox receipt is already flagged
            # consumed; the initial_input_recorded bit on that run is decisive.
            continue
        next_run = _mapping(entry.get("next_run"))
        if _conflicting_execution_context(_mapping(next_run.get("payload")).get("execution_context"), character):
            gaps += 1
            continue
        destination = next_run.get("delivery_target")
        deferred_id = entry.get("deferred_job_id") or ""
        if not isinstance(deferred_id, str) or (deferred_id and not _JOB_ID.fullmatch(deferred_id)):
            gaps += 1
            continue
        facts[key] = _JobFact(message, "child", "recorded" if entry.get("consumed") is True else "accepted",
                              input_ref=destination if isinstance(destination, str) else "", deferred_job_id=deferred_id)

    for item in _items(checkpoint.get("agent_questions")):
        question = _mapping(item)
        fields = _mapping(question.get("request"))
        if fields.get("agent_sender") != "subagent" or fields.get("agent_recipient") != "parent_model":
            gaps += 1
            continue
        message = _Message.from_fields(fields, character)
        status = question.get("status")
        if (message is None or message.sender != child or fields.get("agent_recipient_id") != character
                or question.get("message_id") != message.message_id
                or status not in ("pending", "recorded", "rejected", "answered")):
            gaps += 1
            continue
        state = {"pending": "accepted", "recorded": "recorded", "rejected": "rejected", "answered": "accepted"}[status]
        facts[("parent", message.message_id)] = _JobFact(message, "parent", state)
    return facts, gaps


class P2PIndex:
    def __init__(self, db_path: Path, *, bot_id: str, reference_resolver: ReferenceResolver | None = None):
        if not _safe_text(bot_id, 256):
            raise ValueError("p2p_bot_id_invalid")
        self.db_path = Path(db_path)
        self.bot_id = bot_id
        self._db_uri = self.db_path.resolve().as_uri()
        self._reference_resolver = reference_resolver

    @contextmanager
    def _connect(self, *, write: bool = False, timeout: float = 1.0) -> Iterator[sqlite3.Connection]:
        mode = "rw" if write else "ro"
        connection = sqlite3.connect(f"{self._db_uri}?mode={mode}", uri=True, timeout=timeout)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _space(self, physical: tuple[str, str, str]) -> str:
        from .models import desktop_space_key

        return desktop_space_key(self.bot_id, *physical)

    def _is_desktop(self, physical: tuple[str, str, str], reference: str) -> bool:
        if (self._reference_resolver is None or not isinstance(reference, str) or not reference
                or not all(_safe_text(part, 256) for part in physical)):
            return False
        origin = self._reference_resolver(reference)
        return bool(origin and origin.get("channel") == "desktop_pet" and origin.get("kind") == "direct"
                    and (origin.get("profile"), origin.get("session"), origin.get("character")) == physical)

    @staticmethod
    def _source_job(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row | None:
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            return None
        return conn.execute(_SOURCE_JOB_SQL, (job_id,)).fetchone()

    def record_accepted(self, request: AgentMessageRequest, event: Mapping, result: Mapping, *,
                        conversation_ref: str = "", source_job_id: str = "", duplicate: bool = False) -> bool:
        """Called only by the existing host admission path, after its receipt.

        Returns whether a projection was added, never a new admission receipt.
        """
        scope = request.scope
        if (result.get("ok") is not True or scope.channel != "desktop_pet"
                or request.sender not in _AGENT_KINDS or request.recipient not in _AGENT_KINDS):
            return False
        physical = (scope.profile_user_id, scope.session_id, scope.character_pack_id)
        if not self._is_desktop(physical, conversation_ref or scope.conversation_ref):
            return False
        if event.get("source") != "host.agent_messages" or event.get("event_type") != "agent.message":
            return False
        message = _Message.from_fields(_mapping(event.get("data")), scope.character_pack_id)
        expected_sender = _party(request.sender, request.sender_id, scope.character_pack_id)
        expected_recipient = _party(request.recipient, request.recipient_agent_id or scope.character_pack_id,
                                    scope.character_pack_id)
        if message is None or message.identity() != (
                request.message_id, expected_sender, expected_recipient, request.body, request.reply_to):
            return False

        kind = "parent" if request.recipient == "parent_model" else "child"
        accepted_at = None if duplicate or result.get("duplicate") else int(time.time())
        if request.disposition == "dialogue":
            with self._connect(timeout=0.15) as conn:
                job = self._source_job(conn, source_job_id)
                if (job is None or job["channel"] != "desktop_pet" or _coordinates(job) != physical
                        or not self._is_desktop(physical, job["delivery_target"])):
                    return False
                fact = _job_facts(job)[0].get((kind, request.message_id))
            if (fact is None or fact.message.identity() != message.identity() or fact.state == "rejected"
                    or (fact.input_ref is not None and not self._is_desktop(physical, fact.input_ref))):
                return False
            message = fact.message  # use the original labels on successful retries
            if accepted_at is None:
                accepted_at = fact.accepted_at
            state = fact.indexed_state
        elif request.disposition == "memory_only" and result.get("status") == "recorded":
            kind, state, source_job_id = "memory", "recorded", ""
        else:
            return False
        with self._connect(write=True, timeout=0.15) as conn:
            return self._insert(conn, self._space(physical), message, request.disposition, kind,
                                source_job_id, accepted_at, state, result.get("queue_status"))

    @staticmethod
    def _insert(conn: sqlite3.Connection, space_key: str, message: _Message, disposition: str,
                source_kind: str, job_id: str, accepted_at: int | None, state: str,
                queue_status: str | None = None) -> bool:
        lo, hi = sorted((message.sender, message.recipient))
        thread = "p2pt_" + _digest(space_key, lo, hi)
        cursor = conn.execute(_INSERT_MESSAGE_SQL, (
            space_key, _message_ref(thread, message.message_id), message.message_id, thread, lo, hi,
            message.sender, message.recipient, message.sender_label, message.recipient_label, disposition,
            _message_ref(thread, message.reply_to) if message.reply_to else None,
            accepted_at, state, " ".join(message.body.split())[:160], message.body, source_kind, job_id or None,
            queue_status if _safe_text(queue_status, 64) else None,
        ))
        if cursor.rowcount != 1:
            return False
        conn.execute(_UPSERT_THREAD_SQL, (space_key, lo, hi, thread, cursor.lastrowid))
        return True

    def list_threads(self, space_key: str, *, cursor: str | None = None, limit: int = 50) -> dict[str, Any]:
        limit = _limit(limit)
        binding = _digest(space_key)
        before = None
        if cursor is not None:
            token = _CURSOR.fullmatch(cursor) if isinstance(cursor, str) else None
            if token is None or token[1] != binding or not _bounded_id(int(token[2]), minimum=1):
                raise ValueError("p2p_cursor_invalid")
            before = int(token[2])
        sql = _THREAD_SQL + (" AND t.last_id<?" if before is not None else "") + " ORDER BY t.last_id DESC LIMIT ?"
        params = (space_key, before, limit + 1) if before is not None else (space_key, limit + 1)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return {"threads": [dict(row) for row in rows[:limit]],
                "next_cursor": f"p2pc_{binding}.{rows[limit - 1]['last_id']}" if len(rows) > limit else None}

    @staticmethod
    def _message_page_query(space_key: str, thread_ref: str | None, before_id: int | None,
                            after_id: int | None, limit: int) -> tuple[str, tuple]:
        where = ["space_key=?"]
        params: list[str | int] = [space_key]
        if thread_ref is not None:
            where.append("thread_ref=?")
            params.append(thread_ref)
        if before_id is not None:
            where.append("id<?")
            params.append(before_id)
        if after_id is not None:
            where.append("id>?")
            params.append(after_id)
        order = "ASC" if after_id is not None else "DESC"
        return ("SELECT * FROM agent_message_index WHERE " + " AND ".join(where) + f" ORDER BY id {order} LIMIT ?",
                (*params, limit + 1))

    def list_messages(self, space_key: str, *, thread_ref: str | None = None,
                      before_id: int | None = None, after_id: int | None = None, limit: int = 50) -> dict[str, Any]:
        limit = _limit(limit)
        if thread_ref is not None and (not isinstance(thread_ref, str) or not _THREAD_REF.fullmatch(thread_ref)):
            raise ValueError("p2p_thread_ref_invalid")
        if (before_id is not None and after_id is not None
                or before_id is not None and not _bounded_id(before_id, minimum=1)
                or after_id is not None and not _bounded_id(after_id, minimum=0)):
            raise ValueError("p2p_range_invalid")
        sql, params = self._message_page_query(space_key, thread_ref, before_id, after_id, limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        page = rows[:limit] if after_id is not None else rows[:limit][::-1]
        return {"messages": [self._message_dto(row) for row in page], "has_more": len(rows) > limit,
                "next_before_id": page[0]["id"] if after_id is None and len(rows) > limit else None,
                "next_after_id": page[-1]["id"] if page else after_id if after_id is not None else 0}

    def get_message(self, space_key: str, message_ref: str) -> dict[str, Any] | None:
        if not isinstance(message_ref, str) or not _MESSAGE_REF.fullmatch(message_ref):
            raise ValueError("p2p_message_ref_invalid")
        with self._connect() as conn:
            row = conn.execute(_DETAIL_SQL, (space_key, message_ref)).fetchone()
            if row is None:
                return None
            current = self._observe_job(conn, row) if row["source_job_id"] is not None else None
            return self._message_dto(row, current=current)

    @staticmethod
    def _message_dto(row: sqlite3.Row, *, current: tuple[str, str | None] | None = None) -> dict:
        state, job_status = current if current is not None else (row["state"], None)
        dto = {key: row[key] for key in ("id", "message_ref", "thread_ref", "sender_key", "recipient_key",
                                        "sender_label_at_send", "recipient_label_at_send", "body", "disposition",
                                        "reply_to", "accepted_at", "queue_status_at_admission")}
        return {**dto, "state": state, "state_revision": row["state_revision"] + int(state != row["state"]),
                "state_source": "job" if current is not None else "indexed",
                "job_status": job_status, "in_history": None if state == "unknown" else state == "recorded"}

    def _observe_job(self, conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[str, str | None]:
        job_id = row["source_job_id"]
        kind = row["source_kind"]
        # A deferred mailbox receipt is marked consumed on the old run merely
        # to move it. Follow the exact successor, not the Agent's latest run.
        visited: set[str] = set()
        for _ in range(8):
            if job_id in visited:
                break
            visited.add(job_id)
            job = self._source_job(conn, job_id)
            if job is None or job["channel"] != "desktop_pet":
                break
            physical = _coordinates(job)
            if (not all(_safe_text(part, 256) for part in physical) or self._space(physical) != row["space_key"]
                    or (self._reference_resolver is not None and not self._is_desktop(physical, job["delivery_target"]))):
                break
            fact = _job_facts(job)[0].get((kind, row["message_id"]))
            if (fact is None or fact.message.sender != row["sender_key"] or fact.message.recipient != row["recipient_key"]
                    or fact.message.body != row["body"]
                    or (_message_ref(row["thread_ref"], fact.message.reply_to) if fact.message.reply_to else None) != row["reply_to"]
                    or (self._reference_resolver is not None and fact.input_ref is not None
                        and not self._is_desktop(physical, fact.input_ref))):
                break
            if not fact.deferred_job_id:
                # For a parent-bound message the source is the sender's run,
                # not an observation of the parent recipient's execution state.
                return fact.state, job["status"] if kind == "child" else None
            job_id = fact.deferred_job_id
        return "unknown", None

    def _backfill_state(self, conn: sqlite3.Connection) -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM agent_message_backfill_state WHERE bot_id=?", (self.bot_id,)).fetchone()

    def backfill_batch(self, *, limit: int = 25, restart: bool = False) -> dict[str, Any]:
        """One explicitly requested batch over a fixed top-level Jobs sequence window.

        ``restart=True`` is for a new pass after completion (e.g. previously
        pending parent messages may now have durable recorded evidence).
        """
        limit = _limit(limit)
        if self._reference_resolver is None:
            raise ValueError("p2p_reference_resolver_required")
        with self._connect() as conn:
            initial = self._backfill_state(conn)
        if initial is None or (restart and initial["last_sequence"] == initial["upper_sequence"]):
            with self._connect(write=True) as conn:
                current = self._backfill_state(conn)
                if current is None or current == initial:
                    upper = conn.execute("SELECT COALESCE(MAX(sequence),0) FROM host_jobs").fetchone()[0]
                    generation = 1 if current is None else current["generation"] + 1
                    conn.execute("INSERT OR REPLACE INTO agent_message_backfill_state "
                                 "(bot_id,generation,upper_sequence) VALUES (?,?,?)", (self.bot_id, generation, upper))
        with self._connect() as conn:
            current = self._backfill_state(conn)
            start, upper = current["last_sequence"], current["upper_sequence"]
            if start == upper:
                return self._backfill_result(current)
            heads = conn.execute(_BACKFILL_SQL, (start, upper, limit)).fetchall()
            candidates, gaps = self._historical_candidates(conn, heads)
        inserted = 0
        for offset in range(0, len(candidates), _BACKFILL_WRITE_SIZE):
            with self._connect(write=True) as conn:
                observed = self._backfill_state(conn)
                if observed != current:
                    return self._backfill_result(observed, inserted=inserted, superseded=True)
                for space, job_id, fact in candidates[offset:offset + _BACKFILL_WRITE_SIZE]:
                    inserted += self._insert(conn, space, fact.message, "dialogue", fact.kind,
                                             job_id, fact.accepted_at, fact.indexed_state)
        watermark = heads[-1]["sequence"] if len(heads) == limit else upper
        with self._connect(write=True) as conn:
            observed = self._backfill_state(conn)
            if observed != current:
                return self._backfill_result(observed, inserted=inserted, superseded=True)
            conn.execute("UPDATE agent_message_backfill_state SET last_sequence=?, "
                         "scanned_jobs=scanned_jobs+?,coverage_gaps=coverage_gaps+? WHERE bot_id=?",
                         (watermark, len(heads), gaps, self.bot_id))
            return self._backfill_result(self._backfill_state(conn), inserted=inserted)

    def _historical_candidates(self, conn: sqlite3.Connection, heads: list[sqlite3.Row]) -> tuple[list, int]:
        candidates, gaps = [], 0
        for heading in heads:
            if heading["capability_source"] != "subagent" or heading["capability_id"] != "spawn_subagent":
                continue
            if heading["channel"] != "desktop_pet":
                # Unknown legacy channels are not assigned to desktop by guess.
                gaps += int(not heading["channel"])
                continue
            job = self._source_job(conn, heading["job_id"])
            if job is None:
                continue
            physical = _coordinates(job)
            if not self._is_desktop(physical, job["delivery_target"]):
                gaps += 1
                continue
            space = self._space(physical)
            facts, invalid = _job_facts(job)
            gaps += invalid
            for fact in facts.values():
                if fact.state == "rejected":
                    continue
                if ((fact.kind == "parent" and fact.state != "recorded")
                        or (fact.input_ref is not None and not self._is_desktop(physical, fact.input_ref))):
                    gaps += 1
                    continue
                candidates.append((space, job["job_id"], fact))
        return candidates, gaps

    @staticmethod
    def _backfill_result(row: sqlite3.Row, *, inserted: int = 0, superseded: bool = False) -> dict[str, Any]:
        complete = row["last_sequence"] == row["upper_sequence"]
        return {"status": "superseded" if superseded else "completed" if complete else "running",
                "generation": row["generation"], "last_sequence": row["last_sequence"],
                "upper_sequence": row["upper_sequence"], "scanned_jobs": row["scanned_jobs"],
                "indexed_messages": inserted, "coverage_gaps": row["coverage_gaps"],
                # MemCore-only history and inputs appended to already-passed
                # Jobs rows are not covered by this top-level Jobs snapshot.
                "coverage_complete": False}
