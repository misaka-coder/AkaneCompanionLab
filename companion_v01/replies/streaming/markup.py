"""Streaming and final parser for the `<line>` character markup protocol (`markup_v1`).

Grammar overview (all tags use complete, readable words):
  - Display line:       `<line emotion="happy">展示文字</line>`
  - Voice dual-text:    `<line emotion="happy" style="语气描述">展示文字<say>配音台词</say></line>`
  - Deliberate silence: `<silent/>` (or `<silent></silent>`)
  - Optional turn tail: `<meta>{"memory_metadata":{...},"state_request":{...}}</meta>`
  - Optional code:      `<code>...</code>` (optional `lang="..."` attribute)
  - Optional thought:   `<thought>...</thought>` (debug mode only)

Design guarantees:
  1. Emits the exact `speech_units_v1` streaming event contract (`speech_mode`,
     `ui`, `speech_chunk`, `speech_segment`, `speech_unit_text`,
     `voice_segment`, `voice_unit_end`) so desktop pet, workbench, QQ, and TTS
     pipelines consume it with zero frontend protocol changes.
  2. Ordinary angle brackets inside dialogue (e.g. `a < b`, `vector<int>`,
     `<div>`, `<3`) stay literal display text; only protocol tags are parsed.
  3. Unknown attributes on `<line>` are preserved in `unit["attrs"]` and unknown
     keys inside `<meta>{...}</meta>` are preserved in the parsed payload for
     forward extensibility.
  4. Never leaks raw markup tags into `speech_chunk` or `speech_unit_text`.
  5. Bare prose without protocol tags degrades cleanly into plain display text.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from memcore import StreamingSpeechParser

from ...model_runtime.parsing import strip_body_provider_state
from ..utterances import (
    PROTOCOL,
    _emotion_metadata,
    _hidden_say,
    normalize_unit_emotion,
    voice_segments,
)

MARKUP_PROTOCOL = "markup_v1"

_SPEECH_SEGMENT_TERMINAL_CHARS = frozenset("。！？!?.…")
_SPEECH_SEGMENT_CLOSING_CHARS = frozenset('”’"\'）)】》」』')


def speech_segment_has_terminal_boundary(text: Any) -> bool:
    value = str(text or "").rstrip()
    while value and value[-1] in _SPEECH_SEGMENT_CLOSING_CHARS:
        value = value[:-1].rstrip()
    return bool(value and value[-1] in _SPEECH_SEGMENT_TERMINAL_CHARS)


def completed_tool_preface_text(text: Any) -> str:
    """Keep only complete terminal sentences when model prose precedes a tool call."""
    value = str(text or "").strip()
    if not value:
        return ""
    parser = StreamingSpeechParser(mode="plain", min_segment_chars=1, max_segments=None)
    segments = [
        str(event.get("text") or "").strip()
        for event in [*parser.feed(value), *parser.finish()]
        if str(event.get("type") or "") == "speech_segment"
        and speech_segment_has_terminal_boundary(event.get("text"))
    ]
    return "\n".join(segment for segment in segments if segment).strip()


def extract_markup_preface_text(raw_text: Any) -> str:
    """Extract clean completed display sentences from `<line>` markup or plain text."""
    text = str(raw_text or "").strip()
    if not text:
        return ""
    if looks_like_character_markup(text):
        parsed = parse_character_markup(text)
        if isinstance(parsed, dict):
            return completed_tool_preface_text(parsed.get("speech") or "")
        return ""
    return completed_tool_preface_text(text)

_TOP_TAG_PREFIXES = ("<line", "<silent", "<meta", "<code", "<thought")
_INLINE_TAG_PREFIXES = ("</line", "<say", "</say", "<line", "<silent", "<meta", "<code", "<thought")
_ATTR_PATTERN = re.compile(
    r"""([A-Za-z_][A-Za-z0-9_:-]*)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?"""
)
_FENCE_OPEN_RE = re.compile(r"^```[A-Za-z0-9_-]*[ \t]*\r?\n")
_FENCE_CLOSE_RE = re.compile(r"\r?\n```[ \t]*$")
_MAX_TAG_HEAD_CHARS = 1024
_MAX_STYLE_CHARS = 240
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _parser() -> StreamingSpeechParser:
    return StreamingSpeechParser(mode="plain", min_segment_chars=1, max_segments=None)


def _clean_style(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > _MAX_STYLE_CHARS or _CONTROL_RE.search(cleaned):
        return ""
    return cleaned


def _parse_tag_attributes(raw_attrs: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in _ATTR_PATTERN.finditer(raw_attrs):
        name = match.group(1).strip().lower()
        raw_val = match.group(2)
        if raw_val is None:
            raw_val = match.group(3)
        if raw_val is None:
            raw_val = match.group(4)
        if raw_val is None:
            raw_val = ""
        attrs[name] = html.unescape(raw_val)
    return attrs


def _parse_open_tag(tag_text: str) -> tuple[str, dict[str, str], bool] | None:
    """Parse `<name ...>` or `</name>` into (lower_name, attrs, self_closing)."""
    if len(tag_text) < 3 or tag_text[0] != "<" or tag_text[-1] != ">":
        return None
    inner = tag_text[1:-1].strip()
    if not inner:
        return None
    if inner.startswith("/"):
        name = inner[1:].strip().lower()
        if not name or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
            return None
        return f"/{name}", {}, False
    self_closing = inner.endswith("/")
    if self_closing:
        inner = inner[:-1].rstrip()
    if not inner:
        return None
    parts = re.split(r"\s+", inner, maxsplit=1)
    name = parts[0].lower()
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        return None
    attrs = _parse_tag_attributes(parts[1]) if len(parts) > 1 else {}
    return name, attrs, self_closing


def _could_be_tag_prefix(candidate: str, prefixes: tuple[str, ...]) -> bool:
    """Return True if `candidate` (starting with '<') may still become a protocol tag."""
    if not candidate or candidate[0] != "<":
        return False
    lower = candidate.lower()
    for prefix in prefixes:
        if prefix.startswith(lower):
            return True
        if lower.startswith(prefix):
            if len(lower) == len(prefix):
                return True
            boundary = lower[len(prefix)]
            if prefix.startswith("</"):
                return boundary in " \t\r\n>"
            if boundary in " \t\r\n/>":
                return True
    return False


def _strip_outer_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text.strip("\r\n")
    body = _FENCE_OPEN_RE.sub("", stripped, count=1)
    body = _FENCE_CLOSE_RE.sub("", body, count=1)
    return body


def _parse_meta_json(raw: str) -> dict[str, Any] | None:
    candidate = _strip_outer_code_fence(raw).strip()
    if not candidate:
        return None
    for attempt in (
        candidate,
        re.sub(r",\s*([}\]])", r"\1", candidate),
    ):
        try:
            loaded = json.loads(attempt)
            if isinstance(loaded, dict):
                return loaded
        except (TypeError, ValueError):
            pass
    start = candidate.find("{")
    end = candidate.rfind("}")
    if 0 <= start < end:
        sliced = candidate[start : end + 1]
        for attempt in (sliced, re.sub(r",\s*([}\]])", r"\1", sliced)):
            try:
                loaded = json.loads(attempt)
                if isinstance(loaded, dict):
                    return loaded
            except (TypeError, ValueError):
                pass
    return None


class LineMarkupStream:
    """Incremental + final parser for `<line>` character replies.

    States:
      - `init`: buffering leading whitespace / optional opening fence / first tag
        prefix until we know whether the response uses protocol tags or bare prose.
      - `top`: between top-level tags (`<line>`, `<silent/>`, `<meta>`, `<code>`, `<thought>`).
      - `in_line`: reading display text inside `<line ...>...</line>`.
      - `in_say`: reading spoken text inside `<say>...</say>` (nested in `<line>`).
      - `in_meta` / `in_code` / `in_thought`: reading raw body of turn-level blocks.
      - `plain_fallback`: response did not begin with a protocol tag; stream as plain prose.
    """

    def __init__(self, *, expect_voice: bool = False) -> None:
        self._expect_voice = bool(expect_voice)
        self._state = "init"
        self._init_buf = ""
        self._has_fence = False
        self._tag_buf = ""
        self._block_buf: list[str] = []
        self._block_attrs: dict[str, str] = {}

        self.active = False
        self.used_markup = False
        self.complete = False
        self.deliberate_silence = False
        self.units: list[dict[str, Any]] = []
        self.latest_speech = ""
        self.latest_emotion = ""
        self.meta: dict[str, Any] = {}
        self.code_snippet = ""
        self.thought = ""

        self._speech_mode_emitted = False
        self._last_ui_emotion = ""
        self._current_emotion = ""

        self._unit_open = False
        self._unit_index = 0
        self._unit_text_parts: list[str] = []
        self._unit_say_parts: list[str] = []
        self._unit_has_say = False
        self._unit_say_closed = False
        self._unit_text_emitted = False
        self._unit_voice_end_emitted = False
        self._unit_emotion = ""
        self._unit_style = ""
        self._unit_attrs: dict[str, str] = {}
        self._unit_spoken_committed: list[str] = []

        self._text_parser = _parser()
        self._speech_index = 0
        self._voice_parser: StreamingSpeechParser | None = None
        self._voice_index = 0
        self._delivered_speech_segments: list[str] = []
        self._plain_parts: list[str] = []
        self._events: list[dict[str, Any]] = []
        self._finished = False

    @property
    def delivered_speech(self) -> str:
        return "\n".join(item for item in self._delivered_speech_segments if item).strip()

    @property
    def speech_complete(self) -> bool:
        return bool(self.complete)

    def _emit_speech_mode(self) -> None:
        if self._speech_mode_emitted:
            return
        self._speech_mode_emitted = True
        self._events.append(
            {
                "type": "speech_mode",
                "speech_protocol": PROTOCOL,
                **_emotion_metadata(self._current_emotion),
            }
        )

    def _emit_ui_emotion(self, emotion: str) -> None:
        normalized = normalize_unit_emotion(emotion)
        if not normalized or normalized == self._last_ui_emotion:
            return
        self._last_ui_emotion = normalized
        self.latest_emotion = normalized
        self._events.append({"type": "ui", "emotion": normalized})

    def _emit_display_text(self, text: str) -> None:
        if not text:
            return
        if self._unit_open:
            self._unit_text_parts.append(text)
        else:
            self._plain_parts.append(text)
        self.latest_speech += text
        for event in self._text_parser.feed(text):
            ev_type = str(event.get("type") or "")
            if ev_type == "speech_segment":
                tagged = {**event, "index": self._speech_index, "speech_protocol": PROTOCOL}
                self._speech_index += 1
                self._events.append(tagged)
                seg = str(event.get("text") or "").strip()
                if seg:
                    self._delivered_speech_segments.append(seg)
            else:
                self._events.append({**event, "speech_protocol": PROTOCOL})

    def _emit_voice_events(self, events: list[dict[str, Any]]) -> None:
        display_text = "".join(self._unit_text_parts)
        for event in events:
            if event.get("type") != "speech_segment":
                continue
            seg_text = str(event.get("text") or "")
            if _hidden_say(seg_text):
                continue
            self._events.append(
                {
                    "type": "voice_segment",
                    "index": self._voice_index,
                    "unit_index": self._unit_index,
                    "text": seg_text,
                    "display_text": display_text,
                    "style": self._unit_style,
                    **_emotion_metadata(self._unit_emotion),
                }
            )
            self._unit_spoken_committed.append(seg_text)
            self._voice_index += 1

    def _flush_unit_display_header(self) -> None:
        if not self._unit_open or self._unit_text_emitted:
            return
        self._unit_text_emitted = True
        text = "".join(self._unit_text_parts)
        self._events.append(
            {
                "type": "speech_unit_text",
                "unit_index": self._unit_index,
                "text": text,
                **_emotion_metadata(self._unit_emotion),
            }
        )

    def _start_line(self, attrs: dict[str, str]) -> None:
        if self._unit_open:
            self._close_line(truncated=False)
        self.active = True
        self.used_markup = True
        explicit_emotion = normalize_unit_emotion(attrs.get("emotion"))
        if explicit_emotion:
            self._current_emotion = explicit_emotion
        self._unit_emotion = self._current_emotion
        self._unit_style = _clean_style(attrs.get("style"))
        self._unit_attrs = {
            key: value for key, value in attrs.items() if key not in {"emotion", "style"}
        }
        self._unit_index = len(self.units)
        self._unit_open = True
        self._unit_text_parts = []
        self._unit_say_parts = []
        self._unit_has_say = False
        self._unit_say_closed = False
        self._unit_text_emitted = False
        self._unit_voice_end_emitted = False
        self._unit_spoken_committed = []
        self._voice_parser = None
        self._emit_speech_mode()
        if explicit_emotion:
            self._emit_ui_emotion(explicit_emotion)

    def _start_say(self) -> None:
        self._flush_unit_display_header()
        self._unit_has_say = True
        self._unit_say_closed = False
        self._voice_parser = _parser()
        self._state = "in_say"

    def _close_say(self, *, truncated: bool = False) -> None:
        if not self._unit_open:
            return
        if self._voice_parser is not None:
            if not truncated:
                self._emit_voice_events(self._voice_parser.finish())
            self._voice_parser = None
        self._unit_say_closed = not truncated
        say_text = "".join(self._unit_say_parts)
        if not self._unit_voice_end_emitted and not truncated:
            self._unit_voice_end_emitted = True
            self._events.append(
                {
                    "type": "voice_unit_end",
                    "unit_index": self._unit_index,
                    "display_text": "".join(self._unit_text_parts),
                    "has_voice": bool(say_text.strip()) and not _hidden_say(say_text),
                    **_emotion_metadata(self._unit_emotion),
                }
            )

    def _close_line(self, *, truncated: bool = False) -> None:
        if not self._unit_open:
            return
        if self._state == "in_say":
            self._close_say(truncated=truncated)
        self._flush_unit_display_header()

        text = "".join(self._unit_text_parts)
        if self._unit_has_say:
            if truncated and not self._unit_say_closed:
                say_value: str | None = "".join(self._unit_spoken_committed) or None
            else:
                raw_say = "".join(self._unit_say_parts)
                say_value = raw_say
                if _hidden_say(raw_say):
                    self._events.append(
                        {"type": "speech_warning", "code": "say_hidden", "unit_index": self._unit_index}
                    )
        else:
            say_value = None
            if self._expect_voice and text.strip():
                self._events.append(
                    {"type": "speech_warning", "code": "missing_say", "unit_index": self._unit_index}
                )

        if not self._unit_voice_end_emitted:
            self._unit_voice_end_emitted = True
            self._events.append(
                {
                    "type": "voice_unit_end",
                    "unit_index": self._unit_index,
                    "display_text": text,
                    "has_voice": bool(say_value and say_value.strip()) and not _hidden_say(say_value),
                    **_emotion_metadata(self._unit_emotion),
                }
            )

        unit: dict[str, Any] = {
            "text": text,
            "say": say_value,
            "style": self._unit_style,
            **_emotion_metadata(self._unit_emotion),
        }
        if self._unit_attrs:
            unit["attrs"] = dict(self._unit_attrs)
        self.units.append(unit)
        if not truncated and speech_segment_has_terminal_boundary(text):
            for event in self._text_parser.finish():
                if str(event.get("type") or "") != "speech_segment":
                    continue
                tagged = {**event, "index": self._speech_index, "speech_protocol": PROTOCOL}
                self._speech_index += 1
                self._events.append(tagged)
                seg = str(event.get("text") or "").strip()
                if seg:
                    self._delivered_speech_segments.append(seg)
            self._text_parser = _parser()
        self._unit_open = False
        self._state = "top"

    def _apply_meta_block(self, raw: str) -> None:
        parsed = _parse_meta_json(raw)
        if not parsed:
            return
        parsed = strip_body_provider_state(parsed)
        if not parsed:
            return
        sanitized = {
            key: value
            for key, value in parsed.items()
            if isinstance(key, str)
            and not key.startswith("_")
            and key not in {"native_tool_calls", "native_tool_call"}
        }
        if not sanitized:
            return
        self.meta.update(sanitized)
        ui_patch: dict[str, Any] = {}
        meta_emotion = normalize_unit_emotion(parsed.get("emotion"))
        if meta_emotion and not self._last_ui_emotion:
            self._current_emotion = meta_emotion
            self._last_ui_emotion = meta_emotion
            self.latest_emotion = meta_emotion
            ui_patch["emotion"] = meta_emotion
        for key in ("status", "scene", "character"):
            if key in parsed and parsed[key] not in (None, ""):
                ui_patch[key] = parsed[key]
        if ui_patch:
            self._events.append({"type": "ui", **ui_patch})

    def _enter_top_tag(self, name: str, attrs: dict[str, str], self_closing: bool) -> None:
        self.used_markup = True
        if name == "line":
            self._start_line(attrs)
            if self_closing:
                self._close_line(truncated=False)
            else:
                self._state = "in_line"
            return
        if name == "silent":
            self.active = True
            self.deliberate_silence = True
            self._emit_speech_mode()
            self._state = "top" if self_closing else "in_silent"
            return
        if name == "meta":
            self._block_buf = []
            self._block_attrs = attrs
            self._state = "top" if self_closing else "in_meta"
            return
        if name == "code":
            self._block_buf = []
            self._block_attrs = attrs
            self._state = "top" if self_closing else "in_code"
            return
        if name == "thought":
            self._block_buf = []
            self._block_attrs = attrs
            self._state = "top" if self_closing else "in_thought"
            return
        self._state = "top"

    def _switch_to_plain_fallback(self, buffered: str) -> None:
        self._state = "plain_fallback"
        if buffered:
            self._feed_plain_fallback(buffered)

    def _process_init(self) -> None:
        stripped = self._init_buf.lstrip(" \t\r\n\ufeff")
        if not stripped:
            return
        # Detect optional outer markdown code fence (```xml\n<line ...>)
        if stripped.startswith("```"):
            newline_idx = stripped.find("\n")
            if newline_idx < 0:
                if len(stripped) > 20:
                    buf = self._init_buf
                    self._init_buf = ""
                    self._switch_to_plain_fallback(buf)
                return
            header = stripped[:newline_idx].strip()
            if not re.fullmatch(r"```[A-Za-z0-9_-]*", header):
                buf = self._init_buf
                self._init_buf = ""
                self._switch_to_plain_fallback(buf)
                return
            after_fence = stripped[newline_idx + 1 :].lstrip(" \t\r\n")
            if not after_fence:
                return
            if after_fence[0] == "<" and _could_be_tag_prefix(after_fence, _TOP_TAG_PREFIXES):
                self._has_fence = True
                self._init_buf = ""
                self._state = "top"
                self._feed_top(after_fence)
                return
            buf = self._init_buf
            self._init_buf = ""
            self._switch_to_plain_fallback(buf)
            return

        if stripped[0] != "<":
            buf = self._init_buf
            self._init_buf = ""
            self._switch_to_plain_fallback(buf)
            return

        if _could_be_tag_prefix(stripped, _TOP_TAG_PREFIXES):
            # Wait until '>' or until it clearly matches a protocol tag opener
            if ">" in stripped or len(stripped) > 12:
                self._init_buf = ""
                self._state = "top"
                self._feed_top(stripped)
            return

        buf = self._init_buf
        self._init_buf = ""
        self._switch_to_plain_fallback(buf)

    def _feed_top(self, text: str) -> None:
        idx = 0
        n = len(text)
        while idx < n:
            if self._state != "top":
                self._feed_current(text[idx:])
                return
            if self._tag_buf:
                gt = text.find(">", idx)
                if gt < 0:
                    self._tag_buf += text[idx:]
                    if len(self._tag_buf) > _MAX_TAG_HEAD_CHARS or not _could_be_tag_prefix(
                        self._tag_buf, _TOP_TAG_PREFIXES
                    ):
                        # Stray non-protocol '<' at top level
                        self._tag_buf = ""
                    return
                self._tag_buf += text[idx : gt + 1]
                idx = gt + 1
                parsed = _parse_open_tag(self._tag_buf)
                self._tag_buf = ""
                if parsed is not None:
                    name, attrs, self_closing = parsed
                    if name in {"line", "silent", "meta", "code", "thought"}:
                        self._enter_top_tag(name, attrs, self_closing)
                continue

            lt = text.find("<", idx)
            if lt < 0:
                return
            idx = lt
            gt = text.find(">", idx)
            if gt < 0:
                candidate = text[idx:]
                if _could_be_tag_prefix(candidate, _TOP_TAG_PREFIXES):
                    self._tag_buf = candidate
                return
            candidate = text[idx : gt + 1]
            parsed = _parse_open_tag(candidate)
            idx = gt + 1
            if parsed is not None:
                name, attrs, self_closing = parsed
                if name in {"line", "silent", "meta", "code", "thought"}:
                    self._enter_top_tag(name, attrs, self_closing)

    def _feed_in_line(self, text: str) -> None:
        idx = 0
        n = len(text)
        while idx < n:
            if self._state != "in_line":
                self._feed_current(text[idx:])
                return
            if self._tag_buf:
                ch = text[idx]
                idx += 1
                self._tag_buf += ch
                if not _could_be_tag_prefix(self._tag_buf, _INLINE_TAG_PREFIXES) or len(
                    self._tag_buf
                ) > _MAX_TAG_HEAD_CHARS:
                    flushed = self._tag_buf
                    self._tag_buf = ""
                    # Re-scan from second char in case another '<' is inside flushed
                    self._emit_display_text(flushed[0])
                    if len(flushed) > 1:
                        text = flushed[1:] + text[idx:]
                        idx = 0
                        n = len(text)
                    continue
                if ch == ">":
                    candidate = self._tag_buf
                    self._tag_buf = ""
                    parsed = _parse_open_tag(candidate)
                    if parsed is not None:
                        name, attrs, self_closing = parsed
                        if name == "/line":
                            self._close_line(truncated=False)
                            continue
                        if name == "say":
                            if not self_closing:
                                self._start_say()
                            continue
                        if name == "/say":
                            continue
                        if name in {"line", "silent", "meta", "code", "thought"}:
                            self._close_line(truncated=False)
                            self._enter_top_tag(name, attrs, self_closing)
                            continue
                    self._emit_display_text(candidate)
                continue

            lt = text.find("<", idx)
            if lt < 0:
                self._emit_display_text(text[idx:])
                return
            if lt > idx:
                self._emit_display_text(text[idx:lt])
            self._tag_buf = "<"
            idx = lt + 1

    def _feed_in_say(self, text: str) -> None:
        close_prefixes = ("</say", "</line", "<line", "<meta", "<code", "<thought", "<silent")
        idx = 0
        n = len(text)
        while idx < n:
            if self._state != "in_say":
                self._feed_current(text[idx:])
                return
            if self._tag_buf:
                ch = text[idx]
                idx += 1
                self._tag_buf += ch
                if not _could_be_tag_prefix(self._tag_buf, close_prefixes) or len(
                    self._tag_buf
                ) > _MAX_TAG_HEAD_CHARS:
                    flushed = self._tag_buf
                    self._tag_buf = ""
                    self._append_say_text(flushed[0])
                    if len(flushed) > 1:
                        text = flushed[1:] + text[idx:]
                        idx = 0
                        n = len(text)
                    continue
                if ch == ">":
                    candidate = self._tag_buf
                    self._tag_buf = ""
                    parsed = _parse_open_tag(candidate)
                    if parsed is not None:
                        name, attrs, self_closing = parsed
                        if name == "/say":
                            self._close_say(truncated=False)
                            self._state = "in_line"
                            continue
                        if name == "/line":
                            self._close_say(truncated=False)
                            self._close_line(truncated=False)
                            continue
                        if name in {"line", "silent", "meta", "code", "thought"}:
                            self._close_say(truncated=False)
                            self._close_line(truncated=False)
                            self._enter_top_tag(name, attrs, self_closing)
                            continue
                    self._append_say_text(candidate)
                continue

            lt = text.find("<", idx)
            if lt < 0:
                self._append_say_text(text[idx:])
                return
            if lt > idx:
                self._append_say_text(text[idx:lt])
            self._tag_buf = "<"
            idx = lt + 1

    def _append_say_text(self, text: str) -> None:
        if not text:
            return
        self._unit_say_parts.append(text)
        if self._voice_parser is not None:
            self._emit_voice_events(self._voice_parser.feed(text))

    def _feed_block(self, text: str, *, end_tag: str) -> None:
        close_prefix = (f"</{end_tag}",)
        idx = 0
        n = len(text)
        while idx < n:
            if self._state != f"in_{end_tag}":
                self._feed_current(text[idx:])
                return
            if self._tag_buf:
                ch = text[idx]
                idx += 1
                self._tag_buf += ch
                if not _could_be_tag_prefix(self._tag_buf, close_prefix) or len(self._tag_buf) > 32:
                    flushed = self._tag_buf
                    self._tag_buf = ""
                    self._block_buf.append(flushed[0])
                    if len(flushed) > 1:
                        text = flushed[1:] + text[idx:]
                        idx = 0
                        n = len(text)
                    continue
                if ch == ">":
                    candidate = self._tag_buf
                    self._tag_buf = ""
                    parsed = _parse_open_tag(candidate)
                    if parsed is not None and parsed[0] == f"/{end_tag}":
                        raw_body = "".join(self._block_buf)
                        self._block_buf = []
                        self._finish_block(end_tag, raw_body)
                        self._state = "top"
                        continue
                    self._block_buf.append(candidate)
                continue

            lt = text.find("<", idx)
            if lt < 0:
                self._block_buf.append(text[idx:])
                return
            if lt > idx:
                self._block_buf.append(text[idx:lt])
            self._tag_buf = "<"
            idx = lt + 1

    def _finish_block(self, block_name: str, raw_body: str) -> None:
        if block_name == "meta":
            self._apply_meta_block(raw_body)
        elif block_name == "code":
            cleaned = _strip_outer_code_fence(raw_body)
            if cleaned:
                self.code_snippet = f"{self.code_snippet}\n\n{cleaned}" if self.code_snippet else cleaned
        elif block_name == "thought":
            cleaned = raw_body.strip()
            if cleaned:
                self.thought = f"{self.thought}\n{cleaned}" if self.thought else cleaned
        # `in_silent` has no payload body to retain.

    def _feed_plain_fallback(self, text: str) -> None:
        idx = 0
        n = len(text)
        while idx < n:
            if self._state != "plain_fallback":
                self._feed_current(text[idx:])
                return
            if self._tag_buf:
                ch = text[idx]
                idx += 1
                self._tag_buf += ch
                if not _could_be_tag_prefix(self._tag_buf, _TOP_TAG_PREFIXES) or len(
                    self._tag_buf
                ) > _MAX_TAG_HEAD_CHARS:
                    flushed = self._tag_buf
                    self._tag_buf = ""
                    self._emit_display_text(flushed[0])
                    if len(flushed) > 1:
                        text = flushed[1:] + text[idx:]
                        idx = 0
                        n = len(text)
                    continue
                if ch == ">":
                    candidate = self._tag_buf
                    self._tag_buf = ""
                    parsed = _parse_open_tag(candidate)
                    if parsed is not None:
                        name, attrs, self_closing = parsed
                        if name in {"line", "silent", "meta", "code", "thought"}:
                            self._enter_top_tag(name, attrs, self_closing)
                            continue
                    self._emit_display_text(candidate)
                continue

            lt = text.find("<", idx)
            if lt < 0:
                self._emit_display_text(text[idx:])
                return
            if lt > idx:
                self._emit_display_text(text[idx:lt])
            self._tag_buf = "<"
            idx = lt + 1

    def _feed_current(self, text: str) -> None:
        if not text:
            return
        if self._state == "init":
            self._init_buf += text
            self._process_init()
        elif self._state == "top":
            self._feed_top(text)
        elif self._state == "in_line":
            self._feed_in_line(text)
        elif self._state == "in_say":
            self._feed_in_say(text)
        elif self._state == "in_meta":
            self._feed_block(text, end_tag="meta")
        elif self._state == "in_code":
            self._feed_block(text, end_tag="code")
        elif self._state == "in_thought":
            self._feed_block(text, end_tag="thought")
        elif self._state == "in_silent":
            self._feed_block(text, end_tag="silent")
        elif self._state == "plain_fallback":
            self._feed_plain_fallback(text)

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        if not chunk:
            return []
        self._events = []
        self._feed_current(chunk)
        return self._events

    def finish(self, *, include_incomplete_remainder: bool = True) -> list[dict[str, Any]]:
        if self._finished:
            return []
        self._finished = True
        self._events = []

        if self._state == "init" and self._init_buf:
            stripped = self._init_buf.lstrip(" \t\r\n\ufeff")
            self._init_buf = ""
            if stripped and stripped[0] == "<" and _could_be_tag_prefix(stripped, _TOP_TAG_PREFIXES):
                self._state = "top"
                self._feed_top(stripped)
            elif stripped:
                self._switch_to_plain_fallback(stripped)

        if self._state == "in_line":
            # Drop a partial trailing protocol tag (e.g. truncated `</li` or `<sa`),
            # but keep genuine prose angle brackets.
            if self._tag_buf and not _could_be_tag_prefix(self._tag_buf, _INLINE_TAG_PREFIXES):
                self._emit_display_text(self._tag_buf)
            self._tag_buf = ""
            self._close_line(truncated=True)
        elif self._state == "in_say":
            self._tag_buf = ""
            self._close_line(truncated=True)
        elif self._state in {"in_meta", "in_code", "in_thought", "in_silent"}:
            block_name = self._state[3:]
            raw_body = "".join(self._block_buf)
            self._block_buf = []
            self._tag_buf = ""
            self._finish_block(block_name, raw_body)
            self._state = "top"

        elif self._state == "plain_fallback" and self._tag_buf:
            if not _could_be_tag_prefix(self._tag_buf, _TOP_TAG_PREFIXES):
                self._emit_display_text(self._tag_buf)
            self._tag_buf = ""

        self.complete = True
        tail_events = [
            event
            for event in self._text_parser.finish()
            if str(event.get("type") or "") == "speech_segment"
        ]
        if not include_incomplete_remainder:
            tail_events = [
                event for event in tail_events if speech_segment_has_terminal_boundary(event.get("text"))
            ]
        for event in tail_events:
            tagged = {**event, "index": self._speech_index, "speech_protocol": PROTOCOL}
            self._speech_index += 1
            self._events.append(tagged)
            seg = str(event.get("text") or "").strip()
            if seg:
                self._delivered_speech_segments.append(seg)
        return self._events

    def snapshot_units(self) -> list[dict[str, Any]]:
        units = list(self.units)
        if self._unit_open:
            text = "".join(self._unit_text_parts)
            say_value = "".join(self._unit_spoken_committed) or None if self._unit_has_say else None
            unit: dict[str, Any] = {
                "text": text,
                "say": say_value,
                "style": self._unit_style,
                **_emotion_metadata(self._unit_emotion),
            }
            if self._unit_attrs:
                unit["attrs"] = dict(self._unit_attrs)
            units.append(unit)
        return units

    def to_payload(self) -> dict[str, Any] | None:
        """Build the normalized internal reply dict consumed by downstream normalization."""
        if not self._finished:
            self.finish()
        plain_text = "".join(self._plain_parts).strip()
        if self.used_markup:
            payload: dict[str, Any] = dict(self.meta)
            if self.thought and not payload.get("thought"):
                payload["thought"] = self.thought
            if self.code_snippet and not payload.get("code_snippet"):
                payload["code_snippet"] = self.code_snippet
            if self.units:
                units = list(self.units)
                if plain_text:
                    units.insert(0, {"text": plain_text, "say": None, "style": ""})
                first_emotion = next(
                    (u.get("emotion") for u in units if isinstance(u.get("emotion"), str) and u.get("emotion")),
                    "",
                )
                payload["emotion"] = first_emotion or str(payload.get("emotion") or "").strip() or "normal"
                payload["utterances"] = units
                payload["speech"] = "".join(str(u.get("text") or "") for u in units)
                payload["speech_protocol"] = PROTOCOL
            elif self.deliberate_silence and not plain_text:
                payload["emotion"] = str(payload.get("emotion") or "").strip() or "normal"
                payload["utterances"] = []
                payload["speech"] = ""
                payload["speech_protocol"] = PROTOCOL
                payload["_deliberate_silence"] = True
            elif plain_text:
                payload["emotion"] = str(payload.get("emotion") or "").strip() or "normal"
                payload["speech"] = plain_text
                payload["utterances"] = [{"text": plain_text, "say": None, "style": ""}]
                payload["speech_protocol"] = PROTOCOL
                payload["_markup_plain_fallback"] = True
            else:
                payload.setdefault("emotion", "normal")
                payload.setdefault("speech", "")
            return payload

        if not plain_text:
            return None
        return {
            "emotion": "normal",
            "speech": plain_text,
            "utterances": [{"text": plain_text, "say": None, "style": ""}],
            "speech_protocol": PROTOCOL,
            "_markup_plain_fallback": True,
        }


def parse_character_markup(raw_text: str, *, expect_voice: bool = False) -> dict[str, Any] | None:
    """Parse a complete character markup reply into the normalized internal dict."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None
    stream = LineMarkupStream(expect_voice=expect_voice)
    stream.feed(raw_text)
    stream.finish()
    return stream.to_payload()


def looks_like_character_markup(raw_text: str) -> bool:
    """Quick structural check for `<line>` / `<silent/>` / `<meta>` / `<code>` / `<thought>`."""
    if not isinstance(raw_text, str):
        return False
    stripped = _strip_outer_code_fence(raw_text).lstrip(" \t\r\n\ufeff").lower()
    return any(stripped.startswith(prefix) for prefix in _TOP_TAG_PREFIXES)


__all__ = [
    "MARKUP_PROTOCOL",
    "LineMarkupStream",
    "completed_tool_preface_text",
    "extract_markup_preface_text",
    "looks_like_character_markup",
    "parse_character_markup",
    "speech_segment_has_terminal_boundary",
]
