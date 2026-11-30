"""Private maintenance phase observation, separate from chat events/usage.

The callback is supplied by the existing namespace owner. This module neither
stores state nor schedules work, and never receives summary/provider content.
"""
from contextlib import contextmanager
from contextvars import ContextVar


_OBSERVER = ContextVar("maintenance_phase_observer", default=None)


@contextmanager
def maintenance_observation_scope(observer):
    token = _OBSERVER.set(observer)
    try:
        yield
    finally:
        _OBSERVER.reset(token)


def observe_maintenance(state, *, last_reason=None, next_attempt_at=None):
    observer = _OBSERVER.get()
    if observer is not None:
        observer(state, last_reason=last_reason, next_attempt_at=next_attempt_at)
