"""Private provider state, attached only to the assistant message that produced it.

The host owns message order; adapters own opaque signed/encrypted wire blocks.
Replay is permitted only for the same route and exactly the same tool batch.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Literal

FIELD = "_provider_continuation"
RESULT_FIELD = "_native_provider_continuation"
HISTORY_REASONING_FIELD = "_closed_tool_reasoning_replay"


@dataclass(frozen=True, slots=True)
class ClosedProviderMessage:
    """Process-only host carrier; never interpreted from model or user JSON."""

    state: dict = field(repr=False)
    final_content: str | None = field(default=None, repr=False)

    def matches(self, message: dict) -> bool:
        return (message.get("role") == "assistant"
                and batch(message) == self.state["calls"]
                and (self.final_content is None or message.get("content") == self.final_content))


class ProviderContinuationError(ValueError):
    """A local integrity rejection, with no provider HTTP/transport evidence."""

    def __init__(self, reason: Literal["provider_continuation_batch_changed", "provider_continuation_route_changed"]):
        self.reason = reason
        super().__init__(reason)


def plain(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if hasattr(value, "__dict__"):
        return plain(vars(value))
    return value


def route(bundle: Any) -> str:
    client = getattr(bundle, "client", bundle)
    identity = [getattr(client, "_akane_protocol", getattr(client, "protocol", "")),
                str(getattr(client, "base_url", "")), str(getattr(bundle, "model", "")),
                str(getattr(client, "api_key", ""))]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def batch(message: dict) -> list[dict]:
    calls = message.get("tool_calls")
    if not isinstance(calls, list):
        calls = [{"id": b.get("id"), "function": {"name": b.get("name"), "arguments": b.get("input", {})}}
                 for b in message.get("content", []) if isinstance(b, dict) and b.get("type") == "tool_use"] \
            if isinstance(message.get("content"), list) else []
    result = []
    for call in calls:
        fn = call.get("function", {})
        args = fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                pass
        result.append({"id": call.get("id"), "name": fn.get("name"), "arguments": args})
    return result


def capture(response: Any, *, bundle: Any, calls: list[dict], extras: dict | None = None,
            chat_reasoning: dict | None = None, completed: bool = False) -> dict:
    """Capture adapter-native blocks after the complete response/stream."""
    client = getattr(bundle, "client", bundle)
    protocol = getattr(client, "_akane_protocol", getattr(client, "protocol", ""))
    expected = [{"id": c.get("_tool_invocation_id"),
                 "name": c.get("_tool_model_name") or c.get("type"),
                 "arguments": deepcopy(c.get("_tool_model_arguments", {}))} for c in calls]
    content = plain(getattr(response, "provider_content", None))
    data = {}
    if (protocol in {"gemini", "anthropic", "responses"} and isinstance(content, list) and content
            and all(isinstance(block, dict) for block in content)
            and native_call_ids(content, protocol) == [call["id"] for call in expected]):
        if calls or completed and has_native_reasoning(content, protocol):
            data[protocol] = content
    if protocol == "openai" and calls and extras:
        data["openai"] = deepcopy(extras)
    if protocol in {"openai", "ollama"} and chat_reasoning and completed:
        data["chat_reasoning"] = deepcopy(chat_reasoning)
    if not data:
        return {}
    state = {"route": route(bundle), "calls": expected, "data": data}
    if completed:
        state["closed_reasoning_candidate"] = True
    return state


def native_call_ids(content: list[dict], protocol: str) -> list:
    if protocol == "gemini":
        return [part["functionCall"].get("id") for part in content if isinstance(part.get("functionCall"), dict)]
    if protocol == "anthropic":
        return [block.get("id") for block in content if block.get("type") == "tool_use"]
    return [item.get("call_id") or item.get("id") for item in content if item.get("type") == "function_call"]


def has_native_reasoning(content: list[dict], protocol: str) -> bool:
    if protocol == "gemini":
        return any(part.get("thought") is True or part.get("thoughtSignature") for part in content)
    if protocol == "anthropic":
        return any(block.get("type") in {"thinking", "redacted_thinking"} for block in content)
    return any(item.get("type") == "reasoning" for item in content)


def safe_for_history(state: dict, redact: Any) -> bool:
    """Reject a clear-text secret without changing any signed provider block."""
    data = state.get("data") or {}
    chat = data.get("chat_reasoning") or {}
    texts = [chat.get(key) for key in ("reasoning", "reasoning_text", "reasoning_content")]
    for detail in chat.get("reasoning_details", ()):
        texts.extend((detail.get("text"), detail.get("summary")))
    texts.extend(part.get("text") for part in data.get("gemini", ()))
    for block in data.get("anthropic", ()):
        texts.extend((block.get("thinking"), block.get("text")))
    for item in data.get("responses", ()):
        texts.extend(part.get("text") for part in (item.get("summary") or []) + (item.get("content") or [])
                     if isinstance(part, dict))
    return all(redact(text) == text for text in texts if isinstance(text, str) and text)


def overlay(message: dict, states: dict | None, *, sanitize: Any = None) -> dict:
    calls = batch(message)
    if not calls:
        return message
    state = (states or {}).get(str(calls[0].get("id") or ""))
    if not state or not state.get("data"):
        return message
    if callable(sanitize):
        aligned = align(state, sanitize)
        if aligned is not state:
            # Parallel calls share one carrier. Cache its durable comparison
            # once so history rebuilds do not reclean every earlier batch.
            for call in state.get("calls", []):
                identity = str(call.get("id") or "")
                if states.get(identity) is state:
                    states[identity] = aligned
            state = aligned
    if calls != state.get("calls"):
        raise ProviderContinuationError("provider_continuation_batch_changed")
    return {**message, FIELD: deepcopy(state)}


def align(state: Any, sanitize: Any) -> Any:
    """Cache the host-sanitized batch without changing provider replay data.

    MemCore stores scrubbed arguments; signed provider replay needs the original
    data. Native blocks already carry those arguments; OpenAI-compatible signed
    calls retain originals separately only when the host actually changed them.
    """

    if not isinstance(state, dict) or not callable(sanitize):
        return state
    if state.get("_host_aligned"):
        return state
    calls = state.get("calls")
    if not isinstance(calls, list):
        return state
    aligned: list[Any] = []
    for call in calls:
        if not isinstance(call, dict):
            aligned.append(call)
            continue
        arguments = call.get("arguments")
        sanitized = sanitize(deepcopy(arguments))
        if sanitized != arguments:
            call = {**call, "arguments": sanitized}
        aligned.append(call)
    result = {**state, "calls": aligned, "_host_aligned": True}
    if aligned != calls and (state.get("data", {}).get("openai") or state.get("data", {}).get("chat_reasoning")):
        result["wire_calls"] = calls
    return result


def carry(source: dict, target: dict, *, bundle: Any = None) -> dict:
    state = source.get(FIELD)
    if not isinstance(state, dict):
        return target
    if batch(target) != state.get("calls"):
        raise ProviderContinuationError("provider_continuation_batch_changed")
    if bundle is not None and state.get("route") != route(bundle):
        raise ProviderContinuationError("provider_continuation_route_changed")
    return {**target, FIELD: deepcopy(state)}


def for_route(message: Any, *, bundle: Any) -> Any:
    """Keep semantic history when a new request selects another model route."""
    state = message.get(FIELD) if isinstance(message, dict) else None
    if not isinstance(state, dict):
        return message
    if batch(message) != state.get("calls"):
        raise ProviderContinuationError("provider_continuation_batch_changed")
    if state.get("route") != route(bundle):
        return public_message(message)
    return message


def wire_data(message: dict, protocol: str) -> Any:
    state = message.get(FIELD)
    if not isinstance(state, dict):
        return None
    if batch(message) != state.get("calls"):
        raise ProviderContinuationError("provider_continuation_batch_changed")
    return deepcopy(state.get("data", {}).get(protocol))


def public_message(message: dict) -> dict:
    result = deepcopy(message)
    result.pop(FIELD, None)
    result.pop("reasoning_content", None)
    result.pop(HISTORY_REASONING_FIELD, None)
    return result


def chat_wire_message(message: dict) -> dict:
    result = deepcopy(message)
    extras = wire_data(message, "openai") or {}
    state = result.pop(FIELD, {})
    reasoning = state.get("data", {}).get("chat_reasoning") or {}
    result.update(deepcopy(reasoning))
    originals = {
        original.get("id"): original.get("arguments")
        for original, projected in zip(state.get("wire_calls", []), state.get("calls", []))
        if original.get("arguments") != projected.get("arguments")
    } if extras or reasoning else {}
    for call in result.get("tool_calls", []):
        if call.get("id") in originals:
            arguments = originals[call["id"]]
            call["function"]["arguments"] = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
        if call.get("id") in extras:
            call["extra_content"] = deepcopy(extras[call["id"]])
    return result


def collect_chat_extras(value: Any, target: dict, reasoning: dict | None = None) -> None:
    """Index stream extensions independently; signatures can arrive late."""
    raw = plain(value)
    for choice in (raw.get("choices") or [])[:1] if isinstance(raw, dict) else []:
        message = choice.get("delta") or choice.get("message") or {}
        if reasoning is not None:
            _collect_chat_reasoning(message, reasoning, streaming=bool(choice.get("delta")))
        for i, call in enumerate(message.get("tool_calls") or []):
            key = call.get("index", i)
            entry = target.setdefault(key, {})
            if call.get("id"):
                entry["id"] = call["id"]
            extra = call.get("extra_content")
            if isinstance(extra, dict) and isinstance(extra.get("google"), dict):
                signature = extra["google"].get("thought_signature")
                if isinstance(signature, str):
                    entry["extra"] = {"google": {"thought_signature": signature}}


def chat_extras(target: dict) -> dict:
    return {v["id"]: v["extra"] for v in target.values() if v.get("id") and v.get("extra")}


def _collect_chat_reasoning(message: dict, target: dict, *, streaming: bool) -> None:
    for field_name in ("reasoning_content", "reasoning", "reasoning_text", "reasoning_opaque"):
        value = message.get(field_name)
        if isinstance(value, str) and value:
            target[field_name] = target.get(field_name, "") + value
    for detail in message.get("reasoning_details") or ():
        if not isinstance(detail, dict):
            continue
        details = target.setdefault("reasoning_details", [])
        previous = details[-1] if details else {}
        kind = detail.get("type")
        field_name = {"reasoning.text": "text", "reasoning.summary": "summary", "summary": "summary"}.get(kind)
        if (streaming and field_name and previous.get("type") == kind
                and all(key not in previous or key not in detail or previous[key] == detail[key]
                        for key in ("id", "index", "format", "signature"))):
            details[-1] = {**previous, **detail, field_name: (previous.get(field_name) or "") + (detail.get(field_name) or "")}
        else:
            details.append(detail)
