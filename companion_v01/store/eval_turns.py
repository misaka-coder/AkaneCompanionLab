"""Diagnostic model-turn persistence and row conversion."""
from __future__ import annotations

import json
import time
from typing import Any

from .contracts import normalize_character_pack_id


class EvalTurnStoreMixin:
    def append_eval_turn(
        self,
        *,
        trace_id: str,
        session_id: str,
        profile_user_id: str,
        character_pack_id: str = "",
        user_message: str,
        router_json: dict[str, Any],
        verifier_json: dict[str, Any],
        final_json: dict[str, Any],
    ) -> None:
        normalized_character_pack_id = normalize_character_pack_id(character_pack_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO eval_turns (
                    trace_id, created_at, session_id, profile_user_id, character_pack_id, user_message,
                    router_json, verifier_json, final_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    int(time.time()),
                    session_id,
                    profile_user_id,
                    normalized_character_pack_id,
                    user_message,
                    json.dumps(router_json, ensure_ascii=False),
                    json.dumps(verifier_json, ensure_ascii=False),
                    json.dumps(final_json, ensure_ascii=False),
                ),
            )

    def get_latest_eval_turn(
        self,
        session_id: str,
        *,
        character_pack_id: str | None = None,
    ) -> dict[str, Any] | None:
        normalized_character_pack_id = (
            normalize_character_pack_id(character_pack_id) if character_pack_id is not None else None
        )
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM eval_turns
                WHERE session_id = ?
                  AND (? IS NULL OR character_pack_id = ?)
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (session_id, normalized_character_pack_id, normalized_character_pack_id),
            ).fetchone()
        return self._row_to_eval_turn(dict(row)) if row else None

    def get_latest_eval_turn_for_session(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str | None = None,
    ) -> dict[str, Any] | None:
        normalized_character_pack_id = (
            normalize_character_pack_id(character_pack_id) if character_pack_id is not None else None
        )
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM eval_turns
                WHERE profile_user_id = ? AND session_id = ?
                  AND (? IS NULL OR character_pack_id = ?)
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (
                    str(profile_user_id),
                    str(session_id),
                    normalized_character_pack_id,
                    normalized_character_pack_id,
                ),
            ).fetchone()
        return self._row_to_eval_turn(dict(row)) if row else None

    def _row_to_eval_turn(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "trace_id": row["trace_id"],
            "created_at": int(row["created_at"]),
            "session_id": row["session_id"],
            "profile_user_id": row["profile_user_id"],
            "character_pack_id": normalize_character_pack_id(row.get("character_pack_id", "")),
            "user_message": row["user_message"],
            "router_json": json.loads(row.get("router_json") or "{}"),
            "verifier_json": json.loads(row.get("verifier_json") or "{}"),
            "final_json": json.loads(row.get("final_json") or "{}"),
        }
