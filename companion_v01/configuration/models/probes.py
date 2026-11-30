"""Run the original model-list, reasoning and real-image connection probes."""
from __future__ import annotations

from typing import Any
import requests
from services.llm_client import build_llm_client, opencode_go_session_headers
from .contracts import ModelServiceSettings
from .providers import normalize_provider_model_id
from .parsing import validate_model_service_settings


def probe_model_ids(settings: ModelServiceSettings) -> list[str]:
    validate_model_service_settings(settings, require_model=False)
    if settings.protocol == "anthropic":
        endpoint = _anthropic_models_endpoint(settings.base_url)
        headers = {
            "x-api-key": settings.api_key,
            "anthropic-version": "2023-06-01",
            **opencode_go_session_headers(settings.base_url, f"models:{settings.base_url}"),
        }
        response = requests.get(
            endpoint,
            headers=headers,
            timeout=settings.timeout_seconds,
        )
        _raise_provider_error(response)
        payload = response.json()
        return _model_ids_from_payload(payload)

    client = build_llm_client(
        api_key=settings.api_key,
        base_url=settings.base_url,
        protocol=settings.protocol,
        timeout=float(settings.timeout_seconds),
        max_retries=0,
    )
    list_headers = opencode_go_session_headers(settings.base_url, f"models:{settings.base_url}")
    response = client.models.list(**({"extra_headers": list_headers} if list_headers else {}))
    raw_models = getattr(response, "data", response)
    ids: set[str] = set()
    for item in raw_models or []:
        model_id = getattr(item, "id", "")
        if not model_id and isinstance(item, dict):
            model_id = item.get("id", "")
        text = normalize_provider_model_id(model_id)
        if text:
            ids.add(text)
    return sorted(ids, key=str.casefold)


def test_model_service(settings: ModelServiceSettings, *, image_url: str = "") -> str:
    validate_model_service_settings(settings)
    client = build_llm_client(
        api_key=settings.api_key,
        base_url=settings.base_url,
        protocol=settings.protocol,
        timeout=float(settings.timeout_seconds),
        max_retries=0,
    )
    # Exercise the same reasoning controls as real requests, including the
    # child's thinking mode; eight output tokens cannot test a reasoning model.
    from companion_v01.model_runtime.contracts import ModelBundle
    from companion_v01.model_runtime.requests.policy import RequestPolicyMixin
    from companion_v01.model_runtime.targets import ModelTargetsMixin
    from companion_v01.configuration.runtime import BotSettingsView

    class TestRequestPolicy(RequestPolicyMixin, ModelTargetsMixin):
        def _settings_view(self) -> BotSettingsView:
            return BotSettingsView(
                llm_thinking_mode=settings.chat_thinking_mode,
                llm_reasoning_effort=settings.chat_reasoning_effort,
            )

    controls = TestRequestPolicy()._build_reasoning_control_kwargs(
        bundle=ModelBundle(client=client, model=settings.chat_model)
    )
    session_headers = opencode_go_session_headers(
        settings.base_url, f"model-test:{settings.base_url}:{settings.chat_model}"
    )
    header_kwargs = {"extra_headers": session_headers} if session_headers else {}
    prompt = "Describe the main color in this image in a few words." if image_url else "Reply with only OK."
    if settings.protocol == "responses":
        response = client.responses.create(
            model=settings.chat_model,
            input=([{"role": "user", "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": image_url},
            ]}] if image_url else prompt),
            max_output_tokens=4096,
            store=False,
            **header_kwargs,
            **controls,
        )
        text = getattr(response, "output_text", "")
    else:
        response = client.chat.completions.create(
            model=settings.chat_model,
            messages=[{"role": "user", "content": ([
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image_url}},
            ] if image_url else prompt)}],
            max_tokens=4096,
            **header_kwargs,
            **controls,
        )
        try:
            text = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise RuntimeError("model_service_response_invalid") from exc
    result = str(text or "").strip()
    if not result:
        raise RuntimeError("model_service_response_empty")
    return result


def test_vision_model_service(settings: ModelServiceSettings) -> str:
    import base64
    import struct
    import zlib

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack("!I", len(body)) + kind + body + struct.pack("!I", zlib.crc32(kind + body))

    image = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", 32, 32, 8, 2, 0, 0, 0))
    image += chunk(b"IDAT", zlib.compress((b"\x00" + b"\xff\x00\x00" * 32) * 32)) + chunk(b"IEND", b"")
    return test_model_service(settings, image_url="data:image/png;base64," + base64.b64encode(image).decode("ascii"))


def _anthropic_models_endpoint(base_url: str) -> str:
    clean = str(base_url or "").strip().rstrip("/")
    if clean.endswith("/v1/messages"):
        clean = clean[: -len("/messages")]
    if clean.endswith("/v1"):
        return f"{clean}/models"
    return f"{clean}/v1/models"


def _model_ids_from_payload(payload: Any) -> list[str]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise RuntimeError("model_service_models_response_invalid")
    ids = {
        str(item.get("id") or "").strip()
        for item in data
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    return sorted(ids, key=str.casefold)


def _raise_provider_error(response: requests.Response) -> None:
    if response.ok:
        return
    message = ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "").strip()
            elif error:
                message = str(error).strip()
    except Exception:
        message = str(response.text or "").strip()
    raise RuntimeError(message or f"model_service_http_{response.status_code}")
