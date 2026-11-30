"""Request-local failure facts, separate from redacted diagnostic wording."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
import json
import math
import re
import time
from typing import Literal

import httpx
import openai
import requests

from services.provider_continuation import ProviderContinuationError

from .redaction import sanitize_error_text

@dataclass(frozen=True)
class ModelFailure:
    """Observed facts only; retry policy remains with the caller."""

    kind: Literal[
        "timeout", "connection", "http_status", "json_decode", "unknown",
        "request_observer_rejected", "native_tools_unsupported", "provider_continuation_invalid",
        "budget_exhausted", "cancelled", "service_cooldown", "route_generation_changed",
    ]
    status_code: int | None = None
    error_code: str | None = None
    retry_after_s: float | None = None
    received_at: float | None = None
    timeout_phase: str | None = None
    response_elapsed_s: float | None = None
    first_output_elapsed_s: float | None = None
    last_progress_elapsed_s: float | None = None
    elapsed_s: float | None = None
    compatibility: Literal["stream_unsupported"] | None = None

    def snapshot(self) -> dict:
        """Only fixed fields populated by the protocol boundary are exported."""
        return asdict(self)


class ModelCallRejected(RuntimeError):
    """An explicit host rejection before a usable model response."""

    def __init__(self, code: Literal["request_observer_rejected", "native_tools_unsupported"], detail: str = ""):
        self.code = code
        super().__init__(code + (":" + detail if detail else ""))


def provider_failure_fact(exc: Exception, *, received_at: float | None = None) -> ModelFailure:
    observed = getattr(exc, "_akane_model_failure", None)
    if isinstance(observed, ModelFailure):
        return observed
    # These imports are local because retry owns the budget and imports facts.
    from .retry import ModelBudgetExceeded
    from .requests.cancellation import ModelRequestCancelled
    if isinstance(exc, ModelRequestCancelled):
        return ModelFailure("cancelled")
    if isinstance(exc, ModelBudgetExceeded):
        return ModelFailure("budget_exhausted", timeout_phase="total")
    if isinstance(exc, ModelCallRejected):
        return ModelFailure(exc.code)
    if isinstance(exc, ProviderContinuationError):
        return ModelFailure("provider_continuation_invalid", error_code=exc.reason)
    status = _explicit_status(exc)
    if status is not None:
        now = time.time() if received_at is None else received_at
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        retry_after = parse_retry_after(headers.get("retry-after") if headers is not None else None, now)
        return ModelFailure("http_status", status, error_code=_safe_error_code(exc),
                            retry_after_s=retry_after, received_at=now,
                            compatibility="stream_unsupported" if explicit_stream_rejection(exc, status) else None)
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, openai.APITimeoutError, requests.Timeout)):
        phase = "connect" if isinstance(exc, (httpx.ConnectTimeout, requests.ConnectTimeout)) else None
        cause = getattr(exc, "__cause__", None)
        if isinstance(cause, httpx.ConnectTimeout):
            phase = "connect"
        return ModelFailure("timeout", timeout_phase=phase)
    if isinstance(exc, requests.ConnectionError):
        # requests.iter_content translates urllib3's typed read timeout into a
        # ConnectionError after headers. Preserve that fact without parsing its
        # message (an actual disconnect remains a connection failure).
        from urllib3.exceptions import ReadTimeoutError
        if any(isinstance(arg, ReadTimeoutError) for arg in exc.args):
            return ModelFailure("timeout")
    if isinstance(exc, (ConnectionError, httpx.NetworkError, openai.APIConnectionError, requests.ConnectionError)):
        return ModelFailure("connection")
    if isinstance(exc, json.JSONDecodeError):
        return ModelFailure("json_decode")
    return ModelFailure("unknown")


def stream_transport_kind(exc: Exception, *, reading_body: bool) -> str | None:
    """Display only: distinguish typed read timeouts from a broken response body.

    httpx/OpenAI chain causes; requests sometimes keeps urllib3's transport
    exception in args. Neither a message nor a generic timeout proves a read.
    """
    import http.client
    import httpcore
    import urllib3.exceptions as ue

    if _explicit_status(exc) is not None:
        return None
    pending, seen = [exc], set()
    interrupted = False
    while pending and len(seen) < 8:
        err = pending.pop()
        if id(err) in seen:
            continue
        seen.add(id(err))
        if isinstance(err, (httpx.ReadTimeout, httpcore.ReadTimeout, requests.ReadTimeout, ue.ReadTimeoutError)):
            return "read_timeout"
        if reading_body and isinstance(err, (http.client.IncompleteRead, httpx.RemoteProtocolError,
                httpcore.RemoteProtocolError, httpx.ReadError, httpcore.ReadError, ConnectionResetError,
                ue.ProtocolError, requests.exceptions.ChunkedEncodingError)):
            interrupted = True
        if isinstance(err, (requests.RequestException, ue.HTTPError)):
            pending.extend(arg for arg in err.args[:4] if isinstance(arg, Exception))
        cause = err.__cause__ or (None if err.__suppress_context__ else err.__context__)
        if isinstance(cause, Exception):
            pending.append(cause)
    return "stream_interrupted" if interrupted else None


def explicit_stream_rejection(exc: Exception, status: int | None = None) -> bool:
    """Protocol-boundary capability evidence, never inferred from a 5xx message."""
    if (status if status is not None else _explicit_status(exc)) not in {400, 404, 405, 415, 422}:
        return False
    text = " ".join(str(exc).lower().split())
    return any(phrase in text for phrase in (
        "streaming is not supported", "streaming not supported", "stream is not supported",
        "stream not supported", "does not support streaming", "unsupported parameter: stream",
        "unsupported parameter: 'stream'", "stream must be false", "streaming is unsupported",
    ))


def parse_retry_after(value: object, received_at: float) -> float | None:
    """Bounded finite delta-seconds or HTTP-date; invalid values stay unknown.

    A one-year bound accepts long actionable advice without letting arbitrary
    numeric headers overflow snapshots. It is not a clip or early-send cap.
    """
    if not isinstance(value, str) or len(value) > 128 or not math.isfinite(received_at):
        return None
    raw = value.strip()
    try:
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
            seconds = float(raw)
        else:
            date = parsedate_to_datetime(raw)
            if date.tzinfo is None:
                return None
            seconds = max(0.0, date.timestamp() - received_at)
        return seconds if math.isfinite(seconds) and 0 <= seconds <= 366 * 86400 else None
    except (TypeError, ValueError, OverflowError):
        return None


_SAFE_ERROR_CODES = frozenset({
    "insufficient_quota", "billing_hard_limit_reached", "quota_exceeded", "credit_balance_too_low",
    "rate_limit_exceeded", "rate_limit_error", "overloaded_error", "server_error", "internal_error",
    "invalid_request_error", "invalid_argument", "model_not_found", "context_length_exceeded",
    "permission_denied", "authentication_error",
})


def _safe_error_code(exc: Exception) -> str | None:
    # Never retain arbitrary provider strings, messages, response headers or URL.
    body = getattr(exc, "body", None)
    response = getattr(exc, "response", None)
    if not isinstance(body, dict) and response is not None:
        try:
            if len(response.content) <= 16384:
                body = response.json()
        except (ValueError, TypeError, AttributeError, httpx.ResponseNotRead):
            pass
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            for key in ("code", "type", "status"):
                code = error.get(key)
                if isinstance(code, str) and code.lower() in _SAFE_ERROR_CODES:
                    return code.lower()
    return None


def provider_failure_text(exc: Exception) -> str:
    """A non-empty, bounded diagnostic; never parsed back into failure facts."""
    parts = [f"{type(exc).__module__}.{type(exc).__name__}"]
    status = _explicit_status(exc)
    if status is not None:
        parts.append(f"status={status}")
    message = str(exc).strip()
    if message:
        parts.append(message)
    return sanitize_error_text(" ".join(parts))


def _explicit_status(exc: Exception) -> int | None:
    # OpenAI puts it on the exception; httpx/requests keep it on response.
    for source in (exc, getattr(exc, "response", None)):
        value = getattr(source, "status_code", None)
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
    return None
