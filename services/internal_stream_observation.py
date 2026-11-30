"""Opt-in metadata for internal maintenance streams; never retains wire content.

No executor or retry policy lives here. A context is copied into the existing
model-request worker. Ordinary chat has no observer and keeps its usual path.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import time
from typing import Callable

import httpx


@dataclass
class InternalStreamObservation:
    protocol: str
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    started_at: float | None = None
    first_protocol_at: float | None = None
    last_protocol_at: float | None = None
    first_body_at: float | None = None
    last_body_at: float | None = None
    protocol_events: int = 0
    reasoning_events: int = 0
    heartbeat_events: int = 0
    body_events: int = 0
    terminal: bool = False
    raw_observed: bool = False
    closed: bool = False
    tool_started: bool = False

    def begin(self):
        self.started_at = self.clock()
        # A lower cache-hint compatibility send creates another ProviderAttempt
        # inside the same collection. Keep counters, not an earlier response's
        # phase/terminal/close evidence, when observing the new actual send.
        self.first_protocol_at = self.last_protocol_at = None
        self.first_body_at = self.last_body_at = None
        self.terminal = self.raw_observed = self.closed = self.tool_started = False

    def event(self, kind: str):
        now = self.clock()
        if kind in {"protocol", "headers", "reasoning", "heartbeat"}:
            self.protocol_events += 1
            if self.first_protocol_at is None:
                self.first_protocol_at = now
            self.last_protocol_at = now
        if kind == "reasoning":
            self.reasoning_events += 1
        elif kind == "heartbeat":
            self.heartbeat_events += 1
        elif kind == "body":
            self.body_events += 1
            if self.first_body_at is None:
                self.first_body_at = now
            self.last_body_at = now
        elif kind == "terminal":
            self.terminal = True
        elif kind == "closed":
            self.closed = True
        elif kind == "tool":
            self.tool_started = True
            raise ValueError("memcore_prefix_unexpected_tool_call")

    def snapshot(self) -> dict:
        def elapsed(at):
            return max(0.0, at - self.started_at) if at is not None and self.started_at is not None else None
        return {"protocol_events": self.protocol_events, "reasoning_events": self.reasoning_events,
                "heartbeat_events": self.heartbeat_events, "body_events": self.body_events,
                "first_protocol_elapsed_s": elapsed(self.first_protocol_at),
                "last_protocol_elapsed_s": elapsed(self.last_protocol_at),
                "first_body_elapsed_s": elapsed(self.first_body_at),
                "last_body_elapsed_s": elapsed(self.last_body_at),
                "terminal": self.terminal, "closed": self.closed}


_OBSERVER: ContextVar[InternalStreamObservation | None] = ContextVar("internal_stream_observer", default=None)


def current_internal_stream():
    return _OBSERVER.get()


def internal_stream_event(kind: str):
    observer = current_internal_stream()
    if observer is not None:
        observer.event(kind)


@contextmanager
def internal_stream_scope(observer: InternalStreamObservation):
    token = _OBSERVER.set(observer)
    try:
        yield observer
    finally:
        _OBSERVER.reset(token)


class _ObservedHTTPBytes(httpx.SyncByteStream):
    def __init__(self, stream, observer):
        self.stream, self.observer = stream, observer
        # Only short SSE control lines are inspected. Never buffer event JSON.
        self.line = bytearray()
        self.overflow = False

    def __iter__(self):
        for data in self.stream:
            self.observer.event("protocol")
            yield data

    def observe_decoded(self, data):
        # HTTPX owns Content-Encoding decoding. Inspect the bytes delivered to
        # the SDK, since compressed wire bytes cannot contain SSE control lines.
        for byte in data:
            if byte == 10:
                line = bytes(self.line).strip()
                if not self.overflow:
                    if line.startswith(b":"):
                        self.observer.event("heartbeat")
                    elif line == b"data: [DONE]" and self.observer.protocol == "openai":
                        self.observer.event("terminal")
                self.line.clear()
                self.overflow = False
            elif len(self.line) < 80:
                self.line.append(byte)
            else:
                self.overflow = True

    def close(self):
        try:
            self.stream.close()
        finally:
            self.observer.event("closed")


def observe_httpx_response(response: httpx.Response):
    """HTTPX response hook for SDK clients. No observation outside our scope."""
    observer = current_internal_stream()
    if observer is not None:
        observer.raw_observed = True
        observer.event("headers")
        observed = _ObservedHTTPBytes(response.stream, observer)
        response.stream = observed
        iter_bytes = response.iter_bytes

        def observed_iter_bytes(chunk_size=None):
            for data in iter_bytes(chunk_size=chunk_size):
                observed.observe_decoded(data)
                yield data

        response.iter_bytes = observed_iter_bytes
