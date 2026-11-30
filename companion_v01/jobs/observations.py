"""Scoped observation port; a display sink never owns or changes execution."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging


_observer = ContextVar("akane_run_observer", default=None)


@contextmanager
def observation_scope(sink):
    token = _observer.set(sink)
    try:
        yield
    finally:
        _observer.reset(token)


def current_observer():
    return _observer.get()


def observe(kind, data, content=""):
    sink = _observer.get()
    if sink is None:
        return False
    try:
        sink(kind, data, content)
        return True
    except Exception:
        # An observation error must not cause an executed side effect to retry.
        logging.getLogger("akane.observations").exception("run observation could not be stored")
        return False
