"""Request-local receive timings. The SDK reader can run ahead of the owner."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter_ns

from ..failures import stream_transport_kind


current_stream_timing = ContextVar("chat_stream_timing", default=None)


class StreamTiming:
    def __init__(self):
        self.sdk = None  # Reader publishes immutable (calls, total, maximum) snapshots.
        self.owner_ns = self.local_ns = self.pause_ns = self.chunks = 0
        self.local_since = None

    @contextmanager
    def capture_reader(self):
        # Bind only across create: the cancellable transport copies this context
        # to its reader thread. Never leave an ambient scope across a user yield.
        token = current_stream_timing.set(self)
        try:
            yield
        finally:
            current_stream_timing.reset(token)

    def sdk_next(self, iterator):
        start = perf_counter_ns()
        try:
            return next(iterator)
        except StopIteration:
            raise
        except Exception as exc:
            exc._akane_stream_failure_kind = stream_transport_kind(exc, reading_body=True)
            raise
        finally:
            duration = perf_counter_ns() - start
            calls, total, peak = self.sdk or (0, 0, 0)
            self.sdk = (calls + 1, total + duration, max(peak, duration))

    def stop_local(self):
        if self.local_since is not None:
            self.local_ns += perf_counter_ns() - self.local_since
            self.local_since = None

    def receive(self, response):
        iterator = iter(response)
        while True:
            self.stop_local()
            start = perf_counter_ns()
            try:
                chunk = next(iterator)
            except StopIteration:
                return
            finally:
                end = perf_counter_ns()
                self.owner_ns += end - start
            self.chunks += 1
            self.local_since = end
            yield chunk

    def deliver(self, event):
        self.stop_local()
        start = perf_counter_ns()
        try:
            yield event
        finally:  # Including generator.close() while suspended.
            end = perf_counter_ns()
            self.pause_ns += end - start
            self.local_since = end

    def summary(self, publish_ns):
        def ms(value):
            return round(value / 1_000_000, 1)

        sdk = self.sdk
        return {"chunks": self.chunks, "sdk_next_calls": sdk[0] if sdk else None,
                "sdk_next_ms": ms(sdk[1]) if sdk else None,
                "sdk_next_max_ms": ms(sdk[2]) if sdk else None,
                "owner_next_ms": ms(self.owner_ns), "local_chunk_ms": ms(self.local_ns),
                "consumer_pause_ms": ms(self.pause_ns), "delta_publish_ms": ms(publish_ns)}
