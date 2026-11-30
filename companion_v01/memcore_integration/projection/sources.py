"""Collect and deduplicate the visible memory source identities."""


from __future__ import annotations

from typing import Any


def collect_visible_context_source_ids(
    *,
    recent_raw: list[dict[str, Any]],
    recent_episodic_summaries: list[dict[str, Any]],
    recent_semantic_summaries: list[dict[str, Any]],
    extra_source_ids: list[str] | None = None,
) -> list[str]:
    visible_ids: list[str] = []
    seen: set[str] = set()

    def add_source_id(value: Any) -> None:
        source_id = str(value or "").strip()
        if not source_id or source_id in seen:
            return
        seen.add(source_id)
        visible_ids.append(source_id)

    for source_id in extra_source_ids or []:
        add_source_id(source_id)
    for row in recent_raw or []:
        add_source_id(row.get("source_id"))
    for summary in recent_episodic_summaries or []:
        add_source_id(summary.get("source_id") or summary.get("summary_id"))
    for semantic_summary in recent_semantic_summaries or []:
        add_source_id(semantic_summary.get("source_id") or semantic_summary.get("semantic_id"))
    return visible_ids
