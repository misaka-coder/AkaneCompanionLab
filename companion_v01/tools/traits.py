"""Pure execution-trait projections of the canonical ToolSpec.

Artifact delivery, effect names and idempotent writes do not imply read-only.
[关系说明] docs/contracts_and_protocol.md#定义与属性
"""
from __future__ import annotations

from typing import Any, Mapping

from .contracts import ToolMetadata


def spec_is_read_only(spec: Any) -> bool:
    return spec is not None and getattr(spec, "idempotency", None) == "read_only"


def project_tool_metadata(spec: Any, *, classification: Mapping[str, Any] | None = None) -> ToolMetadata:
    details = dict(classification or {})
    operation = str(details.get("operation", "mixed"))
    # Product labels may describe a write/control family, but cannot turn an
    # effectful or missing contract into speculative parallel-safe reads.
    if spec_is_read_only(spec):
        operation = "read"
    elif operation == "read":
        operation = "mixed"
    return ToolMetadata(
        family=details.get("family", "general"), operation=operation,
        risk=str(getattr(spec, "risk", "") or "medium"),
        default_round_budget=details.get("default_round_budget", 3),
        background=details.get("background", False), aliases=tuple(details.get("aliases", ())),
        input_schema=getattr(spec, "input_schema", None),
        requires_confirmation=str(getattr(spec, "confirm", "never") or "never") != "never",
    )
