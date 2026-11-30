"""Build the observation client and perform its real image requests."""
from __future__ import annotations
import base64
import logging
from pathlib import Path
from typing import Any
from services.llm_client import build_llm_client
from companion_v01.model_runtime.requests.images import model_image_blocks
from ..materials.references.images import sniff_supported_image_media_type
from .contracts import VisionTarget

logger = logging.getLogger("akane.vision")

class VisionClientMixin:
    """Use the client and settings owned by VisionObservationService."""

    def _build_client(self) -> Any | None:
        if not self.settings.vision_enabled:
            return None
        if not self.settings.vision_api_key:
            return None
        if not self.settings.vision_base_url:
            return None
        if not self.settings.vision_model_name:
            return None
        try:
            return build_llm_client(
                api_key=self.settings.vision_api_key,
                base_url=self.settings.vision_base_url,
                protocol=self.settings.vision_api_protocol,
                timeout=self.settings.vision_request_timeout,
                max_retries=0,
            )
        except Exception as exc:
            logger.warning("Vision client init failed: %s", exc)
            return None

    def _analyze_with_remote_model(self, target: VisionTarget) -> dict[str, Any]:
        if self._client is None:
            raise RuntimeError("视觉模型尚未配置。")

        image_bytes = target.source_path.read_bytes()
        max_bytes = self.settings.vision_max_image_bytes
        if len(image_bytes) > max_bytes:
            raise RuntimeError(f"图像过大，当前限制为 {max_bytes} bytes。")

        media_type = sniff_supported_image_media_type(image_bytes) or self._guess_media_type(target.source_path)
        image_url = f"data:{media_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"
        raw_text = self._request_vision_text(
            system_text=self._build_system_instruction(target),
            user_text=self._build_user_instruction(target),
            image_urls=[image_url],
            temperature=0.35,
        )
        return self._extract_json_dict(raw_text)

    def _request_vision_text(
        self,
        *,
        system_text: str,
        user_text: str,
        image_urls: list[str],
        temperature: float,
    ) -> str:
        if self._client is None:
            raise RuntimeError("视觉模型尚未配置。")

        clean_images = [str(value or "").strip() for value in image_urls if str(value or "").strip()]
        if not clean_images:
            raise RuntimeError("没有可用的图像输入。")
        image_blocks = [
            block for url in clean_images
            for block in model_image_blocks({"type": "image_url", "image_url": {"url": url}})
        ]
        if not any(block.get("type") == "image_url" for block in image_blocks):
            raise RuntimeError("image_decode_failed")

        protocol = str(self.settings.vision_api_protocol or "").strip().lower()
        client_protocol = str(getattr(self._client, "_akane_protocol", "") or "").strip().lower()
        if protocol == "responses" or client_protocol == "responses":
            user_content: list[dict[str, Any]] = [
                {"type": "input_text", "text": str(user_text or "")},
                *[
                    {"type": "input_image", "image_url": block["image_url"]["url"]}
                    if block["type"] == "image_url"
                    else {"type": "input_text", "text": block["text"]}
                    for block in image_blocks
                ],
            ]
            response = self._client.responses.create(
                model=self.settings.vision_model_name,
                instructions=str(system_text or ""),
                input=[{"role": "user", "content": user_content}],
                max_output_tokens=1600,
                store=False,
            )
            return self._coerce_response_text(response)

        response = self._client.chat.completions.create(
            model=self.settings.vision_model_name,
            messages=[
                {"role": "system", "content": str(system_text or "")},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": str(user_text or "")},
                        *image_blocks,
                    ],
                },
            ],
            temperature=float(temperature),
        )
        return self._coerce_response_text(response)

    def _coerce_response_text(self, response: Any) -> str:
        output_text = getattr(response, "output_text", None)
        if isinstance(output_text, str) and output_text.strip():
            return output_text.strip()
        try:
            choice = response.choices[0]
        except Exception:
            return ""
        message = getattr(choice, "message", None)
        content = getattr(message, "content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict) and str(item.get("type") or "").strip() == "text":
                    text = str(item.get("text") or "").strip()
                    if text:
                        parts.append(text)
            return "\n".join(parts).strip()
        return str(content or "").strip()

    def _provider_label(self) -> str:
        if self._client is None:
            return ""
        return str(getattr(self._client, "protocol", "openai_compat") or "openai_compat")

    def _guess_media_type(self, path: Path) -> str:
        suffix = path.suffix.lower()
        return {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }.get(suffix, "image/png")
