"""Resolve compaction model choice using the existing per-session routing state."""

from __future__ import annotations

import logging

from ...conversation.private.scope import memory_scope

logger = logging.getLogger("akane.memcore")

class MemcoreCompactionRouteMixin:
    @memory_scope
    def set_compaction_chat_model_override(
        self, *, profile_user_id: str, session_id: str,
        character_pack_id: str = "", chat_model_override: str = "",
    ) -> None:
        """Remember an explicit session choice, including the empty default choice."""
        user = str(profile_user_id or session_id or "default_user").strip() or "default_user"
        conversation = str(session_id or user).strip() or user
        key = (user, conversation, str(character_pack_id or "").strip())
        with self._lock:
            self._compaction_chat_model_overrides[key] = str(chat_model_override or "").strip()

    def _compaction_chat_model_override(self, key: tuple[str, str, str]) -> str:
        with self._lock:
            return self._compaction_chat_model_overrides.get(key, self._compaction_turn_model_hints.get(key, ""))

    def _remember_compaction_turn_model(
        self, *, profile_user_id: str, session_id: str,
        character_pack_id: str, chat_model_override: str,
    ) -> None:
        # A completed turn carries a snapshot, not a new session selection.
        # It must not undo a model command that arrived while the turn ran.
        user = str(profile_user_id or session_id or "default_user").strip() or "default_user"
        conversation = str(session_id or user).strip() or user
        key = (user, conversation, str(character_pack_id or "").strip())
        with self._lock:
            if key not in self._compaction_chat_model_overrides:
                self._compaction_turn_model_hints[key] = str(chat_model_override or "").strip()
