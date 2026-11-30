"""Session-scoped state that must outlive a single turn.

A turn rebuilds its own state objects, so anything that has to survive a turn
boundary — a reminder that already fired, a snapshot already published — needs a
home that outlives it. Entries are in memory only: after a restart the
conversation has moved on, and publishing once more is correct rather than
stale. Nothing here is persisted or written back to history.
"""

from __future__ import annotations

from collections import OrderedDict
from threading import Lock
from typing import Any


def _identity_key(identity: Any) -> tuple[str, str, str]:
    return (
        str(getattr(identity, "profile_user_id", "") or ""),
        str(getattr(identity, "session_id", "") or ""),
        str(getattr(identity, "character_pack_id", "") or ""),
    )


class SessionLedger:
    """Per-session dictionaries held on ``owner`` under ``attribute``.

    ``scoped`` returns one session's dictionary; ``namespace`` returns the
    dictionary a single feature keeps inside it. Features therefore share one
    storage mechanism without sharing one key space.
    """

    def __init__(self, owner: Any, attribute: str = "_session_ledgers", *, max_sessions: int = 256) -> None:
        self._owner = owner
        self._attribute = attribute
        # A bound of zero or less would make eviction empty the mapping and
        # then fail on it. Refuse that at construction rather than on the first
        # turn, where the failure would look like a turn error.
        self._max_sessions = max(1, int(max_sessions))
        # Turns for different sessions can run on different threads and share
        # the owner, so the mapping itself needs one lock. It is only held for
        # the lookup and insert: producers work on the returned dict after the
        # lock is released.
        self._lock = Lock()

    def scoped(self, identity: Any) -> dict[str, Any]:
        key = _identity_key(identity)
        with self._lock:
            ledgers = getattr(self._owner, self._attribute, None)
            if not isinstance(ledgers, OrderedDict):
                # Adopt whatever a previous instance left behind instead of
                # dropping it; only the ordering is new.
                ledgers = OrderedDict(ledgers if isinstance(ledgers, dict) else ())
                try:
                    setattr(self._owner, self._attribute, ledgers)
                except Exception:  # noqa: BLE001 - a missing ledger must not break a turn
                    return {}
            ledger = ledgers.get(key)
            if ledger is None:
                # Evict the least recently used session. Clearing the whole
                # mapping would erase every other conversation's latched state
                # at once, turning one new session into a global reset.
                while len(ledgers) >= self._max_sessions:
                    ledgers.popitem(last=False)
                ledger = ledgers.setdefault(key, {})
            else:
                ledgers.move_to_end(key)
            return ledger

    def namespace(self, identity: Any, name: str) -> dict[str, Any]:
        ledger = self.scoped(identity)
        slot = ledger.get(name)
        if not isinstance(slot, dict):
            slot = ledger.setdefault(name, {})
        return slot
