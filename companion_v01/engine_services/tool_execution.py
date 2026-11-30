"""Compose the existing host tool methods from their actual implementation owners."""
from __future__ import annotations

from .tool_trace import ToolTraceMixin
from ..memcore_integration.projection.tool_history import ToolHistoryProjectionMixin
from .tool_protocol import ToolProtocolMixin
from ..agent.loop.tool_batch import ToolBatchOrchestrationMixin
from .tool_capabilities import ToolCapabilitiesMixin
from .tool_prompt_context import ToolPromptContextMixin
from .tool_hooks import ToolHooksMixin


from ..agent.completions.request_observation import build_completion_request_observer

class ToolExecutionMixin(
    ToolTraceMixin,
    ToolHistoryProjectionMixin,
    ToolProtocolMixin,
    ToolBatchOrchestrationMixin,
    ToolCapabilitiesMixin,
    ToolPromptContextMixin,
    ToolHooksMixin,
):
    """Expose the existing engine API through static, single-owner mixins."""

    def _build_memcore_request_observer(self, **kwargs):
        """Assemble memory binding then Jobs candidates for one actual model.

        Keep this request port stable while making the two independent owners
        explicit; changing engine inheritance order cannot alter this sequence.
        """
        state = kwargs.get("request_projection_state") or {}
        config = state.get("_agent_config")
        model = config.model_client if config else self.llm
        binding = self._build_memcore_binding_observer(model_client=model, **kwargs)
        return build_completion_request_observer(
            self, binding_observer=binding, model_client=model, **kwargs,
        )
