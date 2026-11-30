"""Render dialogue records and current input for the model history."""
from __future__ import annotations

from typing import Any

import config

from companion_v01.characters.profiles import PERSONA
from ...text_utils import normalize_text, render_chat_line


def build_assistant_dialogue_turn(speech: Any, *, speaker_name: str | None = None) -> dict[str, str] | None:
    text = str(speech or "").strip()
    if not text:
        return None
    return {
        "speaker": speaker_name or PERSONA.assistant_name,
        "speech": text,
    }


def build_dialogue_turns(
    *,
    preface_turn: dict[str, str] | list[dict[str, str]] | None,
    npc_turns: list[dict[str, Any]],
    final_speech: Any,
    final_speech_segments: Any = None,
    speaker_name: str | None = None,
) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    if isinstance(preface_turn, list):
        turns.extend([turn for turn in preface_turn if isinstance(turn, dict)])
    elif preface_turn:
        turns.append(preface_turn)

    for npc_turn in npc_turns:
        speaker = str(npc_turn.get("speaker") or "NPC").strip() or "NPC"
        speech = str(npc_turn.get("speech") or "").strip()
        if not speech:
            continue
        turns.append(
            {
                "speaker": speaker,
                "speech": speech,
            }
        )

    if isinstance(final_speech_segments, list) and final_speech_segments:
        for segment in final_speech_segments:
            final_turn = build_assistant_dialogue_turn(segment, speaker_name=speaker_name)
            if final_turn:
                turns.append(final_turn)
    else:
        final_turn = build_assistant_dialogue_turn(final_speech, speaker_name=speaker_name)
        if final_turn:
            turns.append(final_turn)

    normalized: list[dict[str, str]] = []
    for turn in turns:
        if normalized and normalized[-1] == turn:
            continue
        normalized.append(turn)
    return normalized



class DialogueHistoryMixin:
    @staticmethod
    def _split_history_records(
        *,
        recent_raw: list[dict[str, Any]],
        user_message: str,
        now_ts: int,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        records = list(recent_raw or [])
        current_record: dict[str, Any] = {
            "role": "user",
            "content": user_message,
            "timestamp": now_ts,
        }
        if not records:
            return [], current_record

        last_record = records[-1]
        last_content = normalize_text(str(last_record.get("content", "") or ""))
        current_content = normalize_text(user_message)
        last_role = str(last_record.get("role", "") or "").strip().lower()
        last_kind = str(last_record.get("kind", "") or "").strip().lower()
        current_stimulus = any(
            candidate == "user"
            or candidate == "message.user"
            or candidate.startswith("message.user.")
            or candidate.startswith("event.")
            for candidate in (last_role, last_kind)
        )
        if current_stimulus and last_content == current_content:
            return records[:-1], last_record
        return records, current_record

    @staticmethod
    def _build_history_turns(records: list[dict[str, Any]]) -> list[dict[str, str]]:
        turns: list[dict[str, str]] = []
        for rec in records:
            raw_role = str(rec.get("role", "") or "").strip()
            role = raw_role.lower()
            content = str(rec.get("content", "") or "").strip()
            if not content:
                continue
            rendered_content = DialogueHistoryMixin._render_memory_record_for_prompt(rec)
            if role == "assistant" or role.startswith("assistant."):
                turns.append({"role": "assistant", "content": rendered_content})
            elif role.startswith("npc:"):
                # npc: downgrade to user to avoid unsupported role in API
                turns.append({"role": "user", "content": rendered_content})
            else:
                turns.append({"role": "user", "content": rendered_content})
        return turns

    def _render_current_message_line(
        self,
        *,
        current_user_record: dict[str, Any],
    ) -> str:
        return self._render_memory_record_for_prompt(current_user_record)

    @staticmethod
    def _render_memory_record_for_prompt(record: dict[str, Any]) -> str:
        role = str(record.get("role") or "user").strip()
        if role.lower().startswith("event."):
            try:
                from memcore.rendering import render_prompt_message

                timezone = str(getattr(config, "MEMCORE_TIMEZONE", "") or "Asia/Shanghai").strip() or "Asia/Shanghai"
                return render_prompt_message(dict(record), tz=timezone)
            except Exception:
                pass
        return render_chat_line(
            role=role,
            content=str(record.get("content") or ""),
            timestamp=record.get("timestamp"),
        )
