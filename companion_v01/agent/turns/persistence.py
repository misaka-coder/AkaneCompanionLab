"""Apply existing transient-input and completed-reply persistence decisions."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("akane.engine")

class TurnPersistenceMixin:
    def _is_transient_user_turn(self, payload: dict[str, Any]) -> bool:
        from .context import is_transient_user_turn as _fn

        return _fn(payload)

    @staticmethod
    def _should_persist_assistant_turn(payload: dict[str, Any]) -> bool:
        return not bool(payload.get("transient_assistant_message"))

    @staticmethod
    def _should_persist_completed_assistant(
        persist_requested: bool,
        final_output: dict[str, Any],
    ) -> bool:
        return (
            bool(persist_requested)
            and not bool(final_output.get("_transient_final_failure"))
            and not bool(final_output.get("_deliberate_silence"))
            and not bool(final_output.get("_notification_suppressed"))
        )

    def _build_transient_user_record(
        self,
        *,
        user_message: str,
        now_ts: int,
        date_label: str,
        time_of_day: str,
    ) -> dict[str, Any]:
        from .context import build_transient_user_record as _fn

        return _fn(user_message=user_message, now_ts=now_ts, date_label=date_label, time_of_day=time_of_day)
