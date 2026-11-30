"""Host-side orchestration bridge for child tool execution, waiting, and cancellation.

Translates orchestration RPC requests (``call`` / ``start`` / ``wait`` / ``cancel``)
into injected host tool invocation, task status polling, and cancellation callbacks
without touching model short-reference scopes or fabricating terminal outcomes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
import inspect
import threading
import time
from typing import Any, Literal
import uuid

from capcore import CapabilityResult

from companion_v01.jobs.results import _artifact_references
from companion_v01.tools.contracts import ToolExecutionResult

from .workspace import WorkspaceError, WorkspaceTransaction

BridgeOperation = Literal["call", "start", "wait", "cancel"]
BridgeResultKind = Literal["ok", "error"]

DEFAULT_BLOCKED_ORCHESTRATION_TOOLS: frozenset[str] = frozenset(
    {
        "capability_exec",
        "capability_list",
        "capability_load",
        "list_capabilities",
        "load_capability",
    }
)

_BACKGROUND_STATUSES: frozenset[str] = frozenset({"accepted", "queued", "running", "paused"})
_ERROR_STATUSES: frozenset[str] = frozenset(
    {
        "failed",
        "rejected",
        "unavailable",
        "cancelled",
        "cancel_failed",
        "unknown",
        "execution_unknown",
        "unavailable_before_dispatch",
        "error",
        "forbidden",
        "blocked",
        "invalid_arguments",
    }
)


class BridgeError(Exception):
    """Typed orchestration bridge error with a machine-readable code."""

    def __init__(self, code: str, message: str, *, task_ref: str = "") -> None:
        self.code = str(code or "bridge_error")
        self.message = str(message or self.code)
        self.task_ref = str(task_ref or "")
        super().__init__(f"{self.code}: {self.message}")


@dataclass(frozen=True)
class BridgeInvokeRequest:
    """Host callback payload for invoking or starting a child tool."""

    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    background: bool = False
    call_id: str = ""


@dataclass(frozen=True)
class BridgeWaitRequest:
    """Host callback payload for bounded task waiting/inspection."""

    task_ref: str
    wait_seconds: float | None = None
    cursor: str | None = None
    call_id: str = ""


@dataclass(frozen=True)
class BridgeCancelRequest:
    """Host callback payload for requesting cancellation of an owned child task."""

    task_ref: str
    call_id: str = ""


@dataclass(frozen=True)
class BridgeDispatchOutcome:
    """Normalized host outcome from invoke/wait/cancel callbacks."""

    status: str
    data: Any = None
    model_feedback: str = ""
    task_ref: str = ""
    job_id: str = ""
    control_state: str = ""
    error_code: str = ""
    error_message: str = ""
    reason: str = ""
    events: tuple[dict[str, Any], ...] = ()
    artifacts: tuple[dict[str, Any], ...] = ()
    complete: bool | None = None
    continuation: dict[str, Any] | None = None
    next_cursor: str | None = None


@dataclass(frozen=True)
class BridgeCallResult:
    """Canonical discriminated result returned to orchestration programs for ``tools.call``."""

    kind: BridgeResultKind
    call_ref: str
    tool_name: str
    status: str
    data: Any = None
    task_ref: str = ""
    error: dict[str, Any] | None = None
    model_feedback: str = ""
    artifacts: tuple[dict[str, Any], ...] = ()
    complete: bool | None = None
    continuation: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": self.kind,
            "call_ref": self.call_ref,
            "tool_name": self.tool_name,
            "status": self.status,
            "task_ref": self.task_ref,
            "artifacts": [dict(item) for item in self.artifacts],
        }
        if self.kind == "ok":
            payload["data"] = self.data
        else:
            payload["error"] = dict(self.error or {"code": "tool_failed", "message": self.status})
        if self.model_feedback:
            payload["model_feedback"] = self.model_feedback
        if self.complete is not None:
            payload["complete"] = self.complete
        if self.continuation is not None:
            payload["continuation"] = dict(self.continuation)
        return payload


@dataclass(frozen=True)
class BridgeTaskHandle:
    """Explicit task handle returned to orchestration programs for ``tools.start``."""

    task_ref: str
    tool_name: str
    call_ref: str
    status: str
    control_state: str = "running"
    job_id: str = ""
    terminal: bool = False
    result: BridgeCallResult | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "task_handle",
            "task_ref": self.task_ref,
            "tool_name": self.tool_name,
            "call_ref": self.call_ref,
            "status": self.status,
            "control_state": self.control_state,
            "job_id": self.job_id,
            "terminal": self.terminal,
        }
        if self.result is not None:
            payload["result"] = self.result.to_dict()
        return payload


@dataclass(frozen=True)
class BridgeTaskStatus:
    """Observed status returned by ``bridge.wait``."""

    task_ref: str
    status: str
    terminal: bool
    control_state: str = ""
    result: BridgeCallResult | None = None
    error: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "task_status",
            "task_ref": self.task_ref,
            "status": self.status,
            "terminal": self.terminal,
            "control_state": self.control_state,
        }
        if self.result is not None:
            payload["result"] = self.result.to_dict()
        if self.error is not None:
            payload["error"] = dict(self.error)
        return payload


@dataclass(frozen=True)
class BridgeCancelResult:
    """Observed cancellation result returned by ``bridge.cancel``."""

    ok: bool
    task_ref: str
    status: str
    confirmed: bool
    reason: str = ""
    error: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "cancel_result",
            "ok": self.ok,
            "task_ref": self.task_ref,
            "status": self.status,
            "confirmed": self.confirmed,
            "reason": self.reason,
        }
        if self.error is not None:
            payload["error"] = dict(self.error)
        return payload


@dataclass(frozen=True)
class BridgeLedgerEntry:
    """Audit ledger entry for one bridge operation (without copying large bodies)."""

    call_ref: str
    operation: BridgeOperation
    tool_name: str
    task_ref: str
    status: str
    terminal: bool
    duration_ms: float
    error_code: str = ""


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _normalize_status(raw_status: Any, *, default: str = "") -> str:
    value = str(raw_status or default).strip().lower()
    if value in {"completed", "ok"}:
        return "succeeded"
    if value == "timed_out":
        return "failed"
    if value == "already_ended":
        return "already_terminal"
    return value


def _normalize_tool_execution_result(raw: ToolExecutionResult) -> BridgeDispatchOutcome:
    events = tuple(dict(e) for e in (raw.stream_events or ()) if isinstance(e, Mapping))
    artifacts = tuple(dict(item) for item in _artifact_references(raw))
    envelope = raw.followup_envelope
    followup_context = str(raw.followup_context or "")
    complete = envelope.complete if envelope is not None else None
    continuation = (
        dict(envelope.continuation)
        if envelope is not None and isinstance(envelope.continuation, Mapping)
        else None
    )

    cap = raw.capability_result
    if not isinstance(cap, CapabilityResult):
        return BridgeDispatchOutcome(
            status="failed",
            model_feedback=followup_context,
            error_code="output_contract_unavailable",
            error_message="ToolExecutionResult did not provide a CapabilityResult contract.",
            reason="output_contract_unavailable",
            events=events,
            artifacts=artifacts,
            complete=complete,
            continuation=continuation,
        )

    # CapabilityResult.value defaults to _AbsentResultValue.ABSENT; only read it when has_value is True.
    payload = cap.value if cap.has_value else cap.content
    payload_map = payload if isinstance(payload, Mapping) else {}
    cap_status = _normalize_status(cap.status)
    reason = str(cap.reason or payload_map.get("reason") or "")
    task_ref = str(payload_map.get("task_ref") or "")
    job_id = str(payload_map.get("job_id") or "")
    control_state = str(payload_map.get("control_state") or "")
    next_cursor_raw = payload_map.get("next_cursor")
    next_cursor = str(next_cursor_raw) if next_cursor_raw else None

    error_code = ""
    error_message = ""
    if cap.is_error:
        status = cap_status if cap_status in _ERROR_STATUSES else "failed"
        error_code = reason or status or "capability_error"
        error_message = followup_context or error_code
    elif cap_status in _BACKGROUND_STATUSES or cap_status in {"cancelled", "already_terminal", "cancelling", "failed"}:
        status = cap_status
    else:
        # Non-error domain statuses (e.g. partial/complete/found/empty/ok) succeed at bridge level;
        # domain status remains intact inside payload/data.
        status = "succeeded"

    return BridgeDispatchOutcome(
        status=status,
        data=payload,
        model_feedback=followup_context,
        task_ref=task_ref,
        job_id=job_id,
        control_state=control_state,
        error_code=error_code,
        error_message=error_message,
        reason=reason,
        events=events,
        artifacts=artifacts,
        complete=complete,
        continuation=continuation,
        next_cursor=next_cursor,
    )


def _normalize_outcome(raw: Any) -> BridgeDispatchOutcome:
    if isinstance(raw, BridgeDispatchOutcome):
        return raw

    if isinstance(raw, ToolExecutionResult):
        return _normalize_tool_execution_result(raw)

    if isinstance(raw, Mapping):
        raw_status = _normalize_status(raw.get("status"))
        if not raw_status:
            return BridgeDispatchOutcome(
                status="failed",
                error_code="invalid_host_outcome",
                error_message="Host callback returned a mapping without an explicit status.",
                reason="invalid_host_outcome",
            )
        err = raw.get("error") if isinstance(raw.get("error"), Mapping) else {}
        reason = str(raw.get("reason") or err.get("code") or "")
        error_code = str(raw.get("error_code") or err.get("code") or reason or "")
        error_message = str(raw.get("error_message") or err.get("message") or "")
        if raw_status in _ERROR_STATUSES and not error_code:
            error_code = raw_status
        events_raw = raw.get("events") or ()
        events = tuple(dict(e) for e in events_raw if isinstance(e, Mapping))
        artifacts_raw = raw.get("artifacts") or ()
        artifacts = tuple(dict(a) for a in artifacts_raw if isinstance(a, Mapping))
        cont = raw.get("continuation")
        return BridgeDispatchOutcome(
            status=raw_status,
            data=raw.get("data"),
            model_feedback=str(raw.get("model_feedback") or ""),
            task_ref=str(raw.get("task_ref") or ""),
            job_id=str(raw.get("job_id") or ""),
            control_state=str(raw.get("control_state") or ""),
            error_code=error_code,
            error_message=error_message,
            reason=reason,
            events=events,
            artifacts=artifacts,
            complete=raw.get("complete") if isinstance(raw.get("complete"), bool) else None,
            continuation=dict(cont) if isinstance(cont, Mapping) else None,
            next_cursor=str(raw["next_cursor"]) if raw.get("next_cursor") else None,
        )

    return BridgeDispatchOutcome(
        status="failed",
        error_code="invalid_host_outcome",
        error_message=f"Host callback returned unsupported outcome type {type(raw).__name__}.",
        reason="invalid_host_outcome",
    )


def _outcome_to_call_result(
    outcome: BridgeDispatchOutcome,
    *,
    call_ref: str,
    tool_name: str,
    task_ref: str = "",
) -> BridgeCallResult:
    resolved_task_ref = task_ref or outcome.task_ref or outcome.job_id
    status = _normalize_status(outcome.status)
    if status == "succeeded":
        return BridgeCallResult(
            kind="ok",
            call_ref=call_ref,
            tool_name=tool_name,
            status="succeeded",
            data=outcome.data,
            task_ref=resolved_task_ref,
            model_feedback=outcome.model_feedback,
            artifacts=outcome.artifacts,
            complete=outcome.complete,
            continuation=outcome.continuation,
        )
    error_code = outcome.error_code or outcome.reason or status or "tool_failed"
    error_message = outcome.error_message or outcome.model_feedback or outcome.reason or status
    error_payload: dict[str, Any] = {
        "code": error_code,
        "message": error_message,
        "task_ref": resolved_task_ref,
    }
    if error_code == "output_contract_unavailable":
        error_payload["raw_text"] = outcome.model_feedback
    return BridgeCallResult(
        kind="error",
        call_ref=call_ref,
        tool_name=tool_name,
        status=status or "failed",
        task_ref=resolved_task_ref,
        error=error_payload,
        model_feedback=outcome.model_feedback,
        artifacts=outcome.artifacts,
        complete=outcome.complete,
        continuation=outcome.continuation,
    )


def _validate_timeout(value: float | None, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative number or None")
    numeric = float(value)
    if numeric < 0:
        raise ValueError(f"{name} must be >= 0")
    return numeric


class OrchestrationBridge:
    """Async bridge executing orchestration child tool calls against injected host callbacks."""

    def __init__(
        self,
        *,
        invoke_tool: Callable[[BridgeInvokeRequest], Awaitable[Any] | Any],
        wait_task: Callable[[BridgeWaitRequest], Awaitable[Any] | Any] | None = None,
        cancel_task: Callable[[BridgeCancelRequest], Awaitable[Any] | Any] | None = None,
        workspace_tx: WorkspaceTransaction | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        default_wait_timeout_seconds: float | None = 300.0,
        max_wait_slice_seconds: float = 60.0,
        poll_interval_seconds: float = 0.05,
        blocked_tools: frozenset[str] = DEFAULT_BLOCKED_ORCHESTRATION_TOOLS,
    ) -> None:
        if not callable(invoke_tool):
            raise TypeError("invoke_tool callback must be callable")
        if wait_task is not None and not callable(wait_task):
            raise TypeError("wait_task callback must be callable or None")
        if cancel_task is not None and not callable(cancel_task):
            raise TypeError("cancel_task callback must be callable or None")
        if workspace_tx is not None and not isinstance(workspace_tx, WorkspaceTransaction):
            raise TypeError("workspace_tx must be a WorkspaceTransaction or None")

        self._invoke_tool = invoke_tool
        self._wait_task = wait_task
        self._cancel_task = cancel_task
        self._workspace_tx = workspace_tx
        self._cancel_requested = cancel_requested or (lambda: False)
        self._default_wait_timeout_seconds = _validate_timeout(
            default_wait_timeout_seconds, "default_wait_timeout_seconds"
        )
        slice_val = _validate_timeout(max_wait_slice_seconds, "max_wait_slice_seconds")
        if slice_val is None or slice_val <= 0:
            raise ValueError("max_wait_slice_seconds must be > 0")
        self._max_wait_slice_seconds = slice_val
        poll_val = _validate_timeout(poll_interval_seconds, "poll_interval_seconds")
        self._poll_interval_seconds = 0.0 if poll_val is None else poll_val
        self._blocked_tools = frozenset(str(name).strip() for name in blocked_tools if str(name).strip())

        self._lock = threading.RLock()
        self._owned_tasks: dict[str, BridgeTaskHandle] = {}
        self._terminal_results: dict[str, BridgeCallResult] = {}
        self._ledger: list[BridgeLedgerEntry] = []

    def _is_cancelled(self) -> bool:
        try:
            return bool(self._cancel_requested())
        except Exception:
            return False

    @staticmethod
    def _next_call_ref(call_id: str) -> str:
        cleaned = str(call_id or "").strip()
        return cleaned or f"bcall_{uuid.uuid4().hex[:12]}"

    def _record_ledger(
        self,
        *,
        call_ref: str,
        operation: BridgeOperation,
        tool_name: str,
        task_ref: str,
        status: str,
        terminal: bool,
        started: float,
        error_code: str = "",
    ) -> None:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 3)
        with self._lock:
            self._ledger.append(
                BridgeLedgerEntry(
                    call_ref=call_ref,
                    operation=operation,
                    tool_name=tool_name,
                    task_ref=task_ref,
                    status=status,
                    terminal=terminal,
                    duration_ms=elapsed_ms,
                    error_code=error_code,
                )
            )

    def ledger_snapshot(self) -> tuple[BridgeLedgerEntry, ...]:
        with self._lock:
            return tuple(self._ledger)

    def owned_tasks_snapshot(self) -> dict[str, BridgeTaskHandle]:
        with self._lock:
            return dict(self._owned_tasks)

    def _validate_tool_call(self, tool_name: Any, arguments: Any) -> tuple[str, dict[str, Any]]:
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise BridgeError("tool_name_required", "tool_name must be a non-empty string.")
        normalized_name = tool_name.strip()
        if normalized_name in self._blocked_tools:
            raise BridgeError(
                "orchestration_recursive_entry",
                f"Tool {normalized_name!r} cannot be invoked from inside orchestration.",
            )
        if arguments is None:
            return normalized_name, {}
        if not isinstance(arguments, Mapping):
            raise BridgeError("arguments_must_be_object", "Tool arguments must be a JSON object.")
        return normalized_name, dict(arguments)

    async def call(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        timeout_seconds: float | None = None,
        call_id: str = "",
    ) -> BridgeCallResult:
        """Invoke a child tool and automatically await terminal completion if backgrounded."""

        started = time.monotonic()
        call_ref = self._next_call_ref(call_id)
        try:
            normalized_name, args = self._validate_tool_call(tool_name, arguments)
            wait_limit = _validate_timeout(timeout_seconds, "timeout_seconds")
        except (BridgeError, ValueError) as exc:
            code = exc.code if isinstance(exc, BridgeError) else "invalid_arguments"
            msg = exc.message if isinstance(exc, BridgeError) else str(exc)
            self._record_ledger(
                call_ref=call_ref,
                operation="call",
                tool_name=str(tool_name or ""),
                task_ref="",
                status="rejected",
                terminal=True,
                started=started,
                error_code=code,
            )
            return BridgeCallResult(
                kind="error",
                call_ref=call_ref,
                tool_name=str(tool_name or ""),
                status="rejected",
                error={"code": code, "message": msg},
            )

        if self._is_cancelled():
            self._record_ledger(
                call_ref=call_ref,
                operation="call",
                tool_name=normalized_name,
                task_ref="",
                status="cancelled",
                terminal=True,
                started=started,
                error_code="bridge_cancelled",
            )
            return BridgeCallResult(
                kind="error",
                call_ref=call_ref,
                tool_name=normalized_name,
                status="cancelled",
                error={"code": "bridge_cancelled", "message": "Orchestration execution was cancelled."},
            )

        try:
            raw = await _maybe_await(
                self._invoke_tool(
                    BridgeInvokeRequest(
                        tool_name=normalized_name,
                        arguments=args,
                        background=False,
                        call_id=call_ref,
                    )
                )
            )
            outcome = _normalize_outcome(raw)
        except asyncio.CancelledError:
            self._record_ledger(
                call_ref=call_ref,
                operation="call",
                tool_name=normalized_name,
                task_ref="",
                status="unknown_outcome",
                terminal=False,
                started=started,
                error_code="cancelled_during_invoke",
            )
            raise
        except Exception as exc:
            self._record_ledger(
                call_ref=call_ref,
                operation="call",
                tool_name=normalized_name,
                task_ref="",
                status="failed",
                terminal=True,
                started=started,
                error_code=f"host_invoke_{type(exc).__name__}",
            )
            return BridgeCallResult(
                kind="error",
                call_ref=call_ref,
                tool_name=normalized_name,
                status="failed",
                error={
                    "code": f"host_invoke_{type(exc).__name__}",
                    "message": str(exc) or type(exc).__name__,
                },
            )

        if outcome.status in _BACKGROUND_STATUSES:
            task_ref = str(outcome.task_ref or outcome.job_id or "").strip()
            if not task_ref:
                self._record_ledger(
                    call_ref=call_ref,
                    operation="call",
                    tool_name=normalized_name,
                    task_ref="",
                    status="failed",
                    terminal=True,
                    started=started,
                    error_code="missing_task_reference",
                )
                return BridgeCallResult(
                    kind="error",
                    call_ref=call_ref,
                    tool_name=normalized_name,
                    status="failed",
                    error={
                        "code": "missing_task_reference",
                        "message": "Background tool response omitted task_ref/job_id.",
                    },
                )
            with self._lock:
                self._owned_tasks[task_ref] = BridgeTaskHandle(
                    task_ref=task_ref,
                    tool_name=normalized_name,
                    call_ref=call_ref,
                    status=outcome.status,
                    control_state=outcome.control_state or ("paused" if outcome.status == "paused" else "running"),
                    job_id=outcome.job_id,
                    terminal=False,
                )
            effective_timeout = self._default_wait_timeout_seconds if wait_limit is None else wait_limit
            waited = await self.wait(
                task_ref,
                timeout_seconds=effective_timeout,
                await_terminal=True,
                call_id=call_ref,
            )
            if waited.terminal and waited.result is not None:
                self._record_ledger(
                    call_ref=call_ref,
                    operation="call",
                    tool_name=normalized_name,
                    task_ref=task_ref,
                    status=waited.result.status,
                    terminal=True,
                    started=started,
                    error_code=(waited.result.error or {}).get("code", "") if waited.result.kind == "error" else "",
                )
                return waited.result
            err = waited.error or {
                "code": "tool_wait_timeout",
                "message": f"Task {task_ref} remained {waited.status} after wait window.",
                "task_ref": task_ref,
            }
            self._record_ledger(
                call_ref=call_ref,
                operation="call",
                tool_name=normalized_name,
                task_ref=task_ref,
                status=waited.status,
                terminal=False,
                started=started,
                error_code=str(err.get("code") or "tool_wait_timeout"),
            )
            return BridgeCallResult(
                kind="error",
                call_ref=call_ref,
                tool_name=normalized_name,
                status=waited.status,
                task_ref=task_ref,
                error=err,
            )

        result = _outcome_to_call_result(outcome, call_ref=call_ref, tool_name=normalized_name)
        self._record_ledger(
            call_ref=call_ref,
            operation="call",
            tool_name=normalized_name,
            task_ref=result.task_ref,
            status=result.status,
            terminal=True,
            started=started,
            error_code=(result.error or {}).get("code", "") if result.kind == "error" else "",
        )
        return result

    async def start(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        *,
        call_id: str = "",
    ) -> BridgeTaskHandle:
        """Start a child tool in background mode and return an explicit task handle."""

        started = time.monotonic()
        call_ref = self._next_call_ref(call_id)
        normalized_name, args = self._validate_tool_call(tool_name, arguments)
        if self._is_cancelled():
            raise BridgeError("bridge_cancelled", "Orchestration execution was cancelled.")

        try:
            raw = await _maybe_await(
                self._invoke_tool(
                    BridgeInvokeRequest(
                        tool_name=normalized_name,
                        arguments=args,
                        background=True,
                        call_id=call_ref,
                    )
                )
            )
            outcome = _normalize_outcome(raw)
        except asyncio.CancelledError:
            self._record_ledger(
                call_ref=call_ref,
                operation="start",
                tool_name=normalized_name,
                task_ref="",
                status="unknown_outcome",
                terminal=False,
                started=started,
                error_code="cancelled_during_invoke",
            )
            raise
        if outcome.status in _BACKGROUND_STATUSES:
            task_ref = str(outcome.task_ref or outcome.job_id or "").strip()
            if not task_ref:
                raise BridgeError(
                    "missing_task_reference",
                    f"Background start for {normalized_name!r} omitted task_ref/job_id.",
                )
            handle = BridgeTaskHandle(
                task_ref=task_ref,
                tool_name=normalized_name,
                call_ref=call_ref,
                status=outcome.status,
                control_state=outcome.control_state or ("paused" if outcome.status == "paused" else "running"),
                job_id=outcome.job_id,
                terminal=False,
            )
            with self._lock:
                self._owned_tasks[task_ref] = handle
            self._record_ledger(
                call_ref=call_ref,
                operation="start",
                tool_name=normalized_name,
                task_ref=task_ref,
                status=handle.status,
                terminal=False,
                started=started,
            )
            return handle

        # The tool completed or failed synchronously before yielding a background job.
        resolved_ref = str(outcome.task_ref or outcome.job_id or f"sync:{call_ref}").strip()
        call_result = _outcome_to_call_result(
            outcome,
            call_ref=call_ref,
            tool_name=normalized_name,
            task_ref=resolved_ref,
        )
        handle = BridgeTaskHandle(
            task_ref=resolved_ref,
            tool_name=normalized_name,
            call_ref=call_ref,
            status=call_result.status,
            control_state="stopped" if call_result.status == "cancelled" else "terminal",
            job_id=outcome.job_id,
            terminal=True,
            result=call_result,
        )
        with self._lock:
            self._owned_tasks[resolved_ref] = handle
            self._terminal_results[resolved_ref] = call_result
        self._record_ledger(
            call_ref=call_ref,
            operation="start",
            tool_name=normalized_name,
            task_ref=resolved_ref,
            status=handle.status,
            terminal=True,
            started=started,
            error_code=(call_result.error or {}).get("code", "") if call_result.kind == "error" else "",
        )
        return handle

    async def wait(
        self,
        task_ref: str,
        *,
        timeout_seconds: float | None = None,
        await_terminal: bool = True,
        call_id: str = "",
    ) -> BridgeTaskStatus:
        """Wait for a started/background task up to ``timeout_seconds`` (or until terminal)."""

        started = time.monotonic()
        call_ref = self._next_call_ref(call_id)
        normalized_ref = str(task_ref or "").strip()
        if not normalized_ref:
            raise BridgeError("task_reference_required", "task_ref must be a non-empty string.")
        wait_limit = _validate_timeout(timeout_seconds, "timeout_seconds")

        with self._lock:
            cached = self._terminal_results.get(normalized_ref)
            owned = self._owned_tasks.get(normalized_ref)
        if cached is not None:
            return BridgeTaskStatus(
                task_ref=normalized_ref,
                status=cached.status,
                terminal=True,
                control_state=owned.control_state if owned is not None else "terminal",
                result=cached,
            )

        if self._wait_task is None:
            err = {
                "code": "wait_callback_unavailable",
                "message": "Host wait_task callback is not configured.",
                "task_ref": normalized_ref,
            }
            return BridgeTaskStatus(
                task_ref=normalized_ref,
                status="unavailable",
                terminal=False,
                error=err,
            )

        tool_name = owned.tool_name if owned is not None else ""
        deadline = None if wait_limit is None else (time.monotonic() + wait_limit)
        last_status = owned.status if owned is not None else "running"
        last_control = owned.control_state if owned is not None else "running"

        while True:
            if self._is_cancelled():
                return BridgeTaskStatus(
                    task_ref=normalized_ref,
                    status=last_status,
                    terminal=False,
                    control_state=last_control,
                    error={
                        "code": "bridge_cancelled",
                        "message": "Wait aborted because orchestration execution was cancelled.",
                        "task_ref": normalized_ref,
                    },
                )

            if deadline is None:
                slice_wait = self._max_wait_slice_seconds
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return BridgeTaskStatus(
                        task_ref=normalized_ref,
                        status=last_status,
                        terminal=False,
                        control_state=last_control,
                        error={
                            "code": "tool_wait_timeout",
                            "message": f"Task {normalized_ref} is still {last_status} after {wait_limit}s.",
                            "task_ref": normalized_ref,
                        },
                    )
                slice_wait = min(remaining, self._max_wait_slice_seconds)

            iteration_start = time.monotonic()
            try:
                raw = await _maybe_await(
                    self._wait_task(
                        BridgeWaitRequest(
                            task_ref=normalized_ref,
                            wait_seconds=slice_wait,
                            call_id=call_ref,
                        )
                    )
                )
                outcome = _normalize_outcome(raw)
            except asyncio.CancelledError:
                self._record_ledger(
                    call_ref=call_ref,
                    operation="wait",
                    tool_name=tool_name,
                    task_ref=normalized_ref,
                    status="unknown_outcome",
                    terminal=False,
                    started=started,
                    error_code="cancelled_during_wait",
                )
                raise
            except Exception as exc:
                return BridgeTaskStatus(
                    task_ref=normalized_ref,
                    status="unknown",
                    terminal=False,
                    control_state=last_control,
                    error={
                        "code": f"host_wait_{type(exc).__name__}",
                        "message": str(exc) or type(exc).__name__,
                        "task_ref": normalized_ref,
                    },
                )

            status = _normalize_status(outcome.status, default=last_status)
            last_control = outcome.control_state or last_control
            if status in _BACKGROUND_STATUSES:
                last_status = status
                with self._lock:
                    prev = self._owned_tasks.get(normalized_ref)
                    if prev is not None:
                        self._owned_tasks[normalized_ref] = BridgeTaskHandle(
                            task_ref=prev.task_ref,
                            tool_name=prev.tool_name,
                            call_ref=prev.call_ref,
                            status=status,
                            control_state=last_control,
                            job_id=outcome.job_id or prev.job_id,
                            terminal=False,
                        )
                if not await_terminal:
                    return BridgeTaskStatus(
                        task_ref=normalized_ref,
                        status=status,
                        terminal=False,
                        control_state=last_control,
                    )
                if deadline is not None and deadline - time.monotonic() <= 0:
                    return BridgeTaskStatus(
                        task_ref=normalized_ref,
                        status=status,
                        terminal=False,
                        control_state=last_control,
                        error={
                            "code": "tool_wait_timeout",
                            "message": f"Task {normalized_ref} is still {status} after {wait_limit}s.",
                            "task_ref": normalized_ref,
                        },
                    )
                if self._poll_interval_seconds > 0 and (time.monotonic() - iteration_start) < self._poll_interval_seconds:
                    await asyncio.sleep(self._poll_interval_seconds)
                continue

            if status == "unknown":
                return BridgeTaskStatus(
                    task_ref=normalized_ref,
                    status="unknown",
                    terminal=False,
                    control_state=last_control,
                    error={
                        "code": outcome.error_code or "task_reference_unknown",
                        "message": outcome.error_message or f"Task {normalized_ref} is unknown.",
                        "task_ref": normalized_ref,
                    },
                )

            # Terminal outcome observed.
            call_result = _outcome_to_call_result(
                outcome,
                call_ref=call_ref,
                tool_name=tool_name,
                task_ref=normalized_ref,
            )
            with self._lock:
                self._terminal_results[normalized_ref] = call_result
                prev = self._owned_tasks.get(normalized_ref)
                if prev is not None:
                    self._owned_tasks[normalized_ref] = BridgeTaskHandle(
                        task_ref=prev.task_ref,
                        tool_name=prev.tool_name,
                        call_ref=prev.call_ref,
                        status=call_result.status,
                        control_state="stopped" if call_result.status == "cancelled" else "terminal",
                        job_id=outcome.job_id or prev.job_id,
                        terminal=True,
                        result=call_result,
                    )
            self._record_ledger(
                call_ref=call_ref,
                operation="wait",
                tool_name=tool_name,
                task_ref=normalized_ref,
                status=call_result.status,
                terminal=True,
                started=started,
                error_code=(call_result.error or {}).get("code", "") if call_result.kind == "error" else "",
            )
            return BridgeTaskStatus(
                task_ref=normalized_ref,
                status=call_result.status,
                terminal=True,
                control_state="stopped" if call_result.status == "cancelled" else "terminal",
                result=call_result,
            )

    async def cancel(
        self,
        task_ref: str,
        *,
        call_id: str = "",
    ) -> BridgeCancelResult:
        """Request cancellation of a child task without fabricating confirmation."""

        started = time.monotonic()
        call_ref = self._next_call_ref(call_id)
        normalized_ref = str(task_ref or "").strip()
        if not normalized_ref:
            raise BridgeError("task_reference_required", "task_ref must be a non-empty string.")

        with self._lock:
            cached = self._terminal_results.get(normalized_ref)
            owned = self._owned_tasks.get(normalized_ref)
        if cached is not None:
            return BridgeCancelResult(
                ok=True,
                task_ref=normalized_ref,
                status="already_terminal",
                confirmed=True,
                reason=f"task_already_{cached.status}",
            )

        if self._cancel_task is None:
            return BridgeCancelResult(
                ok=False,
                task_ref=normalized_ref,
                status="unavailable",
                confirmed=False,
                reason="cancel_callback_unavailable",
                error={
                    "code": "cancel_callback_unavailable",
                    "message": "Host cancel_task callback is not configured.",
                    "task_ref": normalized_ref,
                },
            )

        tool_name = owned.tool_name if owned is not None else ""
        try:
            raw = await _maybe_await(
                self._cancel_task(
                    BridgeCancelRequest(
                        task_ref=normalized_ref,
                        call_id=call_ref,
                    )
                )
            )
            outcome = _normalize_outcome(raw)
        except asyncio.CancelledError:
            self._record_ledger(
                call_ref=call_ref,
                operation="cancel",
                tool_name=tool_name,
                task_ref=normalized_ref,
                status="unknown_outcome",
                terminal=False,
                started=started,
                error_code="cancelled_during_cancel",
            )
            raise
        except Exception as exc:
            err_code = f"host_cancel_{type(exc).__name__}"
            self._record_ledger(
                call_ref=call_ref,
                operation="cancel",
                tool_name=tool_name,
                task_ref=normalized_ref,
                status="cancel_failed",
                terminal=False,
                started=started,
                error_code=err_code,
            )
            return BridgeCancelResult(
                ok=False,
                task_ref=normalized_ref,
                status="cancel_failed",
                confirmed=False,
                reason=err_code,
                error={"code": err_code, "message": str(exc) or type(exc).__name__, "task_ref": normalized_ref},
            )

        status = _normalize_status(outcome.status)
        reason = outcome.reason or outcome.error_code or status
        if status in {"cancelled", "already_terminal", "succeeded", "failed"}:
            terminal_result = _outcome_to_call_result(
                outcome,
                call_ref=call_ref,
                tool_name=tool_name,
                task_ref=normalized_ref,
            )
            with self._lock:
                self._terminal_results[normalized_ref] = terminal_result
                if owned is not None:
                    self._owned_tasks[normalized_ref] = BridgeTaskHandle(
                        task_ref=owned.task_ref,
                        tool_name=owned.tool_name,
                        call_ref=owned.call_ref,
                        status=status if status != "already_terminal" else owned.status,
                        control_state="stopped" if status == "cancelled" else "terminal",
                        job_id=owned.job_id,
                        terminal=True,
                        result=terminal_result,
                    )
            self._record_ledger(
                call_ref=call_ref,
                operation="cancel",
                tool_name=tool_name,
                task_ref=normalized_ref,
                status=status,
                terminal=True,
                started=started,
            )
            return BridgeCancelResult(
                ok=True,
                task_ref=normalized_ref,
                status=status,
                confirmed=True,
                reason=reason,
            )

        if status == "cancelling":
            self._record_ledger(
                call_ref=call_ref,
                operation="cancel",
                tool_name=tool_name,
                task_ref=normalized_ref,
                status="cancelling",
                terminal=False,
                started=started,
            )
            return BridgeCancelResult(
                ok=True,
                task_ref=normalized_ref,
                status="cancelling",
                confirmed=False,
                reason=reason or "cancel_requested",
            )

        err_code = outcome.error_code or reason or status or "cancel_failed"
        self._record_ledger(
            call_ref=call_ref,
            operation="cancel",
            tool_name=tool_name,
            task_ref=normalized_ref,
            status=status or "cancel_failed",
            terminal=False,
            started=started,
            error_code=err_code,
        )
        return BridgeCancelResult(
            ok=False,
            task_ref=normalized_ref,
            status=status or "cancel_failed",
            confirmed=False,
            reason=reason,
            error={
                "code": err_code,
                "message": outcome.error_message or reason or "Cancellation not confirmed.",
                "task_ref": normalized_ref,
            },
        )

    async def cancel_active_children(self) -> list[BridgeCancelResult]:
        """Request cancellation for every non-terminal task started by this bridge."""

        with self._lock:
            pending_refs = [
                ref
                for ref, handle in self._owned_tasks.items()
                if not handle.terminal and ref not in self._terminal_results
            ]
        results: list[BridgeCancelResult] = []
        for ref in pending_refs:
            results.append(await self.cancel(ref))
        return results

    def _handle_workspace_tool(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if self._workspace_tx is None:
            raise BridgeError(
                "workspace_transaction_unavailable",
                "No WorkspaceTransaction is bound to this orchestration bridge.",
            )
        op = tool_name.split(".", 1)[1] if "." in tool_name else ""
        try:
            if op == "get":
                key = arguments.get("key")
                default = arguments.get("default")
                return {"kind": "ok", "data": self._workspace_tx.get(key, default=default)}  # type: ignore[arg-type]
            if op == "set":
                key = arguments.get("key")
                value = arguments.get("value")
                expected_rev = arguments.get("expected_revision")
                entry = self._workspace_tx.set(key, value, expected_revision=expected_rev)  # type: ignore[arg-type]
                return {"kind": "ok", "data": entry.to_dict()}
            if op == "list":
                return {"kind": "ok", "data": self._workspace_tx.list().to_dict()}
            if op == "delete":
                key = arguments.get("key")
                expected_rev = arguments.get("expected_revision")
                deleted = self._workspace_tx.delete(key, expected_revision=expected_rev)  # type: ignore[arg-type]
                return {"kind": "ok", "data": deleted}
            if op == "clear":
                count = self._workspace_tx.clear()
                return {"kind": "ok", "data": count}
        except WorkspaceError as exc:
            return {
                "kind": "error",
                "error": {"code": exc.code, "message": exc.message},
            }
        raise BridgeError("unsupported_workspace_operation", f"Unsupported workspace operation: {tool_name!r}")

    async def handle_request(self, request: Any) -> dict[str, Any]:
        """Handle a ``ToolCallRequest`` (or mapping) from the JS runtime RPC layer."""

        if isinstance(request, Mapping):
            operation = str(request.get("operation") or "call").strip().lower()
            tool_name = str(request.get("tool_name") or "")
            arguments = request.get("arguments")
            task_ref = request.get("task_ref")
            timeout_seconds = request.get("timeout_seconds")
            call_id = str(request.get("call_id") or "")
        else:
            operation = str(getattr(request, "operation", "call") or "call").strip().lower()
            tool_name = str(getattr(request, "tool_name", "") or "")
            arguments = getattr(request, "arguments", None)
            task_ref = getattr(request, "task_ref", None)
            timeout_seconds = getattr(request, "timeout_seconds", None)
            call_id = str(getattr(request, "call_id", "") or "")

        if tool_name.startswith("workspace."):
            args = dict(arguments) if isinstance(arguments, Mapping) else {}
            try:
                return self._handle_workspace_tool(tool_name, args)
            except BridgeError as exc:
                return {"kind": "error", "error": {"code": exc.code, "message": exc.message}}

        try:
            if operation == "call":
                return (
                    await self.call(
                        tool_name,
                        arguments,
                        timeout_seconds=timeout_seconds,
                        call_id=call_id,
                    )
                ).to_dict()
            if operation == "start":
                return (
                    await self.start(
                        tool_name,
                        arguments,
                        call_id=call_id,
                    )
                ).to_dict()
            if operation == "wait":
                return (
                    await self.wait(
                        str(task_ref or ""),
                        timeout_seconds=timeout_seconds,
                        await_terminal=True,
                        call_id=call_id,
                    )
                ).to_dict()
            if operation == "cancel":
                return (
                    await self.cancel(
                        str(task_ref or ""),
                        call_id=call_id,
                    )
                ).to_dict()
        except BridgeError as exc:
            return {
                "kind": "error",
                "error": {"code": exc.code, "message": exc.message, "task_ref": exc.task_ref},
            }
        except ValueError as exc:
            return {
                "kind": "error",
                "error": {"code": "invalid_request", "message": str(exc)},
            }

        return {
            "kind": "error",
            "error": {
                "code": "unsupported_operation",
                "message": f"Unsupported orchestration bridge operation: {operation!r}",
            },
        }


__all__ = [
    "BridgeCallResult",
    "BridgeCancelRequest",
    "BridgeCancelResult",
    "BridgeDispatchOutcome",
    "BridgeError",
    "BridgeInvokeRequest",
    "BridgeLedgerEntry",
    "BridgeOperation",
    "BridgeResultKind",
    "BridgeTaskHandle",
    "BridgeTaskStatus",
    "BridgeWaitRequest",
    "DEFAULT_BLOCKED_ORCHESTRATION_TOOLS",
    "OrchestrationBridge",
]
