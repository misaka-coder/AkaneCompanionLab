"""Report generation or multimodal input failures with their existing metrics."""

from __future__ import annotations

from typing import Any

from companion_v01.memcore_integration.contracts import safe_memcore_failure_code
from companion_v01.model_runtime.failures import ModelFailure


class GenerationFailureMixin:
    """Preserve failure reasons without exposing internal projection details."""

    def _generation_provider_failure(self, failure: ModelFailure | None) -> dict[str, Any] | None:
        """Failures which must stop every transport and recovery path."""
        if failure is None:
            return None
        if failure.kind == "request_observer_rejected":
            return self._memcore_projection_failure_output(
                {"status": "failed", "reason": "request_projection_record_failed"}
            )
        if failure.kind == "provider_continuation_invalid":
            return self._memcore_projection_failure_output(
                {"status": "failed", "reason": "provider_continuation_invalid", "detail": failure.error_code}
            )
        if failure.kind == "native_tools_unsupported":
            self._record_final_service_failure_metric()
            return self._final_service_failure_output(reason="provider_native_tools_unsupported")
        return None

    @staticmethod
    def _provider_error_is_timeout(failure: ModelFailure | None) -> bool:
        return failure is not None and failure.kind == "timeout"

    def _record_generation_metric(self, name: str) -> None:
        record = getattr(self.llm, "record_metric", None)
        if callable(record):
            record(name)

    def _record_final_plain_text_recovery_metric(self) -> None:
        self._record_generation_metric("chat_final_plain_text_recoveries")

    def _record_final_service_failure_metric(self) -> None:
        self._record_generation_metric("chat_final_service_failures")

    def _record_final_rate_limit_metric(self) -> None:
        self._record_generation_metric("chat_final_rate_limited")

    @staticmethod
    def _provider_error_is_rate_limited(failure: ModelFailure | None) -> bool:
        return failure is not None and failure.status_code == 429

    @staticmethod
    def _final_service_failure_output(*, reason: str = "") -> dict[str, Any]:
        """Structured service-failure terminal state.

        Only emitted when every provider call in the turn was unreachable;
        never pretends the model answered.  The sentence below is host-written,
        so the frame carries no emotion and is marked as host-authored: no
        delivery surface may publish a presentation state as if the model had
        chosen it.
        """
        return {
            "speech": (
                "消息已收到，但模型响应超时，这次没能完成回复。请稍后再试。"
                if reason == "provider_timeout"
                else "我这边服务暂时不可用，这次没能完成回复。请稍后再试一次。"
            ),
            "tool_call": None,
            "memory_metadata": {},
            "_transient_final_failure": True,
            "_emotion_model_authored": False,
            "_service_failure": {
                "status": "unavailable",
                "reason": str(reason or "provider_unreachable")[:80],
            },
        }

    def _record_generation_parse_recovery_metric(self) -> None:
        self._record_generation_metric("chat_final_response_parse_recoveries")

    @staticmethod
    def _memcore_projection_failure_output(failure: dict[str, Any]) -> dict[str, Any]:
        raw_detail = str(failure.get("detail") or "").strip()
        detail = (
            safe_memcore_failure_code(raw_detail, fallback="projection_detail_unavailable")
            if raw_detail
            else ""
        )
        return {
            "speech": "这次上下文没有完整衔接成功，我先不在证据有缺口的情况下乱答。请稍后再试。",
            "tool_call": None,
            "memory_metadata": {},
            "_transient_final_failure": True,
            "_emotion_model_authored": False,
            "_memcore_failure": {
                "status": safe_memcore_failure_code(
                    failure.get("status"),
                    fallback="failed",
                )[:40],
                "reason": safe_memcore_failure_code(
                    failure.get("reason"),
                    fallback="projection_unavailable",
                ),
                **({"detail": detail} if detail else {}),
            },
        }



MULTIMODAL_UNAVAILABLE_STATUS = "unavailable"


class GenerationInputFailureMixin:
    @classmethod
    def _multimodal_unavailable_short_circuit(cls, execution_target: Any) -> dict[str, Any] | None:
        """Return the shared host notice when the frozen image route is unavailable."""
        if not isinstance(execution_target, dict):
            return None
        if str(execution_target.get("status") or "") != MULTIMODAL_UNAVAILABLE_STATUS:
            return None
        return cls._multimodal_unavailable_output(
            str(execution_target.get("reason") or "multimodal_model_unavailable")
        )

    @staticmethod
    def _multimodal_unavailable_output(reason: str = "") -> dict[str, Any]:
        """Structured non-guessing reply when real images exist but no model
        can consume them.

        Deliberately not a text-model guess: the assistant states the limitation
        instead of pretending to see the image.  The reason stays out of the
        user-facing speech and is only carried in the audit field.  The sentence
        is host-written, so the frame carries no emotion and is marked as
        host-authored: QQ must not publish a presentation state for it.
        """
        normalized_reason = str(reason or "multimodal_model_unavailable").strip()
        return {
            "speech": "我这边暂时没有可用的识图模型，直接看不了这张图。你可以先用文字描述一下，或者等识图模型配置好后再发一次。",
            "tool_call": None,
            "memory_metadata": {},
            "_emotion_model_authored": False,
            "_transient_final_failure": True,
            "_multimodal_unavailable": {
                "status": MULTIMODAL_UNAVAILABLE_STATUS,
                "reason": normalized_reason or "multimodal_model_unavailable",
                "required_modalities": ["image"],
            },
        }
