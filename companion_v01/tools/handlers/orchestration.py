"""Tool handler for ``capability_exec`` programmatic JavaScript orchestration."""

from __future__ import annotations

import math
from typing import Any

from ..contracts import (
    BaseToolHandler,
    ToolExecutionAdmission,
    ToolExecutionContext,
    ToolExecutionResult,
)
from ..definitions.orchestration import (
    CAPABILITY_EXEC_MAX_CODE_CHARS,
    CAPABILITY_EXEC_TOOL_SPEC,
)
from ..orchestration.host import OrchestrationHostExecutor
from ..orchestration.workspace import OrchestrationWorkspaceStore, WorkspaceScopeError


_ALLOWED_FIELDS = frozenset({"type", "code", "timeout_seconds"})


class CapabilityExecToolHandler(BaseToolHandler):
    """``capability_exec``: execute a bounded JS orchestration program on the host."""

    tool_type = "capability_exec"
    parallel_execution = False

    def __init__(
        self,
        *,
        engine: Any | None = None,
        workspace_store: OrchestrationWorkspaceStore | None = None,
        executor: OrchestrationHostExecutor | None = None,
    ) -> None:
        self._engine = engine
        self._workspace_store = workspace_store
        self._executor = executor or OrchestrationHostExecutor(
            engine=engine,
            workspace_store=workspace_store,
        )

    def tool_spec(self):
        return CAPABILITY_EXEC_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        for key in value:
            if key not in _ALLOWED_FIELDS and not str(key).startswith("_tool_"):
                return None
        code = value.get("code")
        if not isinstance(code, str) or not code.strip() or len(code) > CAPABILITY_EXEC_MAX_CODE_CHARS:
            return None
        normalized: dict[str, Any] = {
            "type": self.tool_type,
            "code": code,
        }
        if "timeout_seconds" in value and value["timeout_seconds"] is not None:
            raw_timeout = value["timeout_seconds"]
            if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
                return None
            timeout = float(raw_timeout)
            if not math.isfinite(timeout) or timeout <= 0:
                return None
            normalized["timeout_seconds"] = timeout
        return normalized

    def admit_execution(
        self,
        *,
        call: dict[str, Any],
        context: ToolExecutionContext,
    ) -> ToolExecutionAdmission:
        if self._engine is None:
            return ToolExecutionAdmission.stop(
                self._executor.error_result(
                    status="unavailable",
                    reason="orchestration_engine_unconfigured",
                    message="Host engine is unavailable for capability_exec.",
                )
            )
        store = self._workspace_store or getattr(self._engine, "orchestration_workspaces", None)
        if store is None:
            return ToolExecutionAdmission.stop(
                self._executor.error_result(
                    status="unavailable",
                    reason="orchestration_workspace_unconfigured",
                    message="Orchestration workspace store is not initialized.",
                )
            )
        try:
            self._executor.resolve_scope(context)
        except WorkspaceScopeError as exc:
            return ToolExecutionAdmission.stop(
                self._executor.error_result(
                    status="error",
                    reason=exc.code or "workspace_scope_invalid",
                    message=str(exc),
                )
            )
        return ToolExecutionAdmission.allow(call)

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        return self._executor.execute(call=call, context=context)


__all__ = ["CapabilityExecToolHandler"]
