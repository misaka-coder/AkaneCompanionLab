"""The single open-turn guard and exceptional exit cleanup."""

from __future__ import annotations

import logging
from contextvars import ContextVar

logger = logging.getLogger("akane.engine")

class MemoryTurnGuardMixin:
    @staticmethod
    def _track_open_memcore_turn_for_guard(
        *,
        turn_id: str,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
    ) -> None:
        if _MEMCORE_OPEN_TURN_GUARD.get() is None:
            return
        resolved_turn_id = str(turn_id or "").strip()
        if not resolved_turn_id:
            return
        _MEMCORE_OPEN_TURN_GUARD.set(
            {
                "turn_id": resolved_turn_id,
                "profile_user_id": str(profile_user_id or "").strip(),
                "session_id": str(session_id or "").strip(),
                "character_pack_id": str(character_pack_id or "").strip(),
            }
        )

    @staticmethod
    def _clear_open_memcore_turn_guard(turn_id: str) -> None:
        tracked = _MEMCORE_OPEN_TURN_GUARD.get()
        if not isinstance(tracked, dict):
            return
        if str(tracked.get("turn_id") or "").strip() != str(turn_id or "").strip():
            return
        _MEMCORE_OPEN_TURN_GUARD.set({})

    def _abort_open_memcore_turn_guard(self, *, reason: str) -> None:
        tracked = _MEMCORE_OPEN_TURN_GUARD.get()
        if not isinstance(tracked, dict):
            return
        turn_id = str(tracked.get("turn_id") or "").strip()
        if not turn_id:
            return
        # Clear first so a failure in the recovery path cannot recursively
        # retain or re-abort the same turn while unwinding the caller.
        _MEMCORE_OPEN_TURN_GUARD.set({})
        try:
            result = self._abort_memcore_input_turn(
                turn_id=turn_id,
                reason=str(reason or "turn_scope_exited_open"),
                profile_user_id=str(tracked.get("profile_user_id") or ""),
                session_id=str(tracked.get("session_id") or ""),
                character_pack_id=str(tracked.get("character_pack_id") or ""),
            )
            if not isinstance(result, dict) or not result.get("ok"):
                logger.warning(
                    "memcore guarded turn abort failed status=%s reason=%s",
                    str((result or {}).get("status") or "unknown")[:40] if isinstance(result, dict) else "invalid",
                    str((result or {}).get("reason") or "abort_failed")[:120]
                    if isinstance(result, dict)
                    else "invalid_result",
                )
        except Exception as exc:
            logger.warning("memcore guarded turn abort failed type=%s", type(exc).__name__)

_MEMCORE_OPEN_TURN_GUARD: ContextVar[dict[str, str] | None] = ContextVar(
    "_MEMCORE_OPEN_TURN_GUARD",
    default=None,
)
