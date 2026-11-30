"""Existing terminal and retryable conversation work errors."""
from __future__ import annotations




class SessionWorkError(RuntimeError):
    """A terminal failure with a host-authored, log-safe reason code."""

    def __init__(self, reason: str) -> None:
        if not reason or len(reason) > 160 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in reason):
            raise ValueError("invalid_session_work_reason")
        super().__init__(reason)
        self.reason = reason


class RetryableSessionWorkError(RuntimeError):
    def __init__(self, reason: str, *, retry_delay_seconds: float = 5.0) -> None:
        super().__init__(str(reason or "session_work_retryable"))
        self.reason = str(reason or "session_work_retryable")
        self.retry_delay_seconds = max(0.01, float(retry_delay_seconds))
