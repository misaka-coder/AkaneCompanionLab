"""Model runtime composition and instance-owned clients, metrics and error state."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

import config
from companion_v01.configuration.runtime import BotSettingsView
from services.llm_client import build_llm_client

from .calls.api import ModelCallsMixin
from .calls.json import JSONCallsMixin
from .calls.streaming import StreamCallsMixin
from .diagnostics.audit import PromptAuditMixin
from .diagnostics.metrics import RuntimeMetricsMixin
from .parsing import JSONParsingMixin
from .providers.execution import ProviderExecutionMixin
from .providers.responses import ResponsesProtocolMixin
from .providers.tools import ProviderToolsMixin
from .requests.messages import MessagePayloadsMixin
from .requests.policy import RequestPolicyMixin
from .targets import ModelTargetsMixin


class LLMRuntime(
    ResponsesProtocolMixin,
    JSONParsingMixin,
    ModelTargetsMixin,
    MessagePayloadsMixin,
    ProviderToolsMixin,
    RequestPolicyMixin,
    ModelCallsMixin,
    JSONCallsMixin,
    StreamCallsMixin,
    ProviderExecutionMixin,
    PromptAuditMixin,
    RuntimeMetricsMixin,
):
    supports_request_observer = True

    @staticmethod
    def _build_llm_client(**kwargs: Any) -> Any:
        """Build a transport client; subclasses can override this factory."""
        return build_llm_client(**kwargs)

    def __init__(
        self,
        *,
        log_dir: Path | str | None = None,
        instance_id: str = "",
        settings: BotSettingsView | None = None,
        config_module: Any = config,
        route_coordinator: Any = None,
    ):
        from .cooldown import RouteScope, host_route_coordinator
        self.route_coordinator = route_coordinator or host_route_coordinator()
        self._route_scope = RouteScope()
        self._config_module = config_module
        self.settings = settings or BotSettingsView.from_config(config_module)
        self.log_dir = Path(log_dir) if log_dir is not None else Path(str(getattr(config_module, "LOG_DIR", "") or "logs"))
        safe_instance_id = str(instance_id or "local-default").strip()
        self.instance_id = (
            safe_instance_id if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", safe_instance_id) else "unknown"
        )
        self._bundle_lock = threading.RLock()
        self.aux = self._build_aux_bundle()
        self.chat = self._build_chat_bundle()
        self.memcore_summary = self._build_memcore_summary_bundle()
        self.vision = self._build_vision_bundle()
        self._metrics_lock = threading.RLock()
        self._metrics = {
            "aux_json_calls": 0,
            "chat_json_calls": 0,
            "aux_ndjson_calls": 0,
            "chat_stream_calls": 0,
            "errors": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "cache_usage_calls": 0,
            "cache_hit_calls": 0,
            "reported_input_tokens": 0,
            "reported_output_tokens": 0,
            "final_cache_read_tokens": 0,
            "final_cache_creation_tokens": 0,
            "final_reported_input_tokens": 0,
            "final_reported_output_tokens": 0,
            "final_cache_usage_calls": 0,
            "final_cache_hit_calls": 0,
            "chat_json_fallbacks": 0,
            "native_tool_decision_sent": 0,
            "native_tool_provider_unsupported": 0,
            "native_tool_call_extracted": 0,
            "native_tool_calls_extra": 0,
            "native_tool_calls_truncated": 0,
            "native_tool_no_call": 0,
            "prompt_cache_retention_compat": 0,
        }
        self._last_error_lock = threading.RLock()
        self._last_error: dict[str, str] = {}
