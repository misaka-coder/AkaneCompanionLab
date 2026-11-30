"""Invoke an injected workflow runner using the upstream request/result contract."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol, runtime_checkable

from capcore_adapter_comfyui.execution import (
    WorkflowExecutionRequest,
    WorkflowExecutionResult,
    normalize_workflow_execution_result,
)


@runtime_checkable
class WorkflowExecutionRunner(Protocol):
    def execute_workflow(self, request: WorkflowExecutionRequest) -> WorkflowExecutionResult | Mapping[str, Any]: ...


WorkflowExecutionCallable = Callable[[WorkflowExecutionRequest], WorkflowExecutionResult | Mapping[str, Any]]


def call_workflow_execution_runner(
    runner: WorkflowExecutionRunner | WorkflowExecutionCallable,
    request: WorkflowExecutionRequest,
) -> dict[str, Any]:
    if hasattr(runner, "execute_workflow"):
        raw_result = runner.execute_workflow(request)  # type: ignore[attr-defined]
    else:
        raw_result = runner(request)  # type: ignore[misc]
    return normalize_workflow_execution_result(raw_result)
