"""Cancellable deadlines on the original host asyncio loop, never a work queue."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

logger = logging.getLogger(__name__)


@dataclass(eq=False)
class DueHandle:
    key: str
    due_at: float
    callback: Callable[[], None]
    cancelled: bool = False
    timer: asyncio.TimerHandle | None = None


class HostLoopDuePort:
    """Only wake owners; the original Store/namespace still decides admission.

    All deadlines are wall-clock facts. call_later is an optimization: the wall
    clock is rechecked on firing (including backward clock adjustments). No
    provider, callback, lock or TimerHandle is persisted.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.RLock()
        self._handles: dict[str, DueHandle] = {}
        self._closed = False

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("host_due_port_closed")
            if self._loop is not None and self._loop is not loop:
                raise RuntimeError("host_due_loop_already_bound")
            self._loop = loop
            pending = list(self._handles.values())
        for handle in pending:
            loop.call_soon_threadsafe(self._arm, handle)

    def schedule_due(self, *, key: str, due_at: float, callback: Callable[[], None]) -> DueHandle:
        handle = DueHandle(str(key), float(due_at), callback)
        with self._lock:
            if self._closed:
                raise RuntimeError("host_due_port_closed")
            previous = self._handles.get(handle.key)
            if previous is not None:
                self.cancel_due(previous)
            self._handles[handle.key] = handle
            loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._arm, handle)
        return handle

    def cancel_due(self, handle: DueHandle) -> None:
        with self._lock:
            handle.cancelled = True
            if self._handles.get(handle.key) is handle:
                self._handles.pop(handle.key, None)
            loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._cancel_timer, handle)

    @staticmethod
    def _cancel_timer(handle: DueHandle) -> None:
        if handle.timer is not None:
            handle.timer.cancel()
            handle.timer = None

    def _arm(self, handle: DueHandle) -> None:
        with self._lock:
            if self._closed or handle.cancelled or self._handles.get(handle.key) is not handle:
                return
            self._cancel_timer(handle)
            # Short wall-clock rechecks also notice forward adjustments without
            # holding a lane or creating a second maintenance worker.
            delay = min(30.0, max(0.0, handle.due_at - self._clock()))
            handle.timer = self._loop.call_later(delay, self._fire, handle)

    def _fire(self, handle: DueHandle) -> None:
        with self._lock:
            if self._closed or handle.cancelled or self._handles.get(handle.key) is not handle:
                return
            if self._clock() < handle.due_at:
                self._arm(handle)
                return
            self._handles.pop(handle.key, None)
        try:
            handle.callback()
        except Exception:
            logger.exception("host due owner callback failed")

    def close(self) -> None:
        with self._lock:
            self._closed = True
            handles = list(self._handles.values())
        for handle in handles:
            self.cancel_due(handle)
