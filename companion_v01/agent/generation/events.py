"""Project reply deltas and preserve emitted content during recovery."""

from __future__ import annotations

import logging
from typing import Any, Generator

from ...model_runtime.requests.cancellation import ModelRequestCancelled
from .contracts import GenerationRequest, GenerationStreamAttempt

logger = logging.getLogger("akane.engine.final_response")


class GenerationEventMixin:
    """Forward parser events immediately and release their provider iterator."""

    def _forward_generation_attempt(
        self,
        *,
        request: GenerationRequest,
        request_kwargs: dict[str, Any],
        delivered_segments: list[str],
        retry_mode: bool,
    ) -> Generator[dict[str, Any], None, GenerationStreamAttempt]:
        prefix_keys = ["".join(item.split()) for item in delivered_segments]
        prefix_index = 0
        prefix_matching = retry_mode and bool(prefix_keys)
        had_speech_chunk = False
        # Retain only closed display text / committed voice from actual events.
        # The next provider attempt must not erase audio already authored here.
        units: dict[int, dict[str, Any]] = {}
        speech_chunks: list[str] = []
        model = request.agent_config.model_client if request.agent_config else self.llm
        stream_mode_kwargs: dict[str, Any] = {}
        if request.agent_config:
            stream_mode_kwargs["plain_output"] = True
        elif request.is_character_markup:
            stream_mode_kwargs["markup_output"] = True
            stream_mode_kwargs["expect_voice"] = request.expect_voice_output
        iterator = model.stream_chat_json(
            **request_kwargs,
            **stream_mode_kwargs,
        )
        try:
            while True:
                try:
                    event = next(iterator)
                except StopIteration as stop:
                    return GenerationStreamAttempt(
                        result=stop.value, had_speech_chunk=had_speech_chunk,
                        # Legacy sentences are not native utterances. Creating
                        # units here changes the desktop terminal protocol and
                        # replays already delivered legacy text/audio as units.
                        delivered_utterances=list(units.values()),
                        had_speech_units=bool(units),
                        speech_text="".join(speech_chunks),
                    )
                if not isinstance(event, dict):
                    continue
                event_type = str(event.get("type") or "")
                event_text = str(event.get("text") or "")
                if event_type in {"speech_unit_text", "voice_segment"}:
                    index = event.get("unit_index")
                    if isinstance(index, int) and not isinstance(index, bool):
                        unit = units.setdefault(index, {"text": "", "say": None, "style": ""})
                        if event_type == "speech_unit_text":
                            unit["text"] = event_text
                        else:
                            unit["text"] = str(event.get("display_text") or unit["text"])
                            unit["say"] = str(unit["say"] or "") + event_text
                            unit["style"] = str(event.get("style") or "")
                        if event.get("emotion"):
                            unit["emotion"] = event["emotion"]
                if event_type == "speech_chunk" and event_text:
                    had_speech_chunk = True
                    speech_chunks.append(event_text)
                if event_type == "speech_segment":
                    segment = event_text.strip()
                    segment_key = "".join(segment.split())
                    if not segment or (request.agent_config is None and
                            self._is_retryable_generation_output({"speech": segment, "tool_call": None})):
                        continue
                    if prefix_matching:
                        if prefix_index < len(prefix_keys) and segment_key == prefix_keys[prefix_index]:
                            prefix_index += 1
                            if prefix_index >= len(prefix_keys):
                                prefix_matching = False
                            continue
                        # Once the recovery tail diverges, repeated phrases are
                        # intentional speech rather than replay of the prefix.
                        prefix_matching = False
                    delivered_segments.append(segment)
                yield event
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                try:
                    close()
                except ModelRequestCancelled:
                    raise
                except Exception as exc:
                    logger.warning("final response stream close failed error_type=%s", exc.__class__.__name__)
