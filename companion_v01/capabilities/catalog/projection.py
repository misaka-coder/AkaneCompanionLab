"""CapCore catalogue fields, counters and timestamps."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from companion_v01.capabilities.configuration.approval_policy import project_capcore_catalog_fields


def _project_catalog_entry(
    entry: Mapping[str, Any],
    *,
    default_risk: str = "medium",
    default_confirm: str = "never",
) -> dict[str, Any]:
    return project_capcore_catalog_fields(
        entry,
        default_risk=str(entry.get("risk") or default_risk),
        default_confirm=default_confirm,
    )


def _summarize_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_source: dict[str, int] = {}
    by_type: dict[str, int] = {}
    for entry in entries:
        _incr(by_kind, str(entry.get("kind") or "unknown"))
        _incr(by_status, str(entry.get("status") or "unknown"))
        _incr(by_source, str(entry.get("source") or "unknown"))
        _incr(by_type, str(entry.get("type") or "unknown"))
    return {
        "total": len(entries),
        "byKind": by_kind,
        "byStatus": by_status,
        "bySource": by_source,
        "byType": by_type,
    }


def _incr(mapping: dict[str, int], key: str) -> None:
    mapping[key] = int(mapping.get(key, 0)) + 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
