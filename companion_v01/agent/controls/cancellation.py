"""Propagate the current run cancellation check to shared services."""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar


_CANCELLATION_CHECKS: ContextVar[tuple] = ContextVar("turn_cancellation_checks", default=())


def current_cancellation_check():
    """Capture host controls for this invocation, without serializing them."""
    checks = _CANCELLATION_CHECKS.get()
    return (lambda: any(check() for check in checks)) if checks else None


def cancellation_requested():
    check = current_cancellation_check()
    return check is not None and check()


@contextmanager
def cancellation_scope(check):
    token = _CANCELLATION_CHECKS.set((*_CANCELLATION_CHECKS.get(), check))
    try:
        yield
    finally:
        _CANCELLATION_CHECKS.reset(token)
