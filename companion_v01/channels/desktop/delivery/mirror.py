"""Best-effort, ordered, circuit-breaking desktop event mirroring and presentation."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

logger = logging.getLogger("akane.think")

DESKTOP_AGENT_EVENT_PRESENTATION_FIELDS = (
    "trace_id",
    "status",
    "emotion",
    "speech",
    "speech_segments",
    "speech_protocol",
    "utterances",
    "activity",
    "care_state",
    "character",
    "choices",
    "tool_events",
    "client_mode",
    "client",
)


def desktop_tool_completion_frame(frame: dict[str, Any]) -> dict[str, Any]:
    """Keep completed tool deliveries renderable without creating a reply cue."""
    if not frame.get("_deliberate_silence"):
        return frame
    if not any(
        event.get("type") in {"file_ready", "generated_file_ready"} and event.get("send_to_user")
        for event in frame.get("tool_events", ())
        if isinstance(event, dict)
    ):
        return frame
    # The desktop's legacy silence flag skips its entire render function.
    # File-only completion needs that existing function, but no reply effects.
    return {
        key: value
        for key, value in frame.items()
        if key not in {"_deliberate_silence", "emotion", "activity"}
    }


def desktop_frame_presentation(frame: dict[str, Any]) -> dict[str, Any]:
    """Project only public desktop presentation fields, excluding internals."""
    frame = desktop_tool_completion_frame(frame)
    return {
        key: frame[key]
        for key in DESKTOP_AGENT_EVENT_PRESENTATION_FIELDS
        if key in frame
    }


class DesktopEventMirror:
    """Secondary non-blocking, ordered desktop pet event mirror with circuit breaker.

    Primary callers (such as workbench SQLite persistence) call ``enqueue`` synchronously
    without ever waiting on desktop UI ACKs or seeing transport errors. If the desktop
    pet is offline at turn start, returns ``ok != True``, or raises/times out, the mirror
    trips its circuit breaker and drops all remaining frames for this turn so the desktop
    pet never receives out-of-order stream sequences.
    """

    def __init__(
        self,
        deliver: Callable[[dict[str, Any]], Any] | None,
        *,
        available: Callable[[], bool] | None = None,
    ) -> None:
        self._deliver = deliver
        self._queue: asyncio.Queue[dict[str, Any] | None] | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self.degraded = False
        if deliver is None:
            self._enabled = False
            self.degraded = True
            return
        if available is not None:
            try:
                is_available = bool(available())
            except Exception:
                is_available = False
            if not is_available:
                self._enabled = False
                self.degraded = True
                return
        self._enabled = True

    @property
    def enabled(self) -> bool:
        return self._enabled and not self.degraded and not self._closed

    def enqueue(self, envelope: dict[str, Any]) -> None:
        """Schedule one frame in order without blocking or raising."""
        if not self.enabled:
            return
        try:
            if self._queue is None:
                asyncio.get_running_loop()
                self._queue = asyncio.Queue()
                self._task = asyncio.create_task(self._drain())
            self._queue.put_nowait(envelope)
        except Exception:
            self.degraded = True

    async def _drain(self) -> None:
        assert self._queue is not None and self._deliver is not None
        while not self.degraded:
            item = await self._queue.get()
            if item is None:
                return
            try:
                result = self._deliver(item)
                if hasattr(result, "__await__"):
                    result = await result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.degraded = True
                logger.warning("desktop mirror delivery degraded: %s", type(exc).__name__)
                return
            if not isinstance(result, dict) or result.get("ok") is not True:
                self.degraded = True
                return

    async def close(self, *, timeout: float = 1.5) -> None:
        """Allow queued terminal frames a brief flush window, then cancel cleanly."""
        if self._closed:
            return
        self._closed = True
        task = self._task
        if task is None:
            return
        if not task.done():
            if not self.degraded and self._queue is not None:
                try:
                    self._queue.put_nowait(None)
                except Exception:
                    self.degraded = True
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
                    return
                except (asyncio.TimeoutError, Exception):
                    self.degraded = True
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        else:
            try:
                task.exception()
            except (asyncio.CancelledError, Exception):
                pass
