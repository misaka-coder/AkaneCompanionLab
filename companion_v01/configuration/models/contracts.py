"""The original primary, vision and shared subagent model settings."""
from __future__ import annotations

from dataclasses import dataclass, field


DEFAULT_TIMEOUT_SECONDS = 300


@dataclass(frozen=True)
class ModelProviderPreset:
    id: str
    label: str
    protocol: str
    base_url: str
    api_key_required: bool
    description: str


@dataclass(frozen=True)
class SubagentModelSettings:
    mode: str = "inherit"
    provider_id: str = "openai_compatible"
    protocol: str = "openai"
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    model: str = ""
    thinking_mode: str = ""
    reasoning_effort: str = ""
    max_output_tokens: int = 0
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS

    @property
    def configured(self) -> bool:
        if self.mode == "inherit":
            return True
        if self.mode == "shared_service":
            return bool(self.model)
        if self.mode == "independent":
            if not self.base_url or not self.model:
                return False
            if self.protocol == "ollama":
                return True
            return bool(self.api_key)
        return False

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True)
class ModelServiceSettings:
    provider_id: str
    protocol: str
    base_url: str
    api_key: str = field(repr=False)
    chat_model: str
    use_for_vision: bool = True
    use_for_image_generation: bool = False
    image_generation_api_key: str = field(default="", repr=False)
    image_generation_base_url: str = ""
    image_generation_model: str = "gpt-image-2"
    vision_model: str = ""
    # 独立的视觉 provider。当 chat 与 vision 需要走不同服务商（例如聊天用
    # DeepSeek、看图用 Gemini）时，填这三项 + vision_model；此时视觉不再
    # 复用 chat 的 key/base_url。留空则维持旧行为：视觉复用 chat provider。
    vision_api_key: str = field(default="", repr=False)
    vision_base_url: str = ""
    vision_api_protocol: str = ""
    standalone_vision: bool | None = None
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    chat_thinking_mode: str = ""
    chat_reasoning_effort: str = ""
    chat_max_output_tokens: int = 0
    subagent: SubagentModelSettings = field(default_factory=SubagentModelSettings)

    @property
    def configured(self) -> bool:
        if not self.base_url or not self.chat_model:
            return False
        if self.protocol == "ollama":
            return True
        return bool(self.api_key)

    @property
    def vision_configured(self) -> bool:
        """Whether an independent vision provider is fully specified.

        A standalone vision route requires base_url + model; api_key is only
        mandatory for non-Ollama providers.  Protocol falls back to the chat
        protocol so an empty value still yields a usable client.
        """
        if not (self.vision_base_url and self.vision_model):
            return False
        if self.vision_api_protocol != "ollama":
            return bool(self.vision_api_key)
        return True

    @property
    def uses_standalone_vision(self) -> bool:
        # Older files inferred this from the route; new saves carry the user's
        # explicit choice so turning it off cannot reactivate a stale provider.
        return self.vision_configured if self.standalone_vision is None else self.standalone_vision
