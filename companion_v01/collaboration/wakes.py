"""Transactional room wake outbox, serial/parallel desktop dispatching, and restart recovery."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from typing import Any
from uuid import uuid4

from companion_v01.channels.desktop.delivery.events import DesktopTurnEventRelay
from companion_v01.channels.desktop.delivery.mirror import DesktopEventMirror, desktop_frame_presentation
from companion_v01.channels.desktop.turns import process_background_desktop_turn
from companion_v01.agent.controls.coordinator import TurnAlreadyOccupied
from .routing import RoomWakeRoute
from companion_v01.jobs.contracts import HostJob, HostJobOwner, JOB_TERMINAL_STATUSES

from .models import CollaborationError, Principal, canonical_json, participant_key, room_wake_final_text

logger = logging.getLogger("akane.collaboration.wakes")

WAKE_SOURCE = "collaboration_room_wake"
WAKE_ORDERS = ("parallel", "serial")
_CLAIM_LEASE_MS = 60_000


def _wake_id() -> str:
    return f"rwake_{uuid4().hex}"


def _epoch_ms() -> int:
    return time.time_ns() // 1_000_000


def _post_claim_reason(conn: sqlite3.Connection, row: dict[str, Any]) -> str:
    """Verify this outbox lease inside the destination's actual INSERT transaction."""
    member = conn.execute("SELECT m.last_delivered_seq FROM room_wakes w JOIN room_memberships m "
        "ON m.membership_id=w.membership_id WHERE w.intent_id=? AND w.state='claimed' AND w.claimed_by=?",
        (row['intent_id'], row['claim_owner'])).fetchone()
    if member is None:
        return 'wake_claim_lost'
    return 'already_delivered' if member[0] >= row['event_seq'] else ''


def upsert_space_binding(conn: sqlite3.Connection, principal: Principal, now_ms: int) -> None:
    """Persist physical desktop space coordinates for crash-safe wake recovery and deletion hooks."""
    conn.execute(
        "INSERT INTO room_space_bindings (space_key, bot_id, profile_user_id, session_id, character_pack_id, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(space_key) DO UPDATE SET "
        "  bot_id = excluded.bot_id, profile_user_id = excluded.profile_user_id, "
        "  session_id = excluded.session_id, character_pack_id = excluded.character_pack_id, "
        "  updated_at = excluded.updated_at",
        (
            principal.space_key,
            principal.bot_id,
            principal.profile_user_id,
            principal.session_id,
            principal.character_pack_id,
            now_ms,
        ),
    )


def insert_room_wakes(
    conn: sqlite3.Connection,
    *,
    room_id: str,
    event_seq: int,
    entries: list[dict[str, Any]],
    order_mode: str,
    now_ms: int,
) -> list[dict[str, Any]]:
    """Insert pending room_wakes rows inside the caller's BEGIN IMMEDIATE transaction."""
    receipts: list[dict[str, Any]] = []
    previous_intent_id: str | None = None
    for entry in entries:
        membership_id = str(entry["membership_id"])
        status = str(entry["status"])
        reason = str(entry.get("reason") or "")
        if status != "pending":
            receipts.append({
                "wake_id": None,
                "membership_id": membership_id,
                "status": status,
                "reason": reason,
            })
            continue
        intent_id = _wake_id()
        depends_on = previous_intent_id if order_mode == "serial" else None
        conn.execute(
            "INSERT INTO room_wakes "
            "(room_id, event_seq, membership_id, intent_id, state, depends_on_intent_id, "
            " created_at, updated_at, order_mode, posted, reason) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, 0, '')",
            (room_id, event_seq, membership_id, intent_id, depends_on, now_ms, now_ms, order_mode),
        )
        previous_intent_id = intent_id
        receipt: dict[str, Any] = {
            "wake_id": intent_id,
            "membership_id": membership_id,
            "status": "pending",
            "reason": "",
        }
        if depends_on is not None:
            receipt["depends_on_wake_id"] = depends_on
        receipts.append(receipt)
    return receipts


def cascade_serial_cancellations(
    conn: sqlite3.Connection,
    *,
    seed_intent_ids: list[str],
    reason: str,
    now_ms: int,
) -> int:
    """Skip downstream serial wakes whenever a predecessor fails or is cancelled."""
    frontier = [item for item in seed_intent_ids if item]
    visited = set(frontier)
    cancelled_count = 0
    while frontier:
        placeholders = ",".join("?" for _ in frontier)
        children = conn.execute(
            f"SELECT intent_id FROM room_wakes "
            f"WHERE state IN ('pending', 'claimed') AND depends_on_intent_id IN ({placeholders})",
            tuple(frontier),
        ).fetchall()
        next_frontier: list[str] = []
        for child in children:
            intent_id = str(child["intent_id"])
            if intent_id in visited:
                continue
            visited.add(intent_id)
            next_frontier.append(intent_id)
        if next_frontier:
            child_placeholders = ",".join("?" for _ in next_frontier)
            cur = conn.execute(
                f"UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                f"reason = ?, claimed_by = NULL, claim_until = NULL "
                f"WHERE intent_id IN ({child_placeholders}) AND state IN ('pending', 'claimed')",
                (now_ms, now_ms, reason, *next_frontier),
            )
            cancelled_count += max(0, cur.rowcount)
        frontier = next_frontier
    return cancelled_count


def cancel_wakes_for_membership(
    conn: sqlite3.Connection,
    *,
    room_id: str,
    membership_id: str,
    reason: str,
    now_ms: int,
) -> int:
    rows = conn.execute(
        "SELECT intent_id FROM room_wakes WHERE room_id = ? AND membership_id = ? AND state IN ('pending', 'claimed')",
        (room_id, membership_id),
    ).fetchall()
    ids = [str(row["intent_id"]) for row in rows]
    if not ids:
        return 0
    conn.execute(
        "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
        "reason = ?, claimed_by = NULL, claim_until = NULL "
        "WHERE room_id = ? AND membership_id = ? AND state IN ('pending', 'claimed')",
        (now_ms, now_ms, reason, room_id, membership_id),
    )
    cascade_serial_cancellations(conn, seed_intent_ids=ids, reason="predecessor_cancelled", now_ms=now_ms)
    return len(ids)


def cancel_wakes_for_room(
    conn: sqlite3.Connection,
    *,
    room_id: str,
    reason: str,
    now_ms: int,
) -> int:
    rows = conn.execute(
        "SELECT intent_id FROM room_wakes WHERE room_id = ? AND state IN ('pending', 'claimed')",
        (room_id,),
    ).fetchall()
    ids = [str(row["intent_id"]) for row in rows]
    if not ids:
        return 0
    conn.execute(
        "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
        "reason = ?, claimed_by = NULL, claim_until = NULL "
        "WHERE room_id = ? AND state IN ('pending', 'claimed')",
        (now_ms, now_ms, reason, room_id),
    )
    return len(ids)


def note_membership_posted(conn: sqlite3.Connection, *, room_id: str, membership_id: str, now_ms: int) -> None:
    """Durably note that an active woken member posted a message to this room."""
    conn.execute(
        "UPDATE room_wakes SET posted = 1, updated_at = ? "
        "WHERE room_id = ? AND membership_id = ? AND state IN ('admitted', 'observed')",
        (now_ms, room_id, membership_id),
    )


def _wake_prompt_and_event(
    *,
    wake_id: str,
    room_id: str,
    room_title: str,
    short_ref: str,
    membership_id: str,
    event_seq: int,
    event_kind: str,
    sender_label: str,
    body: str,
    order_mode: str,
    broadcast: bool = False,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    wake_meta = {
        "wake_id": wake_id,
        "room_id": room_id,
        "room_title": room_title,
        "membership_id": membership_id,
        "event_seq": event_seq,
        "event_kind": event_kind,
        "order": order_mode,
    }
    trigger_desc = f"当前群：{room_title} [{short_ref}]。" + (
        f"{sender_label} 向全群发送了消息 #{event_seq}。" if broadcast else
        f"{sender_label} 在消息 #{event_seq} 中 @ 了你。" if event_kind == 'message' else
        f"{sender_label} 请你在群里发言（主持通知，不是引用目标）。"
    )
    quoted = f"\n触发内容：\n{body.strip()}" if body.strip() else ""
    instruction = (
        '\n在本群接话可用 agent_room(action="post", body=..., finish_turn=true)。'
        '只有引用某条聊天消息才填 reply_to_seq；普通最终回复留在自己的对话里。'
    )
    prompt_text = f"{trigger_desc}{quoted}{instruction}"
    event = {
        "event_type": "room.wake",
        "source": "host.collaboration",
        "data": {
            "room_id": short_ref,
            "room_title": room_title,
            **({"message_seq": event_seq} if event_kind == 'message' else {}),
            "event_kind": event_kind,
            "sender_label": sender_label,
            "body": body,
            "order": order_mode,
        },
    }
    return prompt_text, event, wake_meta


class RoomWakeDispatcher:
    """Desktop-only wake outbox dispatcher with serial dependencies, settlement, and recovery."""

    def __init__(self, service: Any) -> None:
        self._service = service
        self._worker_id = f"rwaker_{uuid4().hex[:12]}"
        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._nudge_task: asyncio.Task[Any] | None = None
        self._dirty = False
        self._stopped = False
        self._dispatch_lock = threading.Lock()
        self._session_work_queue: Any = None
        self._session_inbox_store: Any = None
        self._host_subagent_jobs: Any = None
        self._job_store: Any = None
        self._conversation_refs: Any = None
        self._turn_coordinator: Any = None
        self._turn_requests: Any = None

    def bind_runtime(
        self,
        *,
        session_work_queue: Any = None,
        session_inbox_store: Any = None,
        host_subagent_jobs: Any = None,
        job_store: Any = None,
        conversation_refs: Any = None,
        turn_coordinator: Any = None,
        turn_requests: Any = None,
    ) -> None:
        with self._lock:
            self._stopped = False
            if session_work_queue is not None:
                self._session_work_queue = session_work_queue
                session_work_queue.register_handler(
                    WAKE_SOURCE,
                    self._run_role_wake,
                    on_error=self._run_role_wake_error,
                )
            if session_inbox_store is not None:
                self._session_inbox_store = session_inbox_store
            if host_subagent_jobs is not None:
                self._host_subagent_jobs = host_subagent_jobs
                bind_obs = getattr(host_subagent_jobs, "bind_terminal_observer", None)
                if callable(bind_obs):
                    bind_obs(self.on_subagent_job_terminal)
            if job_store is not None:
                self._job_store = job_store
            if conversation_refs is not None:
                self._conversation_refs = conversation_refs
            if turn_coordinator is not None:
                self._turn_coordinator = turn_coordinator
                turn_coordinator.bind_stop_listener(self._record_role_stop)
            if turn_requests is not None:
                self._turn_requests = turn_requests

    def _record_role_stop(self, *, profile_user_id, session_id, turn_token) -> None:
        if profile_user_id == 'master' and self._session_inbox_store is not None:
            self._session_inbox_store.record_turn_stop('\0'.join((profile_user_id, session_id)))

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        with self._lock:
            self._loop = loop
            if loop is not None:
                self._stopped = False

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            task = self._nudge_task
            self._nudge_task = None
            loop = self._loop
        if task is not None and not task.done() and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def _runtime_ready(self) -> bool:
        return (
            self._session_work_queue is not None
            or self._host_subagent_jobs is not None
        )

    def nudge(self) -> None:
        """Schedule asynchronous dispatch without blocking the caller or holding SQLite locks."""
        with self._lock:
            if self._stopped or not self._runtime_ready():
                return
            self._dirty = True
            loop = self._loop
            if loop is None or loop.is_closed():
                return

        def _schedule() -> None:
            with self._lock:
                if self._stopped:
                    return
                if self._nudge_task is not None and not self._nudge_task.done():
                    self._dirty = True
                    return
                self._nudge_task = asyncio.create_task(self._run_nudge())

        try:
            loop.call_soon_threadsafe(_schedule)
        except RuntimeError:
            pass

    async def _run_nudge(self) -> None:
        try:
            while not self._stopped:
                with self._lock:
                    self._dirty = False
                await self.dispatch_due_async()
                with self._lock:
                    if not self._dirty or self._stopped:
                        return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("room wake background dispatch failed")

    async def wait_nudge_idle(self) -> None:
        """Await any currently scheduled background nudge task (useful in tests and shutdown)."""
        while True:
            with self._lock:
                task = self._nudge_task
            if task is None or task.done():
                return
            await asyncio.shield(task)

    async def recover(self) -> dict[str, Any]:
        """Idempotently recover orphaned claims and reconcile admitted wakes after restart."""
        if not self._runtime_ready():
            return {"ok": True, "reconciled": 0, "dispatched": 0}
        reconciled = await asyncio.to_thread(self._reconcile_on_startup)
        dispatched = await self.dispatch_due_async()
        return {"ok": True, "reconciled": reconciled, "dispatched": dispatched}

    def _reconcile_on_startup(self) -> int:
        now = _epoch_ms()
        reconciled = 0
        with self._service.store.write() as conn:
            # 1. Process crashed between claim and admission: reset back to pending.
            cur = conn.execute(
                "UPDATE room_wakes SET state = 'pending', claimed_by = NULL, claim_until = NULL, updated_at = ? "
                "WHERE state = 'claimed' AND job_or_item_id IS NULL",
                (now,),
            )
            reconciled += max(0, cur.rowcount)

            # 2. Reconcile admitted/observed wakes against Jobs and durable session inbox.
            rows = conn.execute(
                "SELECT w.intent_id, w.room_id, w.membership_id, w.state, w.job_or_item_id, w.posted, "
                "       m.participant_ref, m.left_seq, r.status AS room_status, "
                "       b.profile_user_id, b.session_id "
                "FROM room_wakes AS w "
                "JOIN room_memberships AS m ON m.membership_id = w.membership_id "
                "JOIN rooms AS r ON r.room_id = w.room_id "
                "LEFT JOIN room_space_bindings AS b ON b.space_key = r.space_key "
                "WHERE w.state IN ('admitted', 'observed')"
            ).fetchall()

            for row in rows:
                intent_id = str(row["intent_id"])
                target_id = str(row["job_or_item_id"] or "")
                participant_ref = str(row["participant_ref"])
                if not target_id:
                    conn.execute(
                        "UPDATE room_wakes SET state = 'pending', claimed_by = NULL, claim_until = NULL, updated_at = ? "
                        "WHERE intent_id = ?",
                        (now, intent_id),
                    )
                    reconciled += 1
                    continue

                if participant_ref.startswith("subagent_"):
                    if self._job_store is None or not row["profile_user_id"]:
                        continue
                    owner = HostJobOwner(str(row["profile_user_id"]), str(row["session_id"]))
                    job = self._job_store.get(target_id, owner=owner)
                    if job is None:
                        if row["room_status"] != "active" or row["left_seq"] is not None:
                            conn.execute(
                                "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                                "reason = 'room_membership_closed' WHERE intent_id = ?",
                                (now, now, intent_id),
                            )
                            cascade_serial_cancellations(conn, seed_intent_ids=[intent_id],
                                                         reason="predecessor_cancelled", now_ms=now)
                        else:
                            conn.execute(
                                "UPDATE room_wakes SET state = 'pending', job_or_item_id = NULL, "
                                "claimed_by = NULL, claim_until = NULL, updated_at = ? WHERE intent_id = ?",
                                (now, intent_id),
                            )
                        reconciled += 1
                    elif job.status in JOB_TERMINAL_STATUSES:
                        self._settle_in_tx(
                            conn,
                            intent_id=intent_id,
                            posted=bool(row["posted"]),
                            outcome="succeeded" if job.status == "succeeded" else (
                                "stopped" if job.status == "cancelled" else "failed"
                            ),
                            now_ms=now,
                        )
                        reconciled += 1
                elif participant_ref == "parent_model":
                    if self._session_inbox_store is None:
                        continue
                    item = self._session_inbox_store.get(target_id)
                    if item is None:
                        if row["room_status"] != "active" or row["left_seq"] is not None:
                            conn.execute(
                                "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                                "reason = 'room_membership_closed' WHERE intent_id = ?",
                                (now, now, intent_id),
                            )
                            cascade_serial_cancellations(conn, seed_intent_ids=[intent_id],
                                                         reason="predecessor_cancelled", now_ms=now)
                        else:
                            conn.execute(
                                "UPDATE room_wakes SET state = 'pending', job_or_item_id = NULL, "
                                "claimed_by = NULL, claim_until = NULL, updated_at = ? WHERE intent_id = ?",
                                (now, intent_id),
                            )
                        reconciled += 1
                    elif item.status in {"committed", "failed", "cancelled"}:
                        outcome = (
                            "succeeded" if item.status == "committed"
                            else ("stopped" if item.status == "cancelled" else "failed")
                        )
                        self._settle_in_tx(
                            conn,
                            intent_id=intent_id,
                            posted=bool(row["posted"]),
                            outcome=outcome,
                            now_ms=now,
                        )
                        reconciled += 1
        return reconciled

    def _settle_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        intent_id: str,
        posted: bool,
        outcome: str,
        now_ms: int,
        reason_override: str = "",
    ) -> None:
        if outcome == "succeeded":
            new_state = "settled"
            reason = reason_override or ("posted" if posted else "no_post")
            cascade_reason = ""
        elif outcome == "stopped":
            new_state = "cancelled"
            reason = reason_override or "turn_stopped"
            cascade_reason = "predecessor_cancelled"
        else:
            new_state = "rejected"
            reason = reason_override or "turn_failed"
            cascade_reason = "predecessor_failed"
        conn.execute(
            "UPDATE room_wakes SET state = ?, settled_at = ?, updated_at = ?, reason = ?, "
            "claimed_by = NULL, claim_until = NULL "
            "WHERE intent_id = ? AND state IN ('claimed', 'admitted', 'observed')",
            (new_state, now_ms, now_ms, reason, intent_id),
        )
        if cascade_reason:
            cascade_serial_cancellations(conn, seed_intent_ids=[intent_id], reason=cascade_reason, now_ms=now_ms)

    async def dispatch_due_async(self) -> int:
        """Claim and admit every currently ready wake; never holds SQLite locks across admission."""
        if self._stopped or not self._runtime_ready():
            return 0
        dispatched = 0
        while not self._stopped:
            batch_start = time.monotonic()
            claimed = await asyncio.to_thread(self._claim_ready_batch)
            if not claimed:
                break
            batch_ready = time.monotonic()
            for candidate in claimed:
                if self._stopped:
                    break
                admit_start = time.monotonic()
                await self._admit_claimed(candidate)
                end = time.monotonic()
                if end - batch_start >= 1.0:
                    logger.info('room_wake_slow_admission wake=%s claim_ms=%.0f wait_in_batch_ms=%.0f admit_ms=%.0f',
                                candidate['intent_id'], (batch_ready - batch_start) * 1000,
                                (admit_start - batch_ready) * 1000, (end - admit_start) * 1000)
                dispatched += 1
        return dispatched

    def _claim_ready_batch(self, *, limit: int = 32) -> list[dict[str, Any]]:
        if not self._dispatch_lock.acquire(blocking=False):
            return []
        try:
            now = _epoch_ms()
            claimed: list[dict[str, Any]] = []
            with self._service.store.write() as conn:
                # Expire stale unfinished claims.
                conn.execute(
                    "UPDATE room_wakes SET state = 'pending', claimed_by = NULL, claim_until = NULL, updated_at = ? "
                    "WHERE state = 'claimed' AND job_or_item_id IS NULL AND claim_until IS NOT NULL AND claim_until <= ?",
                    (now, now),
                )
                # Cascade any pending wakes whose predecessor already failed or was cancelled.
                broken = conn.execute(
                    "SELECT w.intent_id, p.state AS pred_state "
                    "FROM room_wakes AS w "
                    "JOIN room_wakes AS p ON p.intent_id = w.depends_on_intent_id "
                    "WHERE w.state = 'pending' AND p.state IN ('cancelled', 'rejected')"
                ).fetchall()
                for row in broken:
                    reason = "predecessor_failed" if row["pred_state"] == "rejected" else "predecessor_cancelled"
                    intent_id = str(row["intent_id"])
                    conn.execute(
                        "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, reason = ? "
                        "WHERE intent_id = ? AND state = 'pending'",
                        (now, now, reason, intent_id),
                    )
                    cascade_serial_cancellations(conn, seed_intent_ids=[intent_id], reason=reason, now_ms=now)

                rows = conn.execute(
                    "SELECT w.intent_id, w.room_id, w.event_seq, w.membership_id, w.order_mode, "
                    "       m.participant_ref, m.display_name, m.left_seq, "
                    "       r.title AS room_title, r.status AS room_status, r.space_key, "
                    "       a.short_number, "
                    "       msg.kind AS event_kind, msg.sender_label_at_send, msg.body, "
                    "       (msg.kind='message' AND json_extract(msg.payload_json,'$.wake_policy')='all' "
                    "        AND COALESCE(json_array_length(msg.payload_json,'$.mentions'),0)=0) AS broadcast, "
                    "       b.bot_id, b.profile_user_id, b.session_id, b.character_pack_id "
                    "FROM room_wakes AS w "
                    "JOIN room_memberships AS m ON m.membership_id = w.membership_id "
                    "JOIN rooms AS r ON r.room_id = w.room_id "
                    "JOIN room_messages AS msg ON msg.room_id = w.room_id AND msg.seq = w.event_seq "
                    "JOIN room_aliases AS a ON a.room_id=r.room_id AND a.space_key=r.space_key "
                    "LEFT JOIN room_space_bindings AS b ON b.space_key = r.space_key "
                    "LEFT JOIN room_wakes AS pred ON pred.intent_id = w.depends_on_intent_id "
                    "WHERE w.state = 'pending' "
                    "  AND (w.depends_on_intent_id IS NULL "
                    "       OR (pred.state = 'settled' AND pred.reason IN ('posted', 'no_post'))) "
                    "ORDER BY w.event_seq ASC, w.membership_id ASC "
                    "LIMIT ?",
                    (limit,),
                ).fetchall()

                for row in rows:
                    intent_id = str(row["intent_id"])
                    if row["room_status"] != "active" or row["left_seq"] is not None:
                        reason = "room_closed" if row["room_status"] != "active" else "room_membership_closed"
                        conn.execute(
                            "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, reason = ? "
                            "WHERE intent_id = ? AND state = 'pending'",
                            (now, now, reason, intent_id),
                        )
                        cascade_serial_cancellations(conn, seed_intent_ids=[intent_id],
                                                     reason="predecessor_cancelled", now_ms=now)
                        continue
                    if (not row["profile_user_id"] or row["profile_user_id"] != "master"
                            or row["bot_id"] != self._service.bot_id):
                        conn.execute(
                            "UPDATE room_wakes SET state = 'rejected', settled_at = ?, updated_at = ?, "
                            "reason = 'desktop_space_unavailable' WHERE intent_id = ? AND state = 'pending'",
                            (now, now, intent_id),
                        )
                        cascade_serial_cancellations(conn, seed_intent_ids=[intent_id],
                                                     reason="predecessor_failed", now_ms=now)
                        continue
                    participant_ref = str(row["participant_ref"])
                    if participant_ref.startswith("subagent_"):
                        principal = Principal(
                            str(row["bot_id"]),
                            str(row["profile_user_id"]),
                            str(row["session_id"]),
                            str(row["character_pack_id"]),
                            "human",
                        )
                        if self._service.directory.get(conn, principal, participant_ref) is None:
                            conn.execute(
                                "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                                "reason = 'participant_unavailable' WHERE intent_id = ? AND state = 'pending'",
                                (now, now, intent_id),
                            )
                            cascade_serial_cancellations(conn, seed_intent_ids=[intent_id],
                                                         reason="predecessor_cancelled", now_ms=now)
                            continue
                    elif participant_ref != "parent_model":
                        conn.execute(
                            "UPDATE room_wakes SET state = 'cancelled', settled_at = ?, updated_at = ?, "
                            "reason = 'target_not_model' WHERE intent_id = ? AND state = 'pending'",
                            (now, now, intent_id),
                        )
                        continue

                    claim_owner = f'{self._worker_id}:{uuid4().hex}'
                    cur = conn.execute(
                        "UPDATE room_wakes SET state = 'claimed', claimed_by = ?, claim_until = ?, updated_at = ? "
                        "WHERE intent_id = ? AND state = 'pending'",
                        (claim_owner, now + _CLAIM_LEASE_MS, now, intent_id),
                    )
                    if cur.rowcount == 1:
                        claimed.append({**row, 'claim_owner': claim_owner})
            return claimed
        finally:
            self._dispatch_lock.release()

    async def _admit_claimed(self, row: dict[str, Any]) -> None:
        intent_id = str(row["intent_id"])
        participant_ref = str(row["participant_ref"])
        try:
            if participant_ref.startswith("subagent_"):
                admitted_id, err = await asyncio.to_thread(self._admit_subagent_wake, row)
            elif participant_ref == "parent_model":
                admitted_id, err = await self._admit_role_wake(row)
            else:
                admitted_id, err = "", "target_not_model"
        except Exception as exc:
            logger.exception("room wake admission failed: %s", intent_id)
            admitted_id, err = "", f"admission_error:{type(exc).__name__}"

        now = _epoch_ms()
        if admitted_id and not err:
            with self._service.store.write() as conn:
                conn.execute(
                    "UPDATE room_wakes SET state = 'admitted', job_or_item_id = ?, "
                    "claimed_by = NULL, claim_until = NULL, updated_at = ? "
                    "WHERE intent_id = ? AND state = 'claimed' AND claimed_by=?",
                    (admitted_id, now, intent_id, row['claim_owner']),
                )
            # Re-check in case subagent job completed synchronously before UPDATE committed.
            if participant_ref.startswith("subagent_") and self._job_store is not None:
                owner = HostJobOwner(str(row["profile_user_id"]), str(row["session_id"]))
                job = self._job_store.get(admitted_id, owner=owner)
                if job is not None and job.status in JOB_TERMINAL_STATUSES:
                    self.on_subagent_job_terminal(job)
            elif participant_ref == 'parent_model':
                # A replay may rediscover an already terminal queue receipt.
                item = await asyncio.to_thread(self._session_inbox_store.get, admitted_id)
                if item and item.status in {'committed', 'cancelled', 'failed'}:
                    outcome = {'committed': 'succeeded', 'cancelled': 'stopped', 'failed': 'failed'}[item.status]
                    self._settle_wake_by_id(intent_id, outcome=outcome)
        else:
            with self._service.store.write() as conn:
                if conn.execute("SELECT 1 FROM room_wakes WHERE intent_id=? AND state='claimed' AND claimed_by=?",
                                (intent_id, row['claim_owner'])).fetchone() is None:
                    return
                self._settle_in_tx(
                    conn,
                    intent_id=intent_id,
                    posted=False,
                    outcome="stopped" if err in {'target_busy', 'target_stopped', 'already_delivered'} else "failed",
                    now_ms=now,
                    reason_override=err or "admission_rejected",
                )
            self.nudge()

    def _issue_desktop_ref(self, *, profile: str, session: str, character: str) -> str:
        refs = self._conversation_refs
        if refs is None:
            return ""
        issue = getattr(refs, "issue_desktop", None)
        if not callable(issue):
            return ""
        return str(issue(
            profile_user_id=profile,
            session_id=session,
            character_pack_id=character,
            owner_private=(profile == "master"),
        ))

    def _admit_subagent_wake(self, row: dict[str, Any]) -> tuple[str, str]:
        runtime = self._host_subagent_jobs
        engine = self._service.engine
        if runtime is None or engine is None:
            return "", "subagent_runtime_unavailable"
        profile = str(row["profile_user_id"])
        session = str(row["session_id"])
        character = str(row["character_pack_id"])
        agent_id = str(row["participant_ref"])
        intent_id = str(row["intent_id"])
        owner = HostJobOwner(profile, session)

        # Reclaim the exact immutable intent, not a newly rendered request
        # (the room title, model route or project may have changed on restart).
        original = runtime.store.get_by_key(owner=owner, capability_source='subagent', capability_id='spawn_subagent',
                                            idempotency_key=f'room-wake:{intent_id}')
        if original is not None:
            if (original.channel != 'desktop_pet' or original.character_pack_id != character
                    or original.payload.get('child_session_id') != agent_id or original.turn_id != f'room-wake:{intent_id}'):
                return '', 'wake_identity_conflict'
            return original.job_id, ''

        bound = runtime.store.subagent_record(agent_id, owner=owner, character_pack_id=character, channel="desktop_pet")
        if not bound or bound.get("deleted") or bound.get("deleting"):
            return "", "participant_unavailable"
        job = bound["job"]
        head = runtime.store.subagent_run_head(job.job_id) or job
        directory = runtime.bound_working_directory(head)
        binding = runtime.store.rebind_subagent_project_state(agent_id, owner=owner)
        next_directory = binding.get("working_directory", directory)
        projects = engine._get_project_workspace_service() if hasattr(engine, "_get_project_workspace_service") else None
        if projects is not None:
            project_scope = projects.scope_for(
                profile_user_id=profile,
                session_id=session,
                client_mode="desktop_pet",
                actor_stable_id=f"desktop:{profile}",
                actor_profile_user_id=profile,
                working_agent=True,
            ).for_agent(agent_id)
            selected = projects.current(scope=project_scope)
            if selected is not None:
                next_directory = selected["working_directory"]
        if head.status not in {"queued", "running", "paused"}:
            directory = next_directory

        from companion_v01.agent.subagents.model_route import resolve_subagent_route

        try:
            preference = runtime.store.get_agent_model_preference(
                owner=owner, character_pack_id=character, channel="desktop_pet", agent_id=agent_id,
            )
            route = resolve_subagent_route(engine, model_override=preference["model_override"])
            if not engine.llm.chat_supports_native_tools(execution_target=route.target):
                return "", "subagent_native_tools_unavailable"
        except Exception as exc:
            return "", str(exc) or "subagent_route_unavailable"

        desktop_ref = self._issue_desktop_ref(profile=profile, session=session, character=character)
        client_ctx = engine._resolve_client_protocol_context({"client_mode": "desktop_pet"})
        selection = engine._resolve_capability_selection(
            client_context=client_ctx,
            profile_user_id=profile,
            session_id=session,
            intent_text=str(row["body"] or ""),
            authorization_profile_user_id=profile,
            character_pack_id=character,
        )
        allowed = set(selection.tool_names)
        if selection.execution_allowlist is not None:
            allowed.intersection_update(selection.execution_allowlist)
        allowed.add("agent_room")

        prompt_text, event, wake_meta = _wake_prompt_and_event(
            wake_id=intent_id,
            room_id=str(row["room_id"]),
            room_title=str(row["room_title"]),
            short_ref=f"room{row['short_number']}",
            membership_id=str(row["membership_id"]),
            event_seq=int(row["event_seq"]),
            event_kind=str(row["event_kind"]),
            broadcast=bool(row['broadcast']),
            sender_label=str(row["sender_label_at_send"]),
            body=str(row["body"] or ""),
            order_mode=str(row["order_mode"] or "parallel"),
        )
        # Execution context is provider metadata; the signed desktop reference
        # travels separately through submit(conversation_ref=...).
        metadata = {
            **route.metadata(),
            "client_mode": "desktop_pet",
            "character_pack_id": character,
            "model_role": route.target.role,
            "actor_stable_id": f"desktop:{profile}",
            "actor_profile_user_id": profile,
            "authorization_profile_user_id": profile,
        }
        receipt = runtime.submit(
            owner=owner,
            task=prompt_text,
            label=str(job.payload.get("label") or row["display_name"] or "工作 Agent"),
            working_directory=directory,
            next_working_directory=next_directory,
            allowed_tools=tuple(sorted(allowed)),
            model=route.target.model,
            reasoning_effort=route.reasoning_effort,
            execution_context=metadata,
            conversation_ref=desktop_ref,
            character_pack_id=character,
            channel="desktop_pet",
            turn_id=f"room-wake:{intent_id}",
            agent_id=agent_id,
            message_id=f"room-wake:{intent_id}",
            sender_kind="host",
            sender_id="host.collaboration",
            reply_delivery={},
            origin="dialogue",
            input_record={
                "actor_stable_id": f"desktop:{profile}",
                "actor_display_name": str(row["sender_label_at_send"]),
                "source_message_id": f"room-wake:{intent_id}",
                "_room_wake": wake_meta,
                "_agent_event": event,
            },
            allow_other_actor=True,
            # Never steer into a previous human/QQ run with its own reply target.
            separate_turn=True,
            room_post_guard=(lambda conn: _post_claim_reason(conn, row)) if row['event_kind'] == 'message' else None,
            completion_mode="silent",
            idempotency_key=f"room-wake:{intent_id}",
        )
        if not receipt.get("ok"):
            return "", str(receipt.get("reason") or "subagent_submit_rejected")
        return str(receipt.get("job_id") or ""), ""

    async def _admit_role_wake(self, row: dict[str, Any]) -> tuple[str, str]:
        queue = self._session_work_queue
        engine = self._service.engine
        if queue is None or engine is None:
            return "", "desktop_queue_unavailable"
        profile = str(row["profile_user_id"])
        session = str(row["session_id"])
        character = str(row["character_pack_id"])
        intent_id = str(row["intent_id"])
        inbox = self._session_inbox_store
        if inbox is None:
            return '', 'desktop_queue_unavailable'
        original = await asyncio.to_thread(inbox.item_by_source_event_id, WAKE_SOURCE, f'room-wake:{intent_id}')
        if original is not None:
            if (original.profile_user_id != profile or original.session_id != session
                    or original.payload.get('character_pack_id') != character or original.payload.get('wake_id') != intent_id):
                return '', 'wake_identity_conflict'
            if original.status == 'queued':
                await queue.schedule_session(original.session_key)
            return original.item_id, ''
        desktop_ref = self._issue_desktop_ref(profile=profile, session=session, character=character)
        if not desktop_ref:
            return "", "desktop_conversation_ref_unavailable"

        prompt_text, event, wake_meta = _wake_prompt_and_event(
            wake_id=intent_id,
            room_id=str(row["room_id"]),
            room_title=str(row["room_title"]),
            short_ref=f"room{row['short_number']}",
            membership_id=str(row["membership_id"]),
            event_seq=int(row["event_seq"]),
            event_kind=str(row["event_kind"]),
            broadcast=bool(row['broadcast']),
            sender_label=str(row["sender_label_at_send"]),
            body=str(row["body"] or ""),
            order_mode=str(row["order_mode"] or "parallel"),
        )
        # Role turn in her real main MemCore memory routed through the desktop queue.
        payload: dict[str, Any] = {
            "real_user_id": profile,
            "user_id": session,
            "character_pack_id": character,
            "client_mode": "desktop_pet",
            "channel": "desktop",
            "actor_stable_id": f"desktop:{profile}",
            "actor_profile_user_id": profile,
            "authorization_profile_user_id": profile,
            "actor_display_name": str(row["sender_label_at_send"]),
            "_memory_desktop_ref": desktop_ref,
            "message": prompt_text,
            "memory_message": prompt_text,
            "turn_kind": "plugin_event",
            "plugin_external_event": event,
            "_room_wake": wake_meta,
        }
        policy = getattr(engine, "owner_private_policy", None)
        coordinates = (profile, session)
        if policy is not None:
            policy.stamp_desktop(payload, owner_authenticated=True, character=character)
            coordinates = policy.resolve(payload, character=character).memory_identity

        coordinator = self._turn_coordinator
        is_post = row['event_kind'] == 'message'
        if is_post and coordinator is None:
            return '', 'desktop_queue_unavailable'
        receipt = await queue.enqueue(
            session_key="\0".join(coordinates),
            profile_user_id=profile,
            session_id=session,
            kind="turn",
            payload={
                "turn_payload": payload,
                "wake_id": intent_id,
                "room_id": str(row["room_id"]),
                "membership_id": str(row["membership_id"]),
                "profile_user_id": profile,
                "session_id": session,
                "character_pack_id": character,
            },
            source=WAKE_SOURCE,
            source_event_id=f"room-wake:{intent_id}",
            idle_guard=(lambda conn: _post_claim_reason(conn, row) or coordinator.idle_admission_reason(*coordinates)) if is_post else None,
            idle_resume_sources=('desktop_workbench', 'desktop_pet', WAKE_SOURCE),
            schedule=True,
        )
        if not receipt.get("ok"):
            return "", str(receipt.get("reason") or "desktop_queue_rejected")
        return str(receipt.get("item_id") or ""), ""

    async def _run_role_wake(self, _key: str, items: list[Any]) -> None:
        item = items[0]
        body = dict(item.payload or {})
        payload = dict(body.get("turn_payload") or {})
        wake_id = str(body.get("wake_id") or "")
        profile = str(body.get("profile_user_id") or payload.get("real_user_id") or "")
        session = str(body.get("session_id") or payload.get("user_id") or "")
        character = str(body.get("character_pack_id") or payload.get("character_pack_id") or "")
        engine = self._service.engine
        queue = self._session_work_queue

        # Recovered desktop wakes must not inherit a QQ automatic reply destination.
        for key in ("qq_delivery_context", "_memory_qq_ref", "reply_delivery", "group_id", "user_qq"):
            payload.pop(key, None)
        payload["client_mode"] = "desktop_pet"
        payload["channel"] = "desktop"
        payload["memory_idempotency_key"] = "session-inbox:" + str(item.item_id)

        policy = getattr(engine, "owner_private_policy", None)
        coordinates = (
            policy.resolve(payload, character=character).memory_identity
            if policy is not None
            else (profile, session)
        )

        # Mark wake observed as soon as execution starts.
        if wake_id:
            now = _epoch_ms()
            with self._service.store.write() as conn:
                observed = conn.execute(
                    "UPDATE room_wakes SET state = 'observed', job_or_item_id = ?, updated_at = ? "
                    "WHERE intent_id = ? AND state IN ('pending','claimed','admitted','observed') "
                    "AND (job_or_item_id IS NULL OR job_or_item_id=?)",
                    (item.item_id, now, wake_id, item.item_id),
                )
                if not observed.rowcount:
                    return  # Already settled/withdrawn: do not replay the turn.

        # Desktop-only optional reaction mirror (NEVER touches QQ senders!).
        # Never bind mirror.enqueue to DesktopTurnEventRelay.deliver so a disconnected desktop
        # pet progress stream can never abort a room wake turn; mirror non-empty final speech only.
        workbench = getattr(engine, "desktop_workbench", None)
        mirror = (
            DesktopEventMirror(
                workbench.desktop_event_delivery,
                available=workbench.desktop_event_available,
            )
            if workbench is not None and getattr(workbench, "desktop_event_delivery", None) is not None
            else None
        )
        relay = DesktopTurnEventRelay(payload, None)

        coordinator = self._turn_coordinator or getattr(engine, "turn_coordinator", None)
        outcome = "failed"
        reason = ''
        is_post = payload['_room_wake']['event_kind'] == 'message'
        try:
            async with coordinator.hold(
                *coordinates,
                actor_id=f"desktop:{profile}",
                channel="desktop_pet",
                memory_domain=character,
                only_if_idle=is_post,
            ) as token:
                if is_post and await asyncio.to_thread(self._session_inbox_store.auto_wake_stopped, item):
                    outcome, reason = 'stopped', 'target_stopped'
                    return
                with queue.active_turn(items, token):
                    await queue.begin_processing(items)
                    payload["_turn_control_id"] = token
                    if workbench is not None:
                        display_scope = workbench.scope(payload)  # physical desk, not the shared MemCore alias
                        workbench.history_boundary(display_scope, "")
                    # Construct only inside the registered WAKE_SOURCE queue runner,
                    # never from a public request's event fields or _room_wake JSON.
                    payload["_room_wake_route"] = RoomWakeRoute(str(body["room_id"]), wake_id, token)
                    async with relay:
                        with coordinator.execution_scope(token, cancelled=lambda: False):
                            frame = await process_background_desktop_turn(engine, payload, relay)
                        stopped = isinstance(frame, dict) and frame.get("status") == "stopped"
                        failed = not isinstance(frame, dict) or bool(frame.get("_transient_final_failure"))
                        if not stopped and not failed:
                            speech = room_wake_final_text(frame)
                            if speech and workbench is not None:
                                try:
                                    workbench.record_room_wake_final(display_scope, "", item.item_id, speech,
                                        source_id=frame.get('_workbench_final_source'))
                                except Exception:
                                    # Display failure is observable but must never rerun an executed model/tool turn.
                                    logger.exception("desktop room wake final could not be stored: %s", wake_id)
                            if speech and mirror is not None and mirror.enabled:
                                try:
                                    mirror.enqueue(relay.final_presentation(desktop_frame_presentation(frame)))
                                except Exception:
                                    logger.warning("desktop room wake final mirror failed: %s", wake_id, exc_info=True)
                            relay.closed = True
                            outcome = "succeeded"
                        elif stopped:
                            relay.closed = True
                            outcome = "stopped"
                        else:
                            relay.closed = True
                            outcome = "failed"
        except TurnAlreadyOccupied:
            outcome, reason = 'stopped', 'target_busy'
        except asyncio.CancelledError:
            outcome = "stopped"
            raise
        finally:
            if wake_id:
                self._settle_wake_by_id(wake_id, outcome=outcome, reason_override=reason)

    def _run_role_wake_error(self, _key: str, items: list[Any], exc: BaseException) -> None:
        item = items[0] if items else None
        wake_id = str((getattr(item, "payload", None) or {}).get("wake_id") or "")
        if wake_id:
            outcome = "stopped" if isinstance(exc, asyncio.CancelledError) else "failed"
            self._settle_wake_by_id(wake_id, outcome=outcome)

    def _settle_wake_by_id(self, wake_id: str, *, outcome: str, reason_override: str = "") -> None:
        now = _epoch_ms()
        with self._service.store.write() as conn:
            row = conn.execute(
                "SELECT intent_id, state, posted FROM room_wakes WHERE intent_id = ?",
                (wake_id,),
            ).fetchone()
            if row is None or row["state"] not in {"claimed", "admitted", "observed"}:
                return
            self._settle_in_tx(
                conn,
                intent_id=wake_id,
                posted=bool(row["posted"]),
                outcome=outcome,
                now_ms=now,
                reason_override=reason_override,
            )
        self.nudge()

    def on_subagent_job_terminal(self, job: HostJob) -> None:
        """Settle any room wakes bound to a terminal subagent job and advance serial chains."""
        if job is None or job.status not in JOB_TERMINAL_STATUSES:
            return
        now = _epoch_ms()
        outcome = (
            "succeeded" if job.status == "succeeded"
            else ("stopped" if job.status == "cancelled" else "failed")
        )
        settled_any = False
        with self._service.store.write() as conn:
            rows = conn.execute(
                "SELECT intent_id, posted FROM room_wakes "
                "WHERE job_or_item_id = ? AND state IN ('admitted', 'observed')",
                (job.job_id,),
            ).fetchall()
            for row in rows:
                self._settle_in_tx(
                    conn,
                    intent_id=str(row["intent_id"]),
                    posted=bool(row["posted"]),
                    outcome=outcome,
                    now_ms=now,
                )
                settled_any = True
        if settled_any:
            self.nudge()
