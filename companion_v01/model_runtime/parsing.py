"""JSON extraction, recovery and memory annotation provenance."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from memcore import memory_metadata_has_signal as memcore_metadata_has_signal
from services import provider_continuation as continuation

from ..tools.protocol.invocation import (
    NATIVE_REASONING_CONTENT_FIELD, NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD,
    TOOL_CAPABILITY_SELECTION_FIELD, TOOL_EXECUTION_RECEIPT_FIELD, TOOL_EXECUTION_RECEIPTS_FIELD,
)

JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

_JSON_FENCE_PREFIXES = {"", "```", "```json"}


def strip_body_provider_state(payload: dict[str, Any]) -> dict[str, Any]:
    """A parsed response body cannot mint provider carriers or host authority."""
    private_fields = {
        NATIVE_TOOL_CALL_FIELD, NATIVE_TOOL_CALLS_FIELD, NATIVE_REASONING_CONTENT_FIELD,
        continuation.RESULT_FIELD, TOOL_CAPABILITY_SELECTION_FIELD,
        TOOL_EXECUTION_RECEIPT_FIELD, TOOL_EXECUTION_RECEIPTS_FIELD,
    }
    return {key: value for key, value in payload.items() if key not in private_fields}


@dataclass(frozen=True)
class JSONStructureFacts:
    """Facts of this response document, computed at its parse boundary."""

    external_text: bool = False


def _skip_json_ws(text: str, start: int) -> int:
    index = start
    while index < len(text) and text[index] in " \t\r\n":
        index += 1
    return index


def _json_structure_tokens(text: str):
    """Yield structural boundaries outside quoted strings, including damaged JSON."""
    depth = 0
    in_string = False
    escaped = False
    string_start = 0
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
                yield '"', string_start, index + 1, depth
            continue
        if char == '"' and depth:
            in_string = True
            string_start = index
        elif char in "{[":
            yield char, index, index + 1, depth
            depth += 1
        elif char in "}]":
            depth = max(0, depth - 1)
            yield char, index, index + 1, depth
        elif char in ":,":
            yield char, index, index + 1, depth


def _external_text_from_tokens(text: str, tokens) -> bool:
    decoder = json.JSONDecoder()
    for token, start, _end, depth in tokens:
        if token != "{" or depth:
            continue
        try:
            payload, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            prefix = text[:start].strip().lower()
            suffix = text[end:].strip().lower()
            return prefix not in _JSON_FENCE_PREFIXES or suffix not in {"", "```"}
    return False


def json_structure_facts(raw: Any) -> JSONStructureFacts:
    """Decode a complete document once; share boundary tokens for damaged JSON."""
    text = str(raw or "").strip()
    if not text:
        return JSONStructureFacts()
    try:
        payload = json.loads(text)
    except ValueError:
        tokens = tuple(_json_structure_tokens(text))
        return JSONStructureFacts(
            external_text=_external_text_from_tokens(text, tokens),
        )
    return JSONStructureFacts(
        external_text=not isinstance(payload, dict),
    )


def json_has_external_text(raw: Any) -> bool:
    """Recognize real prose around JSON without treating a truncated root as prose."""
    text = str(raw or "").strip()
    if not text:
        return False
    try:
        return not isinstance(json.loads(text), dict)
    except ValueError:
        return _external_text_from_tokens(text, _json_structure_tokens(text))


def document_facts(result: Any) -> JSONStructureFacts:
    """Read the structural fields supplied by the model call result contract."""
    return JSONStructureFacts(
        external_text=result.external_text,
    )


def speech_confirmed_in_raw(raw: Any, speech: Any) -> bool:
    """Match recovered speech across JSON escape forms, including escaped slashes."""
    text = str(speech or "").strip()
    raw_text = str(raw or "")
    if not text or not raw_text.strip():
        return False
    candidates = {
        json.dumps(text, ensure_ascii=False)[1:-1],
        json.dumps(text, ensure_ascii=True)[1:-1],
    }
    return any(candidate and candidate in raw_text for candidate in candidates) or any(
        candidate and candidate.replace("\\/", "/") in raw_text.replace("\\/", "/") for candidate in candidates
    )


def _memory_metadata_truth(
    payload: Any,
    *,
    accepted_status: str,
    require_signal: bool = False,
) -> tuple[str, bool]:
    """Describe annotation provenance without changing reply delivery.

    Model JSON may legitimately contain an empty metadata object. Host fallback
    and recovery objects, however, only count as host annotations when they
    carry an actual memory signal; their template defaults must not masquerade
    as accepted model output.
    """

    if not isinstance(payload, dict) or "memory_metadata" not in payload:
        return "missing", False
    metadata = payload.get("memory_metadata")
    if not isinstance(metadata, dict):
        return "invalid", True
    if require_signal and not _memory_metadata_has_signal(metadata):
        return "missing", True
    return accepted_status, True


def _memory_metadata_has_signal(metadata: dict[str, Any]) -> bool:
    return memcore_metadata_has_signal(metadata)


class JSONParsingMixin:
    """Methods use the state initialized by LLMRuntime."""

    def _skip_json_ws(self, text: str, start: int) -> int:
        return _skip_json_ws(text, start)

    def _find_json_value_end(self, text: str, start: int) -> int | None:
        depth = 0
        in_string = False
        escape_pending = False
        for idx in range(int(start), len(text)):
            char = text[idx]
            if in_string:
                if escape_pending:
                    escape_pending = False
                elif char == "\\":
                    escape_pending = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
                continue
            if char in "{[":
                depth += 1
                continue
            if char in "}]":
                depth -= 1
                if depth == 0:
                    return idx + 1
                if depth < 0:
                    return None
        return None

    def _extract_json(self, text: str) -> dict[str, Any] | None:
        raw = str(text or "").strip()
        if not raw:
            return None
        try:
            payload = json.loads(raw)
            return payload if isinstance(payload, dict) else None
        except Exception:
            pass
        parsed = self._extract_first_json_object(raw)
        if isinstance(parsed, dict):
            return parsed
        match = JSON_RE.search(raw)
        if not match:
            repaired = self._repair_json(raw)
            return repaired
        try:
            payload = json.loads(match.group(0))
            return payload if isinstance(payload, dict) else None
        except Exception:
            repaired = self._repair_json(match.group(0))
            return repaired

    def _repair_json(self, text: str) -> dict[str, Any] | None:
        try:
            import json_repair

            repaired = json_repair.repair_json(text, return_objects=True)
            return repaired if isinstance(repaired, dict) else None
        except Exception:
            return None

    def _extract_first_json_object(self, text: str) -> dict[str, Any] | None:
        raw = str(text or "")
        decoder = json.JSONDecoder()
        for match in re.finditer(r"\{", raw):
            start = match.start()
            prefix = raw[:start].rstrip()
            if prefix and prefix[-1] in {":", "[", ","}:
                continue
            try:
                payload, _end = decoder.raw_decode(raw[start:])
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return payload
        return None
