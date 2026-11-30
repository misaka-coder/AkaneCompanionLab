"""Preserve the current on-demand memory-query context and diagnostics."""


from __future__ import annotations

from typing import Any

from ...text_utils import detect_time_of_day_from_text
from ..contracts import RetrievalPipelineResult


def resolve_pre_retrieval_enabled(engine: Any = None, *, payload: dict[str, Any] | None = None) -> bool:
    return False

def build_skipped_pre_retrieval_pipeline(
    engine: Any = None,
    *,
    user_message: str = "",
    now_ts: int = 0,
    reason: str = "memcore 模式下不运行旧前置检索；由模型按需调用 memcore 记忆工具。",
    use_legacy_service: bool = False,
) -> RetrievalPipelineResult:
    time_hint = {
        "date_label": None,
        "time_of_day": detect_time_of_day_from_text(user_message),
        "relative_time": None,
    }
    return RetrievalPipelineResult(
        used_retrieval=False,
        confirmed_snippets=[],
        router_output={
            "need_retrieval": False,
            "route": "pre_retrieval_disabled",
            "rewritten_query": "",
            "keywords": [],
            "time_hint": time_hint,
            "index_current_message": False,
            "reason": str(reason or "").strip(),
            "confidence": 1.0,
        },
        router_timing={
            "stage": "router",
            "branch": "pre_retrieval_disabled",
            "mode": "shortcut",
            "ready_event_type": "decision",
        },
        retrieval_result={
            "filtered_candidate_count": 0,
            "time_filter": {
                "date_label": None,
                "time_of_day": None,
                "relative_time": None,
                "matched": False,
            },
            "fused_hits": [],
            "memory_snippets": [],
        },
        verifier_output={
            "match_result": "skip",
            "match_score": 0.0,
            "need_retry": False,
            "selected_indexes": [],
            "retry_query": "",
            "retry_keywords": [],
            "retry_time_hint": None,
            "reason": str(reason or "").strip(),
        },
        verifier_timing={
            "mode": "skip",
            "attempts": [],
            "selected_attempt": None,
        },
    )

def run_pre_retrieval_pipeline(
    engine: Any = None,
    *,
    payload: dict[str, Any] | None = None,
    profile_user_id: str = "",
    character_pack_id: str | None = None,
    user_message: str = "",
    now_ts: int = 0,
    recent_raw: list[dict[str, Any]] | None = None,
    recent_episodic_summaries: list[dict[str, Any]] | None = None,
    recent_semantic_summaries: list[dict[str, Any]] | None = None,
    current_user_source_id: str = "",
    verifier_debug_enabled: bool | None = None,
) -> RetrievalPipelineResult:
    return build_skipped_pre_retrieval_pipeline(
        engine,
        user_message=user_message,
        now_ts=now_ts,
        reason="memcore 模式下不运行旧前置检索；由模型按需调用 memcore 记忆工具。",
        use_legacy_service=False,
    )
