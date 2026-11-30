"""Execute one model generation through the shared sync/stream paths."""

from typing import Any, Generator

from companion_v01.agent.controls.cancellation import cancellation_requested
from companion_v01.agent.generation.cache import GenerationCacheMixin
from companion_v01.agent.generation.decision import GenerationDecisionMixin
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.model_runtime.requests.cancellation import ModelRequestCancelled
from companion_v01.model_runtime.retry import RequestBudget, request_budget_scope, current_request_budget

from .events import GenerationEventMixin
from .failures import GenerationFailureMixin
from .fallback import GenerationFallbackMixin
from .policy import GenerationPolicyMixin
from .recovery import GenerationRecoveryMixin
from .request import GenerationRequestMixin
from .stream import GenerationStreamMixin
from .sync import GenerationSyncMixin
from .retry import GenerationRetryMixin


class ModelGenerationMixin(
    GenerationRetryMixin,
    GenerationSyncMixin,
    GenerationCacheMixin,
    GenerationDecisionMixin,
    GenerationStreamMixin,
    GenerationEventMixin,
    GenerationFallbackMixin,
    GenerationRequestMixin,
    GenerationPolicyMixin,
    GenerationRecoveryMixin,
    GenerationFailureMixin,
):
    """Actual generation entry with composed request, decision and recovery services."""

    def _generate_round(
        self, *, mode: str, inputs: ContextRequest,
    ) -> Generator[dict[str, Any], None, dict[str, Any]]:
        """Dispatch one round; input preparation stays inside the transport scope."""
        control_id = (inputs.request_projection_state or {}).get("turn_control_id", "")
        coordinator = getattr(self, "turn_coordinator", None)
        if control_id and coordinator is not None:
            coordinator.wait_for_resume(control_id)
        if cancellation_requested():
            return {"_transient_final_failure": True}
        try:
            with request_budget_scope(current_request_budget() or RequestBudget.generation()):
                if str(mode or "").strip() == "stream":
                    return (yield from self._stream_model_response(inputs=inputs))
                return self._generate_model_response(inputs=inputs)
        except ModelRequestCancelled:
            # The core drains stop controls and preserves completed tool receipts.
            return {"_transient_final_failure": True}
