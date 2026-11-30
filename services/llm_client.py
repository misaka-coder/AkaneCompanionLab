import json
import hashlib
import re
import uuid
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import urlparse

import httpx
import requests
from openai import OpenAI, DefaultHttpxClient

from .gemini_native_client import GeminiNativeCompatClient
from .provider_continuation import wire_data
from .internal_stream_observation import internal_stream_event, observe_httpx_response, current_internal_stream


ANTHROPIC_DEFAULT_MAX_TOKENS = 4096


def normalize_api_protocol(protocol: str = "", base_url: str = "") -> str:
    explicit = str(protocol or "").strip().lower()
    if explicit in {"openai", "responses", "anthropic", "gemini", "ollama"}:
        return explicit

    lowered = str(base_url or "").strip().lower()
    if "/claude" in lowered or "anthropic" in lowered:
        return "anthropic"
    if "11434" in lowered or "ollama" in lowered:
        return "ollama"
    if "generativelanguage.googleapis.com" in lowered:
        return "gemini"
    return "openai"


def normalize_base_url(*, protocol: str, base_url: str) -> str:
    normalized = str(base_url or "").strip().rstrip("/")
    if protocol == "ollama":
        normalized = normalized or "http://127.0.0.1:11434"
        if not normalized.endswith("/v1"):
            normalized = f"{normalized}/v1"
    elif protocol == "responses" and normalized and not normalized.endswith("/v1"):
        normalized = f"{normalized}/v1"
    return normalized


def opencode_go_session_headers(base_url: str, session_scope: str) -> dict[str, str]:
    """Return OpenCode Go's required stable, opaque session routing header."""
    parsed = urlparse(str(base_url or "").strip())
    path = str(parsed.path or "").rstrip("/").lower()
    if (str(parsed.hostname or "").lower() != "opencode.ai"
            or not (path == "/inference/go" or path.startswith("/inference/go/"))):
        return {}
    scope = str(session_scope or "").strip()
    if not scope:
        return {}
    digest = hashlib.sha256(scope.encode("utf-8", errors="ignore")).hexdigest()[:32]
    return {"x-opencode-session": f"ses_{digest}"}


def build_llm_client(
    *,
    api_key: str,
    base_url: str,
    timeout: float = 60.0,
    max_retries: int = 0,
    protocol: str = "auto",
):
    resolved = normalize_api_protocol(protocol=protocol, base_url=base_url)
    if resolved == "anthropic":
        return AnthropicCompatClient(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
        )
    if resolved == "gemini":
        return GeminiNativeCompatClient(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
        )
    normalized_base_url = normalize_base_url(protocol=resolved, base_url=base_url)
    # OpenAI SDK raises on empty api_key at construction time, which would crash
    # the backend before the user has a chance to configure credentials via the
    # control center. Use a placeholder so the client can be built; actual API
    # calls will still fail with an auth error if no real key is provided.
    default_headers = None
    if str(urlparse(normalized_base_url).hostname or "").strip().lower() == "opencode.ai":
        default_headers = {"User-Agent": "Mozilla/5.0 AkaneCompanionLab/1.0"}
    if isinstance(timeout, httpx.Timeout):
        client_timeout: float | httpx.Timeout = timeout
    else:
        timeout_value = max(0.001, float(timeout or 60.0))
        client_timeout = httpx.Timeout(
            timeout_value,
            connect=min(30.0, timeout_value),
            pool=min(30.0, timeout_value),
        )
    client = OpenAI(
        api_key=str(api_key or "").strip() or ("ollama" if resolved == "ollama" else "not-configured"),
        base_url=normalized_base_url,
        timeout=client_timeout,
        max_retries=max_retries,
        default_headers=default_headers,
        http_client=DefaultHttpxClient(event_hooks={"response": [observe_httpx_response]}),
    )
    try:
        setattr(client, "_akane_protocol", resolved)
    except Exception:
        pass
    return client


class AnthropicCompatClient:
    def __init__(self, *, api_key: str, base_url: str, timeout: float = 60.0, max_retries: int = 0):
        self.api_key = str(api_key or "").strip()
        self.base_url = str(base_url or "").strip()
        self.timeout = float(timeout or 60.0)
        self.max_retries = int(max_retries or 0)
        self.protocol = "anthropic"
        self.chat = _AnthropicChat(self)


class _AnthropicChat:
    def __init__(self, client: AnthropicCompatClient):
        self.completions = _AnthropicCompletions(client)


class _AnthropicCompletions:
    def __init__(self, client: AnthropicCompatClient):
        self._client = client

    def create(self, **kwargs):
        endpoint = _anthropic_messages_endpoint(self._client.base_url)
        payload = _build_anthropic_payload(kwargs)
        stream = bool(kwargs.get("stream"))
        timeout_value = max(0.001, float(kwargs.get("timeout", self._client.timeout) or self._client.timeout))
        headers = {
            "content-type": "application/json",
            "x-api-key": self._client.api_key,
            "anthropic-version": "2023-06-01",
        }
        extra_headers = kwargs.get("extra_headers")
        if isinstance(extra_headers, dict):
            headers.update({str(key): str(value) for key, value in extra_headers.items()})

        response = requests.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=(min(30.0, timeout_value), timeout_value),
            stream=stream,
        )
        response.encoding = "utf-8"
        _raise_for_status(response)
        if stream:
            internal_stream_event("headers")
            return _AnthropicStream(response=response, model=payload["model"])
        return _build_openai_style_response(response.json(), payload["model"])


class _AnthropicStream:
    def __init__(self, *, response: requests.Response, model: str):
        self._response = response
        self._model = model
        self.model = model
        self.usage = None
        self.protocol_completed = False
        self._usage_fields = {}
        self.provider_content = []
        self._blocks = {}
        self._json_parts = {}
        self._closed = False
        self._observation = current_internal_stream()

    def __iter__(self):
        event_name = ""
        data_lines = []
        try:
            read_options = {"chunk_size": 1} if current_internal_stream() is not None else {}
            for raw_line in self._response.iter_lines(decode_unicode=False, **read_options):
                internal_stream_event("protocol")
                if raw_line is None:
                    continue
                if isinstance(raw_line, bytes):
                    line = raw_line.decode("utf-8", errors="replace").strip()
                else:
                    line = str(raw_line).strip()
                if not line:
                    self._capture_content(event_name, data_lines)
                    if event_name in {"message_start", "message_delta"} and data_lines:
                        self._capture_stream_usage(data_lines)
                    chunk = _chunk_from_sse_event(event_name, data_lines, self._model)
                    if chunk is not None:
                        yield chunk
                    event_name = ""
                    data_lines = []
                    continue
                if line.startswith("event:"):
                    event_name = line.split(":", 1)[1].strip()
                    continue
                if line.startswith("data:"):
                    data_lines.append(line.split(":", 1)[1].strip())
                elif line.startswith(":"):
                    internal_stream_event("heartbeat")

            if data_lines:
                self._capture_content(event_name, data_lines)
                if event_name in {"message_start", "message_delta"}:
                    self._capture_stream_usage(data_lines)
                chunk = _chunk_from_sse_event(event_name, data_lines, self._model)
                if chunk is not None:
                    yield chunk
        finally:
            self.close()

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._response.close()
            finally:
                if self._observation is not None:
                    self._observation.event("closed")

    def _capture_content(self, event_name, lines):
        if event_name == "ping":
            internal_stream_event("heartbeat")
        if not lines:
            return
        payload = json.loads("\n".join(lines))
        if event_name == "message_stop" and payload.get("type") == "message_stop":
            self.protocol_completed = True
            internal_stream_event("terminal")
        if event_name == "error" and current_internal_stream() is not None:
            raise RuntimeError("anthropic_stream_failed")
        if event_name == "content_block_start" and (payload.get("content_block") or {}).get("type") == "tool_use":
            internal_stream_event("tool")
        if event_name == "content_block_delta" and (payload.get("delta") or {}).get("type") == "input_json_delta":
            # A provider may omit the start event. A parameter fragment is
            # already tool intent; maintenance must reject it before normal
            # Chat adaptation discards this raw Anthropic-only event shape.
            internal_stream_event("tool")
        if event_name == "content_block_delta" and (payload.get("delta") or {}).get("type") == "thinking_delta":
            internal_stream_event("reasoning")
        index = payload.get("index", 0)
        if event_name == "content_block_start":
            self._blocks[index] = deepcopy(payload.get("content_block") or {})
        elif event_name == "content_block_delta" and index in self._blocks:
            delta = payload.get("delta") or {}
            kind = delta.get("type")
            field = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}.get(kind)
            if field:
                self._blocks[index][field] = self._blocks[index].get(field, "") + delta.get(field, "")
            elif kind == "input_json_delta":
                self._json_parts[index] = self._json_parts.get(index, "") + delta.get("partial_json", "")
        elif event_name == "content_block_stop" and index in self._json_parts:
            self._blocks[index]["input"] = json.loads(self._json_parts[index])
        self.provider_content = [deepcopy(self._blocks[k]) for k in sorted(self._blocks)]

    def _capture_stream_usage(self, data_lines: list) -> None:
        try:
            payload = json.loads("\n".join(data_lines).strip())
            message = payload.get("message") or {}
            self.model = message.get("model") or self.model
            self._usage_fields.update(message.get("usage") or payload.get("usage") or {})
            self.usage = _anthropic_usage(self._usage_fields)
        except Exception:
            pass


def _anthropic_messages_endpoint(base_url: str) -> str:
    clean = str(base_url or "").strip().rstrip("/")
    if clean.endswith("/v1/messages"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/messages"
    return f"{clean}/v1/messages"


def _build_anthropic_payload(kwargs: dict) -> dict:
    raw_messages = kwargs.get("messages") or []
    system_text, messages = _convert_messages(raw_messages)
    system_extra_blocks = [
        str(b or "").strip() for b in (kwargs.get("system_extra_blocks") or []) if str(b or "").strip()
    ]
    payload = {
        "model": kwargs.get("model", ""),
        "messages": messages,
        "max_tokens": int(
            kwargs.get("max_tokens") or kwargs.get("max_completion_tokens") or ANTHROPIC_DEFAULT_MAX_TOKENS
        ),
    }
    max_system_cache_blocks = 4
    system_blocks = []
    if system_text:
        system_blocks.append(_build_system_text_block(system_text, cache_enabled=max_system_cache_blocks > 0))
        max_system_cache_blocks -= 1
    for extra in system_extra_blocks:
        system_blocks.append(_build_system_text_block(extra, cache_enabled=max_system_cache_blocks > 0))
        max_system_cache_blocks -= 1
    if system_blocks:
        payload["system"] = system_blocks

    if "temperature" in kwargs and kwargs.get("temperature") is not None:
        payload["temperature"] = max(0.0, min(1.0, float(kwargs["temperature"])))
    if kwargs.get("top_p") is not None:
        payload["top_p"] = float(kwargs["top_p"])

    stop = kwargs.get("stop")
    if isinstance(stop, str) and stop.strip():
        payload["stop_sequences"] = [stop.strip()]
    elif isinstance(stop, list):
        stop_sequences = [str(item).strip() for item in stop if str(item).strip()]
        if stop_sequences:
            payload["stop_sequences"] = stop_sequences

    if kwargs.get("stream") is not None:
        payload["stream"] = bool(kwargs.get("stream"))

    tools = _convert_openai_tools_to_anthropic_tools(kwargs.get("tools"))
    if tools:
        payload["tools"] = tools
        tool_choice = _convert_anthropic_tool_choice(kwargs.get("tool_choice"))
        if tool_choice:
            payload["tool_choice"] = tool_choice

    extra_body = kwargs.get("extra_body")
    if isinstance(extra_body, dict):
        for key, value in extra_body.items():
            if key not in payload:
                payload[key] = value

    return payload


def _convert_openai_tools_to_anthropic_tools(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    tools = []
    seen = set()
    for raw in value:
        if not isinstance(raw, dict):
            continue
        function = raw.get("function")
        if str(raw.get("type") or "").strip() != "function" or not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()
        if not name or name in seen:
            continue
        input_schema = function.get("parameters")
        if not isinstance(input_schema, dict):
            input_schema = {"type": "object", "additionalProperties": True}
        tool = {
            "name": name,
            "description": str(function.get("description") or "").strip() or f"Call Akane tool {name}.",
            "input_schema": input_schema,
        }
        if bool(function.get("strict")):
            tool["strict"] = True
        tools.append(tool)
        seen.add(name)
    return tools


def _convert_anthropic_tool_choice(value):
    if isinstance(value, dict):
        choice_type = str(value.get("type") or "").strip().lower()
        if choice_type in {"auto", "any", "none"}:
            return {"type": choice_type}
        if choice_type == "tool":
            name = str(value.get("name") or "").strip()
            return {"type": "tool", "name": name} if name else {}
        function = value.get("function")
        if isinstance(function, dict):
            name = str(function.get("name") or "").strip()
            return {"type": "tool", "name": name} if name else {}
        return {}
    raw = str(value or "").strip().lower()
    if raw == "required":
        return {"type": "any"}
    if raw in {"auto", "any", "none"}:
        return {"type": raw}
    return {}


def _build_system_text_block(text: str, *, cache_enabled: bool) -> dict:
    block = {"type": "text", "text": text}
    if cache_enabled:
        block["cache_control"] = {"type": "ephemeral"}
    return block


def _convert_messages(messages: list) -> tuple[str, list]:
    system_parts = []
    converted = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "user") or "user").strip().lower()
        content = item.get("content", "")
        if role in {"system", "developer"}:
            text = _flatten_content_to_text(content)
            if text:
                system_parts.append(text)
            continue
        if role not in {"user", "assistant"}:
            role = "user"
        converted.append(
            {
                "role": role,
                "content": wire_data(item, "anthropic") or _convert_content_blocks(content),
            }
        )
    return "\n".join(part for part in system_parts if part).strip(), converted


def _flatten_content_to_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        chunks = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if str(item.get("type", "")).strip() == "text":
                text = str(item.get("text", "")).strip()
                if text:
                    chunks.append(text)
        return "\n".join(chunks).strip()
    return str(content or "").strip()


def _convert_content_blocks(content):
    if isinstance(content, str):
        return content

    blocks = []
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            block_type = str(item.get("type", "")).strip()
            if block_type == "text":
                blocks.append({"type": "text", "text": str(item.get("text", ""))})
                continue
            if block_type == "image_url":
                image_payload = _convert_image_url_block(item.get("image_url"))
                if image_payload is not None:
                    blocks.append(image_payload)
                continue
            if block_type == "tool_result":
                tool_result = _convert_tool_result_block(item)
                if tool_result is not None:
                    blocks.append(tool_result)
                continue
            if block_type == "tool_use":
                tool_use = _convert_tool_use_block(item)
                if tool_use is not None:
                    blocks.append(tool_use)
        if blocks:
            return blocks
    return _flatten_content_to_text(content)


def _convert_tool_result_block(item: dict):
    tool_use_id = str(item.get("tool_use_id") or item.get("tool_call_id") or "").strip()
    if not tool_use_id:
        return None
    block = {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": str(item.get("content") or ""),
    }
    if bool(item.get("is_error")):
        block["is_error"] = True
    return block


def _convert_tool_use_block(item: dict):
    tool_use_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or "").strip()
    if not tool_use_id or not name:
        return None
    input_value = item.get("input")
    return {
        "type": "tool_use",
        "id": tool_use_id,
        "name": name,
        "input": input_value if isinstance(input_value, dict) else {},
    }


def _convert_image_url_block(image_url_payload):
    if isinstance(image_url_payload, dict):
        url = str(image_url_payload.get("url", "")).strip()
    else:
        url = str(image_url_payload or "").strip()
    if not url:
        return None

    data_match = re.match(r"^data:(image/[A-Za-z0-9.+-]+);base64,(.+)$", url, re.IGNORECASE)
    if data_match:
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": data_match.group(1),
                "data": data_match.group(2),
            },
        }

    return {
        "type": "image",
        "source": {
            "type": "url",
            "url": url,
        },
    }


def _raise_for_status(response: requests.Response) -> None:
    if response.ok:
        return
    message = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message", "")).strip()
            elif error:
                message = str(error).strip()
    except Exception:
        message = response.text.strip()
    raise requests.HTTPError(message or f"Anthropic request failed: HTTP {response.status_code}", response=response)


def _anthropic_usage(usage: dict):
    # Anthropic input_tokens excludes cache reads and writes. Normalize the
    # denominator to total input, matching OpenAI/Gemini usage semantics.
    read = int(usage.get("cache_read_input_tokens", 0) or 0)
    creation = int(usage.get("cache_creation_input_tokens", 0) or 0)
    prompt = int(usage.get("input_tokens", 0) or 0) + read + creation
    completion = int(usage.get("output_tokens", 0) or 0)
    return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion,
                           total_tokens=prompt + completion, cache_read_input_tokens=read,
                           cache_creation_input_tokens=creation,
                           _akane_cache_read_reported=usage.get("cache_read_input_tokens") is not None)


def _build_openai_style_response(payload: dict, model: str):
    text = _extract_anthropic_text(payload)
    raw_content = payload.get("content") or []
    usage = payload.get("usage") or {}
    message_content = raw_content if _anthropic_content_has_tool_use(raw_content) else text
    return SimpleNamespace(
        id=payload.get("id", f"chatcmpl-{uuid.uuid4().hex}"),
        object="chat.completion",
        created=0,
        model=payload.get("model") or model,
        provider_content=deepcopy(raw_content),
        choices=[
            SimpleNamespace(
                index=0,
                finish_reason=_map_finish_reason(payload.get("stop_reason")),
                message=SimpleNamespace(
                    role="assistant",
                    content=message_content,
                    reasoning_content="".join(str(part.get("thinking") or "") for part in raw_content
                        if isinstance(part, dict) and part.get("type") == "thinking"),
                    tool_calls=[],
                ),
            )
        ],
        usage=_anthropic_usage(usage),
    )


def _chunk_from_sse_event(event_name: str, data_lines: list[str], model: str):
    if not data_lines:
        return None
    raw = "\n".join(data_lines).strip()
    if not raw or raw == "[DONE]":
        return None

    payload = json.loads(raw)
    if event_name == "content_block_start":
        block = payload.get("content_block") or {}
        if block.get("type") == "thinking" and block.get("thinking"):
            return _build_stream_chunk(text="", model=model, reasoning=str(block["thinking"]))
        if str(block.get("type") or "").strip() == "tool_use":
            return {
                "type": "content_block_start",
                "index": payload.get("index", 0),
                "content_block": block,
            }
        text = str(block.get("text", "") or "")
        if text:
            return _build_stream_chunk(text=text, model=model)
        return None
    if event_name == "content_block_delta":
        delta = payload.get("delta") or {}
        if delta.get("type") == "thinking_delta" and delta.get("thinking"):
            return _build_stream_chunk(text="", model=model, reasoning=str(delta["thinking"]))
        if str(delta.get("type") or "").strip() == "input_json_delta":
            return {
                "type": "content_block_delta",
                "index": payload.get("index", 0),
                "delta": delta,
            }
        text = str(delta.get("text", "") or "")
        if text:
            return _build_stream_chunk(text=text, model=model)
        return None
    if event_name == "message_delta":
        delta = payload.get("delta") or {}
        finish_reason = _map_finish_reason(delta.get("stop_reason"))
        return _build_stream_chunk(text="", model=model, finish_reason=finish_reason)
    return None


def _build_stream_chunk(text: str, model: str, finish_reason=None, reasoning: str = ""):
    return SimpleNamespace(
        id=f"chatcmpl-{uuid.uuid4().hex}",
        object="chat.completion.chunk",
        created=0,
        model=model,
        choices=[
            SimpleNamespace(
                index=0,
                delta=SimpleNamespace(content=text, reasoning_content=reasoning or None),
                finish_reason=finish_reason,
            )
        ],
    )


def _extract_anthropic_text(payload: dict) -> str:
    parts = []
    for item in payload.get("content") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("type", "")).strip() == "text":
            parts.append(str(item.get("text", "")))
    return "".join(parts).strip()


def _anthropic_content_has_tool_use(content) -> bool:
    if not isinstance(content, list):
        return False
    return any(isinstance(item, dict) and str(item.get("type") or "").strip() == "tool_use" for item in content)


def _map_finish_reason(stop_reason):
    mapping = {
        "end_turn": "stop",
        "max_tokens": "length",
        "stop_sequence": "stop",
        "tool_use": "tool_calls",
    }
    return mapping.get(str(stop_reason or "").strip(), None)
