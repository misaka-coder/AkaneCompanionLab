"""Cross-channel coordination for one in-flight conversational turn.

Execution stays owned by the host/engine.  This module only decides whether a
new user input starts a turn, steers the current turn at its next safe model
boundary, waits behind another actor, or requests an honest stop.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable

from .cancellation import cancellation_scope


def _identity_key(profile_user_id: Any, session_id: Any) -> str:
    return f"{str(profile_user_id or '').strip()}\0{str(session_id or '').strip()}"


def may_control_actor_task(task_actor_id: str, actor_id: str, *, operator: bool = False) -> bool:
    """The original sender or a verified host operator may steer/control a task."""
    return task_actor_id == actor_id or operator


@dataclass(frozen=True, slots=True)
class SteeringInput:
    source_id: str
    content: str
    timestamp: int
    actor_id: str
    actor_display_name: str = ""
    channel: str = ""
    native_user_images: tuple[dict[str, Any], ...] = ()
    receipt_item_id: str = ""
    receipt_claim_token: str = ""
    current_attachment_ids: tuple[str, ...] | None = None


@dataclass(slots=True)
class _ActiveTurn:
    token: str
    actor_id: str
    channel: str
    turn_kind: str = ""
    memory_domain: str | None = None
    pending: list[SteeringInput] = field(default_factory=list)
    stop_requested: bool = False
    stop_reason: str = ""
    phase: str = "running"
    scope_check: Callable[[], bool] | None = None
    accepts_steering: bool = True
    tools_started: bool = False
    paused: bool = False
    activation_epoch: int = 0


class TurnAlreadyOccupied(RuntimeError):
    """An optional idle-only turn lost its race to a real caller."""


class TurnCoordinator:
    """One runtime-wide registry shared by desktop, QQ, and the engine.

    The async lock preserves FIFO for independent turns.  The thread lock
    protects the active-turn mailbox because the engine polls it from a worker
    thread while HTTP/QQ handlers submit input from the event-loop thread.
    """

    def __init__(self) -> None:
        self._state_lock = threading.RLock()
        self._active: dict[str, _ActiveTurn] = {}
        self._async_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._stop_epochs: dict[str, int] = {}
        self._stop_actors: dict[str, str] = {}
        self._stop_listeners: list[Callable[..., Any]] = []
        self._activation_listeners: list[Callable[..., Any]] = []
        self._before_turn_listeners: list[Callable[..., Any]] = []
        self._after_turn_listeners: list[Callable[..., Any]] = []
        self._input_release_listeners: list[Callable[..., Any]] = []
        self._restart_paused = False
        self._control_changed = threading.Condition(self._state_lock)

    def control_token(self, token, action):
        """Pause/resume at common request/tool boundaries; stop uses revocation."""
        if action in {"stop", "cancel"}:
            return {"ok": self.request_stop_token(token), "status": "stopping"}
        if action not in {"pause", "resume"}:
            return {"ok": False, "reason": "unsupported_turn_control"}
        with self._control_changed:
            active = next((item for item in self._active.values() if item.token == token), None)
            if active is None or active.phase != "running":
                return {"ok": False, "reason": "task_not_running"}
            active.paused = action == "pause"
            if active.paused:
                key = next(key for key, item in self._active.items() if item is active)
                self._notify_activation(key, active)
            self._control_changed.notify_all()
            return {"ok": True, "status": "paused" if active.paused else "running"}

    def wait_for_resume(self, token):
        """No new request or tool batch starts during a pause."""
        while not self.stop_requested(token):
            with self._control_changed:
                active = next((item for item in self._active.values() if item.token == token), None)
                if active is None or not active.paused:
                    return True
                self._control_changed.wait(timeout=0.2)
        return False

    def wait_for_control_change(self, timeout):
        """Retry waits observe controls without consuming the loop-owned mailbox."""
        with self._control_changed:
            self._control_changed.wait(timeout=timeout)

    def is_paused(self, token):
        with self._state_lock:
            return any(item.token == token and item.paused for item in self._active.values())

    def pause_if_idle_for_restart(self) -> bool:
        """Fence new turns only when both active and waiting turns have settled."""
        with self._state_lock:
            if self._async_locks or self._active:
                return False
            self._restart_paused = True
            return True

    def resume_after_restart_check(self) -> None:
        with self._state_lock:
            self._restart_paused = False

    def bind_before_turn_listener(self, listener):
        """Host maintenance runs inside the same boundary, before context is read."""
        with self._state_lock:
            if listener not in self._before_turn_listeners:
                self._before_turn_listeners.append(listener)

    def bind_stop_listener(self, listener):
        with self._state_lock:
            if listener not in self._stop_listeners:
                self._stop_listeners.append(listener)

    def bind_after_turn_listener(self, listener):
        """Observe release after active state and the original lock are retired."""
        with self._state_lock:
            if listener not in self._after_turn_listeners:
                self._after_turn_listeners.append(listener)

    def bind_input_release_listener(self, listener):
        """Return admitted inputs that outlived the last model request."""
        with self._state_lock:
            if listener not in self._input_release_listeners:
                self._input_release_listeners.append(listener)

    def bind_activation_listener(self, listener):
        """Pause/stop fencing without cancelling already-running tool Jobs."""
        with self._state_lock:
            if listener not in self._activation_listeners:
                self._activation_listeners.append(listener)

    def stop_requested(self, token):
        self._refresh_scope(token)
        with self._state_lock:
            return any(item.token == token and item.stop_requested for item in self._active.values())

    def _refresh_scope(self, token):
        # Store reads may acquire their own locks; do not call them under the
        # coordinator lock. Recheck exact turn ownership after the read.
        with self._state_lock:
            active = next((item for item in self._active.values() if item.token == token), None)
            check = active.scope_check if active is not None else None
        if check is None or not check():
            return
        with self._state_lock:
            key = next((key for key, item in self._active.items() if item is active), None)
            if key is None or active.scope_check is not check:
                return
            active.stop_requested = True
            active.stop_reason = "execution_scope_cancelled"
            self._notify_stop(key, active)
            # Keep the check if notification fails, so child revocation retries.
            active.scope_check = None

    @contextmanager
    def execution_scope(self, token, *, cancelled):
        with self._state_lock:
            active = next((item for item in self._active.values() if item.token == token), None)
            if active is None or active.scope_check is not None:
                raise ValueError("turn_execution_scope_unavailable")
            active.scope_check = cancelled
        try:
            with cancellation_scope(lambda: self.stop_requested(token)):
                yield
        finally:
            with self._state_lock:
                if active.scope_check is cancelled:
                    active.scope_check = None

    def _notify_activation(self, key, active):
        profile, session = key.split("\0", 1)
        self._stop_epochs[key] = self._stop_epochs.get(key, 0) + 1
        self._stop_actors[key] = active.actor_id
        for listener in self._activation_listeners:
            try:
                listener(profile_user_id=profile, session_id=session, turn_token=active.token)
            except Exception:
                logging.getLogger("akane.turn_coordinator").exception("activation observer failed")

    def _notify_stop(self, key, active):
        self._notify_activation(key, active)
        profile, session = key.split("\0", 1)
        for listener in self._stop_listeners:
            listener(profile_user_id=profile, session_id=session, turn_token=active.token)

    def stop_actor(self, profile_user_id, session_id):
        with self._state_lock:
            return self._stop_actors.get(_identity_key(profile_user_id, session_id), "")

    def activation_allowed(self, token, *, actor_id=None):
        with self._state_lock:
            found = next(((key, item) for key, item in self._active.items() if item.token == token), None)
            return bool(found and found[1].phase == "running" and not found[1].paused
                and not found[1].stop_requested and found[1].activation_epoch == self._stop_epochs.get(found[0], 0)
                and (actor_id is None or found[1].actor_id == actor_id))

    def stop_epoch(self, profile_user_id, session_id):
        with self._state_lock:
            return self._stop_epochs.get(_identity_key(profile_user_id, session_id), 0)

    def active_token(self, profile_user_id, session_id):
        with self._state_lock:
            active = self._active.get(_identity_key(profile_user_id, session_id))
            return active.token if active else ""

    def request_stop_token(self, token):
        """Withdraw one owned request without accidentally stopping its successor."""
        with self._state_lock:
            active = next((item for item in self._active.values() if item.token == token), None)
            if active is None:
                return False
            if active.phase != "running":
                key = next(key for key, item in self._active.items() if item is active)
                self._notify_activation(key, active)
                return False
            active.stop_requested = True
            active.stop_reason = "agent_turn_cancel_requested"
            self._control_changed.notify_all()
            key = next(key for key, item in self._active.items() if item is active)
            self._notify_stop(key, active)
            return True

    def is_busy(self, profile_user_id: Any, session_id: Any) -> bool:
        key = _identity_key(profile_user_id, session_id)
        with self._state_lock:
            return key in self._active

    def idle_admission_reason(self, profile_user_id, session_id) -> str:
        """Sample direct turns inside the inbox admission transaction. Never invert
        the stop-listener lock order (coordinator -> database); contention skips."""
        if not self._state_lock.acquire(blocking=False):
            return 'control_state_unavailable'
        try:
            key = _identity_key(profile_user_id, session_id)
            active = self._active.get(key)
            if active and (active.paused or active.stop_requested):
                return 'target_stopped'
            return 'target_busy' if self._restart_paused or key in self._async_locks else ''
        finally:
            self._state_lock.release()

    def mark_tool_activity(self, token: Any) -> bool:
        """Keep a turn steerable between tool batches until finalization."""
        normalized = str(token or "").strip()
        with self._state_lock:
            active = next((item for item in self._active.values() if item.token == normalized), None)
            if active is None or active.phase != "running":
                return False
            active.tools_started = True
            return True

    def offer_steer(
        self,
        *,
        profile_user_id: Any,
        session_id: Any,
        actor_id: Any,
        content: Any,
        timestamp: int | None = None,
        actor_display_name: Any = "",
        channel: Any = "",
        native_user_images: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
        source_id: Any = "",
        receipt_item_id: Any = "",
        receipt_claim_token: Any = "",
        current_attachment_ids: list[str] | None = None,
        memory_domain: Any = None,
        allow_other_actor: bool = False,
        require_tool_activity: bool = False,
    ) -> dict[str, Any]:
        text = str(content or "").strip()
        actor = str(actor_id or "").strip()
        if not text or not actor:
            return {"ok": False, "status": "invalid", "reason": "actor_and_content_required"}
        key = _identity_key(profile_user_id, session_id)
        with self._state_lock:
            active = self._active.get(key)
            if active is None:
                return {"ok": False, "status": "idle", "reason": "no_active_turn"}
            if active.phase != "running":
                return {"ok": False, "status": "finalizing", "reason": "active_turn_finalizing"}
            if not active.accepts_steering:
                return {"ok": False, "status": "busy_maintenance", "reason": "active_work_has_no_model_consumer"}
            if channel and active.channel and str(channel).strip() != active.channel:
                return {"ok": False, "status": "busy_other_channel", "reason": "reply_channel_mismatch"}
            if (memory_domain is not None and active.memory_domain is not None
                    and str(memory_domain).strip() != active.memory_domain):
                return {"ok": False, "status": "busy_other_scope", "reason": "memory_domain_mismatch"}
            if active.turn_kind in {"qq_attention", "plugin_event"}:
                # Ambient attention and plugin events are host-initiated work,
                # not work owned by the passive message's sender. A real
                # addressed message must therefore become the next ordinary
                # turn rather than disappearing into the optional turn's steer
                # mailbox. Ask the engine to finish at its next safe boundary
                # while the QQ route queues the addressed message behind it.
                if not active.stop_requested:
                    active.stop_requested = True
                    active.stop_reason = "addressed_input_preempts_optional_turn"
                return {
                    "ok": False,
                    "status": "preempting_optional_turn",
                    "reason": "addressed_input_preempts_optional_turn",
                    "turn_token": active.token,
                }
            # Only a trusted host caller can grant operator steering. Keep the
            # real sender on the input and the original task owner unchanged.
            if not may_control_actor_task(active.actor_id, actor, operator=allow_other_actor):
                return {"ok": False, "status": "busy_other_actor", "reason": "actor_mismatch"}
            if require_tool_activity and not active.tools_started:
                return {"ok": False, "status": "busy_chat", "reason": "ordinary_chat_requires_separate_turn"}
            safe_images = tuple(
                dict(raw)
                for raw in list(native_user_images or [])[:5]
                if isinstance(raw, dict) and str(raw.get("data_url") or "").startswith("data:image/")
            )
            item = SteeringInput(
                source_id=str(source_id or "").strip() or f"steer_{uuid.uuid4().hex}",
                content=text,
                timestamp=int(timestamp or time.time()),
                actor_id=actor,
                actor_display_name=str(actor_display_name or "").strip(),
                channel=str(channel or "").strip(),
                native_user_images=safe_images,
                receipt_item_id=str(receipt_item_id or "").strip(),
                receipt_claim_token=str(receipt_claim_token or "").strip(),
                current_attachment_ids=tuple(dict.fromkeys(
                    value.strip() for value in current_attachment_ids
                    if isinstance(value, str) and value.strip() and len(value) <= 120
                ))[:40] if isinstance(current_attachment_ids, list) else None,
            )
            active.pending.append(item)
            self._control_changed.notify_all()
            return {
                "ok": True,
                "status": "accepted",
                "reason": "steer_queued_for_safe_boundary",
                "turn_token": active.token,
                "source_id": item.source_id,
                "pending_count": len(active.pending),
                "native_image_count": len(safe_images),
            }

    def request_stop(
        self,
        *,
        profile_user_id: Any,
        session_id: Any,
        actor_id: Any,
    ) -> dict[str, Any]:
        key = _identity_key(profile_user_id, session_id)
        actor = str(actor_id or "").strip()
        with self._state_lock:
            active = self._active.get(key)
            if active is None:
                if actor:
                    self._notify_activation(key, _ActiveTurn(token="", actor_id=actor, channel=""))
                return {"ok": False, "status": "idle", "reason": "no_active_turn"}
            if actor and active.actor_id != actor:
                return {"ok": False, "status": "busy_other_actor", "reason": "actor_mismatch"}
            if active.phase != "running":
                self._notify_activation(key, active)
                return {"ok": False, "status": "finalizing", "reason": "active_turn_finalizing"}
            active.stop_requested = True
            active.stop_reason = "user_stopped"
            self._control_changed.notify_all()
            self._notify_stop(key, active)
            return {
                "ok": True,
                "status": "requested",
                "reason": "stop_requested_at_safe_boundary",
                "turn_token": active.token,
            }

    def has_pending_controls(self, token: Any) -> bool:
        """Wake a work wait without consuming the next boundary's controls."""
        with self._state_lock:
            return any(item.token == str(token or "") and (item.pending or item.stop_requested)
                       for item in self._active.values())

    def drain(self, token: Any, *, include_steers: bool = True) -> dict[str, Any]:
        normalized = str(token or "").strip()
        self._refresh_scope(normalized)
        with self._state_lock:
            active = next((item for item in self._active.values() if item.token == normalized), None)
            if active is None:
                return {"ok": False, "status": "stale", "stop_requested": False, "steers": []}
            pending = list(active.pending) if include_steers else []
            if include_steers:
                active.pending.clear()
            return {
                "ok": True,
                "status": "stop_requested" if active.stop_requested else "running",
                "stop_requested": bool(active.stop_requested),
                "stop_reason": active.stop_reason,
                "steers": pending,
            }

    def begin_finalization(self, token: Any, *, include_steers: bool = True) -> dict[str, Any]:
        normalized = str(token or "").strip()
        self._refresh_scope(normalized)
        with self._state_lock:
            active = next((item for item in self._active.values() if item.token == normalized), None)
            if active is None:
                return {"ok": False, "status": "stale", "stop_requested": False, "steers": []}
            if (include_steers and active.pending) or active.stop_requested:
                pending = list(active.pending) if include_steers else []
                if include_steers:
                    active.pending.clear()
                return {
                    "ok": True,
                    "status": "stop_requested" if active.stop_requested else "steer_pending",
                    "stop_requested": bool(active.stop_requested),
                    "stop_reason": active.stop_reason,
                    "steers": pending,
                }
            active.phase = "finalizing"
            return {"ok": True, "status": "finalizing", "stop_requested": False, "steers": []}

    @asynccontextmanager
    async def hold(
        self,
        profile_user_id: Any,
        session_id: Any,
        *,
        actor_id: Any = "",
        channel: Any = "",
        turn_kind: Any = "",
        memory_domain: Any = None,
        accepts_steering: bool = True,
        only_if_idle: bool = False,
    ):
        key = _identity_key(profile_user_id, session_id)
        with self._state_lock:
            if self._restart_paused:
                raise RuntimeError("backend_restart_pending")
            entry = self._async_locks.get(key)
            if only_if_idle and entry is not None:
                raise TurnAlreadyOccupied('target_busy')
            lock = entry[0] if entry is not None else asyncio.Lock()
            self._async_locks[key] = (lock, (entry[1] if entry is not None else 0) + 1)
        token = ""
        try:
            async with lock:
                with self._state_lock:
                    listeners = tuple(self._before_turn_listeners)
                profile, session = key.split("\0", 1)
                for listener in listeners:
                    await listener(profile_user_id=profile, session_id=session, turn_kind=str(turn_kind or ""))
                token = f"turnctl_{uuid.uuid4().hex}"
                with self._state_lock:
                    self._active[key] = _ActiveTurn(
                        token=token,
                        actor_id=str(actor_id or "").strip(),
                        channel=str(channel or "").strip(),
                        turn_kind=str(turn_kind or "").strip(),
                        memory_domain=None if memory_domain is None else str(memory_domain).strip(),
                        accepts_steering=accepts_steering,
                        activation_epoch=self._stop_epochs.get(key, 0),
                    )
                yield token
        finally:
            with self._state_lock:
                active = self._active.get(key)
                pending = []
                if token and active is not None and active.token == token:
                    pending = list(active.pending)
                    self._active.pop(key, None)
                current = self._async_locks.get(key)
                if current is not None and current[0] is lock:
                    remaining = current[1] - 1
                    if remaining <= 0:
                        self._async_locks.pop(key, None)
                    else:
                        self._async_locks[key] = (lock, remaining)
                listeners = tuple(self._after_turn_listeners) if token else ()
                release_listeners = tuple(self._input_release_listeners) if pending else ()
            interrupted = False
            for listener in release_listeners:
                try:
                    release = asyncio.create_task(listener(turn_token=token, steers=pending))
                    while not release.done():
                        try:
                            await asyncio.shield(release)
                        except asyncio.CancelledError:
                            interrupted = True
                    release.result()
                except Exception:
                    logging.getLogger("akane.turn_coordinator").exception("pending input release failed")
            profile, session = key.split("\0", 1)
            for listener in listeners:
                try:
                    await listener(profile_user_id=profile, session_id=session, turn_token=token,
                        stopped=bool(active and active.stop_requested))
                except Exception:
                    logging.getLogger("akane.turn_coordinator").exception("after-turn observer failed")
            if interrupted:
                raise asyncio.CancelledError


__all__ = ["SteeringInput", "TurnCoordinator"]
