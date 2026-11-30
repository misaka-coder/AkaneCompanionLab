"""Request-local display facts; never mutate prompts or provider continuation."""
import time
import uuid

from ...jobs.observations import current_observer, observe


def request_usage(runtime, usage):
    """Read normalized provider usage, preserving unknown versus reported zero."""
    def get(value, key):
        return value.get(key) if isinstance(value, dict) else getattr(value, key, None)

    def number(*values):
        for value in values:
            if value is None or isinstance(value, bool):
                continue
            try:
                parsed = int(value)
                if parsed >= 0:
                    return parsed
            except (TypeError, ValueError, OverflowError):
                pass
        return None

    input_tokens = number(get(usage, "prompt_tokens"), get(usage, "input_tokens"))
    cached = number(get(usage, "cache_read_input_tokens"), get(usage, "prompt_cache_hit_tokens"),
        get(get(usage, "input_tokens_details"), "cached_tokens"),
        get(get(usage, "prompt_tokens_details"), "cached_tokens"))
    if not runtime._cache_read_reported(usage) or input_tokens is None or cached is None or cached > input_tokens:
        cached = None
    return {"input_tokens": input_tokens,
        "output_tokens": number(get(usage, "completion_tokens"), get(usage, "output_tokens")),
        "cached_tokens": cached,
        "reasoning_tokens": number(get(get(usage, "completion_tokens_details"), "reasoning_tokens"),
            get(get(usage, "output_tokens_details"), "reasoning_tokens"))}


class ProviderCallObservation:
    """Coalesce visible deltas; source IDs identify actual provider attempts."""
    def __init__(self):
        self.enabled = current_observer() is not None
        self.request_id = uuid.uuid4().hex if self.enabled else ""
        self.started = None
        self.first = {"response": None, "reasoning": None, "text": None}
        self.buffers = {"text": "", "reasoning": ""}
        self.last_flush = {"text": 0.0, "reasoning": 0.0}
        self.finished = False
        self.delta_publish_ns = 0

    def start(self, model, *, streaming):
        if not self.enabled:
            return
        self.started = time.perf_counter()
        observe("model_start", {"request_id": self.request_id, "model": model, "streaming": streaming})

    def chunk(self):
        if self.enabled and self.first["response"] is None:
            self.first["response"] = time.perf_counter()

    def delta(self, kind, value):
        if not self.enabled or not value:
            return
        now = time.perf_counter()
        if self.first[kind] is None:
            self.first[kind] = now
        self.buffers[kind] += value
        if now - self.last_flush[kind] >= .1 or len(self.buffers[kind]) >= 1000:
            self.flush(kind)

    def flush(self, kind):
        body, self.buffers[kind] = self.buffers[kind], ""
        for offset in range(0, len(body), 1000):
            text = body[offset:offset + 1000]
            start = time.perf_counter_ns()
            observe("model_delta", {"request_id": self.request_id, "kind": kind, "text": text}, text)
            self.delta_publish_ns += time.perf_counter_ns() - start
        self.last_flush[kind] = time.perf_counter()

    def finish(self, *, usage, status, failure_kind=None, stream_timing=None):
        if not self.enabled or self.started is None or self.finished:
            return
        self.finished = True
        for kind in self.buffers:
            self.flush(kind)
        def elapsed(value):
            return round((value - self.started) * 1000, 1) if value is not None else None
        observe("model_end", {"request_id": self.request_id, "status": status, "usage": usage,
            **({"failure_kind": failure_kind} if failure_kind else {}),
            **({"stream_timing": stream_timing.summary(self.delta_publish_ns)} if stream_timing else {}),
            "elapsed_ms": elapsed(time.perf_counter()),
            **{f"first_{key}_ms": elapsed(value) for key, value in self.first.items()}})
