"""Host runtime managing isolated JS orchestration worker processes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Literal

from .windows_job import WindowsJobHandle, windows_creationflags
from .workspace import WorkspaceCommitResult, WorkspaceError, WorkspaceTransaction

OperationType = Literal["call", "start", "wait", "cancel"]
ExecutionStatus = Literal["completed", "error", "timeout", "cancelled", "worker_crashed"]

DEFAULT_TIMEOUT_SECONDS = 300.0
DEFAULT_MAX_CONCURRENT = 32
DEFAULT_MAX_HEAP_BYTES = 128 * 1024 * 1024
DEFAULT_MAX_PROCESS_MEMORY_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_ACTIVE_PROCESSES = 1
DEFAULT_MAX_OUTPUT_BYTES = 1024 * 1024
DEFAULT_MAX_CONSOLE_ENTRIES = 200
DEFAULT_MAX_CONSOLE_BYTES = 256 * 1024
DEFAULT_INFLIGHT_DRAIN_SECONDS = 2.0

_WORKER_SCRIPT_PATH = Path(__file__).resolve().with_name("worker.py")

_MINIMAL_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "LD_LIBRARY_PATH",
)


def _validate_positive_optional_int(value: int | None, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer or None")
    return value


def _validate_positive_float(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"{field_name} must be a positive number")
    return float(value)


def _validate_non_negative_float(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative number")
    return float(value)


@dataclass(frozen=True)
class ToolCallRequest:
    """Structured RPC request emitted by the JS worker for host tool/task dispatch."""

    call_id: str
    operation: OperationType = "call"
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    task_ref: str | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class RuntimeConfig:
    """Configurable isolation, resource, and concurrency limits for JS worker execution.

    ``disallow_code_generation_from_strings`` defaults to ``False`` so standard JS
    ``eval`` / ``new Function`` remain available inside the already-isolated worker
    (which has no filesystem, network, process, or environment access, and never
    auto-evaluates tool payloads). Callers that want stricter string-eval blocking
    may explicitly set it to ``True`` to pass V8 ``--disallow-code-generation-from-strings``.
    """

    default_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_concurrent: int = DEFAULT_MAX_CONCURRENT
    max_heap_bytes: int | None = DEFAULT_MAX_HEAP_BYTES
    max_process_memory_bytes: int | None = DEFAULT_MAX_PROCESS_MEMORY_BYTES
    max_active_processes: int | None = DEFAULT_MAX_ACTIVE_PROCESSES
    max_output_bytes: int | None = DEFAULT_MAX_OUTPUT_BYTES
    max_tool_calls: int | None = None
    max_console_entries: int | None = DEFAULT_MAX_CONSOLE_ENTRIES
    max_console_bytes: int | None = DEFAULT_MAX_CONSOLE_BYTES
    disallow_code_generation_from_strings: bool = False
    kill_wait_seconds: float = 5.0
    inflight_drain_seconds: float = DEFAULT_INFLIGHT_DRAIN_SECONDS

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "default_timeout_seconds",
            _validate_positive_float(self.default_timeout_seconds, "default_timeout_seconds"),
        )
        if isinstance(self.max_concurrent, bool) or not isinstance(self.max_concurrent, int) or self.max_concurrent <= 0:
            raise ValueError("max_concurrent must be a positive integer")
        object.__setattr__(
            self,
            "max_heap_bytes",
            _validate_positive_optional_int(self.max_heap_bytes, "max_heap_bytes"),
        )
        object.__setattr__(
            self,
            "max_process_memory_bytes",
            _validate_positive_optional_int(self.max_process_memory_bytes, "max_process_memory_bytes"),
        )
        object.__setattr__(
            self,
            "max_active_processes",
            _validate_positive_optional_int(self.max_active_processes, "max_active_processes"),
        )
        object.__setattr__(
            self,
            "max_output_bytes",
            _validate_positive_optional_int(self.max_output_bytes, "max_output_bytes"),
        )
        object.__setattr__(
            self,
            "max_tool_calls",
            _validate_positive_optional_int(self.max_tool_calls, "max_tool_calls"),
        )
        object.__setattr__(
            self,
            "max_console_entries",
            _validate_positive_optional_int(self.max_console_entries, "max_console_entries"),
        )
        object.__setattr__(
            self,
            "max_console_bytes",
            _validate_positive_optional_int(self.max_console_bytes, "max_console_bytes"),
        )
        object.__setattr__(
            self,
            "kill_wait_seconds",
            _validate_positive_float(self.kill_wait_seconds, "kill_wait_seconds"),
        )
        object.__setattr__(
            self,
            "inflight_drain_seconds",
            _validate_non_negative_float(self.inflight_drain_seconds, "inflight_drain_seconds"),
        )


@dataclass(frozen=True)
class RuntimeErrorInfo:
    """Structured error receipt returned to callers without host Python tracebacks."""

    code: str
    message: str
    phase: str = ""
    js_name: str | None = None
    js_stack: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "phase": self.phase,
        }
        if self.js_name is not None:
            payload["js_name"] = self.js_name
        if self.js_stack is not None:
            payload["js_stack"] = self.js_stack
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass(frozen=True)
class ConsoleEntry:
    """Single full console diagnostic entry captured without body truncation."""

    seq: int
    level: str
    message: str
    byte_length: int


@dataclass(frozen=True)
class RuntimeDiagnostics:
    """Execution telemetry and non-model console diagnostics."""

    duration_ms: float
    tool_call_count: int = 0
    workspace_call_count: int = 0
    max_concurrent_observed: int = 0
    worker_pid: int | None = None
    worker_exit_code: int | None = None
    job_object_active: bool = False
    job_object_error: str | None = None
    killed: bool = False
    console_entries: tuple[ConsoleEntry, ...] = ()
    console_total_count: int = 0
    console_dropped_count: int = 0
    console_overflow: bool = False
    console_overflow_reason: str | None = None
    worker_in_flight_calls: tuple[dict[str, Any], ...] = ()
    unsettled_inflight_calls: tuple[dict[str, Any], ...] = ()
    cleanup_results: tuple[dict[str, Any], ...] = ()
    stderr_text: str = ""


@dataclass(frozen=True)
class RuntimeResult:
    """Complete outcome of one isolated JS orchestration execution."""

    ok: bool
    status: ExecutionStatus
    value: Any = None
    error: RuntimeErrorInfo | None = None
    diagnostics: RuntimeDiagnostics | None = None
    workspace_commit: WorkspaceCommitResult | None = None


InvokeCallback = Callable[[ToolCallRequest], Awaitable[Any] | Any]
HookCallback = Callable[[], Awaitable[Any] | Any]


async def _invoke_hook(hook: HookCallback | None) -> tuple[bool, Any, dict[str, Any] | None]:
    if hook is None:
        return True, None, None
    try:
        maybe_awaitable = hook()
        if inspect.isawaitable(maybe_awaitable):
            return True, await maybe_awaitable, None
        return True, maybe_awaitable, None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return False, None, {
            "ok": False,
            "error": {
                "code": f"hook_{type(exc).__name__}",
                "message": str(exc) or type(exc).__name__,
            },
        }


def _build_minimal_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for key in _MINIMAL_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["PYTHONUTF8"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _resolve_worker_command() -> list[str]:
    """Build the isolated Python command without Windows venv launcher stub overhead.

    On Windows, ``.venv/Scripts/python.exe`` is a small stub that spawns
    ``sys._base_executable`` as a child process, which conflicts with a strict
    ``ActiveProcessLimit=1`` Job Object. Launching ``sys._base_executable``
    directly with ``-I -u`` and explicit venv ``site-packages`` runs in a
    single OS process.
    """

    base_exe = getattr(sys, "_base_executable", None) or sys.executable
    if os.path.normcase(os.path.abspath(base_exe)) != os.path.normcase(os.path.abspath(sys.executable)):
        exe = base_exe
    else:
        exe = sys.executable

    cmd = [exe, "-I", "-u", str(_WORKER_SCRIPT_PATH)]
    if exe != sys.executable:
        seen: set[str] = set()
        for entry in sys.path:
            if not entry:
                continue
            norm = os.path.normcase(os.path.abspath(entry))
            if "site-packages" in norm and os.path.isdir(entry) and norm not in seen:
                seen.add(norm)
                cmd.extend(["--site-dir", entry])
    return cmd


def _parse_console_entries(raw: Any) -> tuple[ConsoleEntry, ...]:
    if not isinstance(raw, list):
        return ()
    out: list[ConsoleEntry] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append(
            ConsoleEntry(
                seq=int(item.get("seq", 0)),
                level=str(item.get("level", "log")),
                message=str(item.get("message", "")),
                byte_length=int(item.get("byte_length", 0)),
            )
        )
    return tuple(out)


def _parse_dict_tuple(raw: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(dict(item))
    return tuple(out)


def _normalize_cleanup_results(raw: Any) -> tuple[dict[str, Any], ...]:
    if raw is None:
        return ()
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: list[dict[str, Any]] = []
    for item in items:
        if item is None:
            continue
        to_dict = getattr(item, "to_dict", None)
        if callable(to_dict):
            try:
                converted = to_dict()
                if isinstance(converted, dict):
                    out.append(converted)
                    continue
            except Exception as exc:
                out.append({"ok": False, "error": {"code": "cleanup_serialize_error", "message": str(exc)}})
                continue
        if isinstance(item, dict):
            out.append(dict(item))
        else:
            out.append({"value": str(item)})
    return tuple(out)


def _build_diagnostics(
    raw_diag: dict[str, Any] | None,
    *,
    duration_ms: float,
    worker_pid: int | None,
    worker_exit_code: int | None,
    job_handle: WindowsJobHandle | None,
    killed: bool,
    stderr_text: str,
    unsettled_inflight_calls: tuple[dict[str, Any], ...] = (),
    cleanup_results: tuple[dict[str, Any], ...] = (),
) -> RuntimeDiagnostics:
    diag = raw_diag if isinstance(raw_diag, dict) else {}
    job_status = job_handle.status if job_handle is not None else None
    return RuntimeDiagnostics(
        duration_ms=duration_ms,
        tool_call_count=int(diag.get("tool_call_count", 0) or 0),
        workspace_call_count=int(diag.get("workspace_call_count", 0) or 0),
        max_concurrent_observed=int(diag.get("max_concurrent_observed", 0) or 0),
        worker_pid=worker_pid,
        worker_exit_code=worker_exit_code,
        job_object_active=bool(job_status.active) if job_status is not None else False,
        job_object_error=job_status.error if job_status is not None else None,
        killed=killed,
        console_entries=_parse_console_entries(diag.get("console_entries")),
        console_total_count=int(diag.get("console_total_count", 0) or 0),
        console_dropped_count=int(diag.get("console_dropped_count", 0) or 0),
        console_overflow=bool(diag.get("console_overflow", False)),
        console_overflow_reason=(
            str(diag["console_overflow_reason"])
            if diag.get("console_overflow_reason") is not None
            else None
        ),
        worker_in_flight_calls=_parse_dict_tuple(diag.get("in_flight_calls")),
        unsettled_inflight_calls=unsettled_inflight_calls,
        cleanup_results=cleanup_results,
        stderr_text=stderr_text,
    )


def _execute_workspace_call(
    tx: WorkspaceTransaction | None,
    tool_name: str,
    arguments: dict[str, Any],
) -> Any:
    if tx is None:
        raise WorkspaceError(
            "workspace_unavailable",
            "No workspace transaction is attached to this execution.",
        )

    action = tool_name.split(".", 1)[1] if "." in tool_name else ""
    if action == "get":
        if "key" not in arguments:
            raise WorkspaceError("workspace_key_error", "workspace.get requires a key argument.")
        return tx.get(arguments["key"], arguments.get("default"))
    if action == "set":
        if "key" not in arguments:
            raise WorkspaceError("workspace_key_error", "workspace.set requires a key argument.")
        if "value" not in arguments:
            raise WorkspaceError("workspace_value_error", "workspace.set requires a value argument.")
        expected_revision = arguments.get("expected_revision")
        entry = tx.set(
            arguments["key"],
            arguments["value"],
            expected_revision=expected_revision,
        )
        return entry.to_dict()
    if action == "list":
        return tx.list().to_dict()
    if action == "delete":
        if "key" not in arguments:
            raise WorkspaceError("workspace_key_error", "workspace.delete requires a key argument.")
        expected_revision = arguments.get("expected_revision")
        return tx.delete(arguments["key"], expected_revision=expected_revision)
    if action == "clear":
        return tx.clear()
    raise WorkspaceError("workspace_unknown_operation", f"Unsupported workspace operation: {tool_name}")


def _extract_error_payload(exc: Exception) -> dict[str, Any]:
    code = getattr(exc, "code", None)
    if not isinstance(code, str) or not code:
        code = "tool_execution_error"
    message = getattr(exc, "message", None)
    if not isinstance(message, str) or not message:
        message = f"{type(exc).__name__}: {exc}"
    payload: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": bool(getattr(exc, "retryable", False)),
    }
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        payload["details"] = details
    return payload


async def _terminate_worker(
    proc: asyncio.subprocess.Process | None,
    job_handle: WindowsJobHandle | None,
    *,
    wait_seconds: float,
) -> bool:
    killed = False
    if job_handle is not None and job_handle.active:
        if job_handle.terminate(1):
            killed = True
    if proc is not None and proc.returncode is None:
        with suppress(ProcessLookupError, OSError):
            proc.kill()
            killed = True
        with suppress(asyncio.TimeoutError, ProcessLookupError, OSError):
            await asyncio.wait_for(proc.wait(), timeout=wait_seconds)
    return killed


async def execute(
    code: str,
    invoke_callback: InvokeCallback | None = None,
    *,
    workspace_transaction: WorkspaceTransaction | None = None,
    preamble_js: str = "",
    config: RuntimeConfig | None = None,
    timeout_seconds: float | None = None,
    cancel_event: asyncio.Event | None = None,
    on_abort: HookCallback | None = None,
    cleanup_callback: HookCallback | None = None,
    cleanup_on_complete: bool = False,
) -> RuntimeResult:
    """Execute ``code`` in an isolated V8 worker process with async tool bridging.

    On normal completion, commits ``workspace_transaction`` (if provided) and reports
    commit failures cleanly instead of returning a false success. On errors, timeouts,
    worker crashes, or cancellation, discards ``workspace_transaction`` uncommitted writes.

    When exiting with in-flight host RPC callbacks (e.g. unawaited JS calls, timeouts,
    ``cancel_event``, or outer ``asyncio.Task.cancel()``), ``runtime`` triggers ``on_abort``
    and allows up to ``config.inflight_drain_seconds`` for in-flight registration callbacks
    to settle cleanly before running ``cleanup_callback`` (such as
    ``bridge.cancel_active_children``) and only cancels tasks that remain stuck afterward.
    """

    if not isinstance(code, str):
        raise TypeError("code must be a str")
    if not isinstance(preamble_js, str):
        raise TypeError("preamble_js must be a str")
    if workspace_transaction is not None and not isinstance(workspace_transaction, WorkspaceTransaction):
        raise TypeError("workspace_transaction must be a WorkspaceTransaction or None")

    cfg = config if config is not None else RuntimeConfig()
    if not isinstance(cfg, RuntimeConfig):
        raise TypeError("config must be a RuntimeConfig or None")

    effective_timeout = (
        cfg.default_timeout_seconds
        if timeout_seconds is None
        else _validate_positive_float(timeout_seconds, "timeout_seconds")
    )

    started_at = time.monotonic()
    deadline = started_at + effective_timeout
    stream_limit = max(64 * 1024 * 1024, (cfg.max_output_bytes or 0) * 4 + 1024 * 1024)

    tmpdir = tempfile.TemporaryDirectory(prefix="akane_orch_worker_")
    proc: asyncio.subprocess.Process | None = None
    job_handle: WindowsJobHandle | None = None
    active_call_tasks: set[asyncio.Task[None]] = set()
    active_call_meta: dict[asyncio.Task[None], dict[str, Any]] = {}
    stderr_task: asyncio.Task[bytes] | None = None
    killed = False
    last_diag: dict[str, Any] | None = None
    abort_hook_fired = False

    def safe_discard_workspace() -> None:
        if workspace_transaction is not None:
            with suppress(Exception):
                workspace_transaction.discard()

    async def fire_on_abort() -> None:
        nonlocal abort_hook_fired
        if abort_hook_fired or on_abort is None:
            return
        abort_hook_fired = True
        await _invoke_hook(on_abort)

    async def settle_inflight_and_cleanup(
        *,
        aborting: bool,
    ) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
        tracked_exit: list[tuple[asyncio.Task[None], dict[str, Any]]] = [
            (task, active_call_meta.get(task, {}))
            for task in list(active_call_tasks)
            if not task.done()
        ]
        worker_inflight = _parse_dict_tuple(
            last_diag.get("in_flight_calls") if isinstance(last_diag, dict) else None
        )

        if aborting:
            await fire_on_abort()
        elif tracked_exit:
            # Give fast unawaited callbacks a brief natural turn before aborting waits.
            quick_grace = min(0.05, cfg.inflight_drain_seconds)
            if quick_grace > 0:
                await asyncio.wait([t for t, _ in tracked_exit], timeout=quick_grace)
            else:
                await asyncio.sleep(0)
            if any(not t.done() for t, _ in tracked_exit):
                await fire_on_abort()

        still_pending = [t for t, _ in tracked_exit if not t.done()]
        if still_pending and cfg.inflight_drain_seconds > 0:
            await asyncio.wait(still_pending, timeout=cfg.inflight_drain_seconds)

        cleanup_results_list: list[dict[str, Any]] = []
        should_cleanup = (
            cleanup_callback is not None
            and (aborting or cleanup_on_complete or bool(tracked_exit) or bool(worker_inflight))
        )
        if should_cleanup:
            ok_hook, raw_cleanup, hook_err = await _invoke_hook(cleanup_callback)
            if ok_hook:
                cleanup_results_list.extend(_normalize_cleanup_results(raw_cleanup))
            elif hook_err is not None:
                cleanup_results_list.append(hook_err)

        # After drain and host cleanup, cancel any callbacks that are still stuck.
        stuck = [t for t, _ in tracked_exit if not t.done()]
        stuck_set = set(stuck)
        for task in stuck:
            task.cancel()
        if stuck:
            await asyncio.gather(*stuck, return_exceptions=True)

        unsettled_records: list[dict[str, Any]] = []
        for task, meta in tracked_exit:
            if task in stuck_set:
                disposition = "cancelled_after_drain"
            elif meta.get("stage") == "error":
                disposition = "errored_during_drain"
            elif meta.get("stage") == "cancelled":
                disposition = "cancelled_during_drain"
            else:
                disposition = "completed_during_drain"
            record: dict[str, Any] = {
                "call_id": str(meta.get("call_id") or ""),
                "operation": str(meta.get("operation") or "call"),
                "tool_name": str(meta.get("tool_name") or ""),
                "task_ref": meta.get("task_ref"),
                "disposition": disposition,
            }
            if meta.get("result_status") is not None:
                record["result_status"] = meta["result_status"]
            unsettled_records.append(record)

        return tuple(unsettled_records), tuple(cleanup_results_list)

    try:
        worker_cmd = _resolve_worker_command()
        proc = await asyncio.create_subprocess_exec(
            *worker_cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tmpdir.name,
            env=_build_minimal_env(),
            limit=stream_limit,
            creationflags=windows_creationflags(),
        )

        if proc.pid is not None:
            job_handle = WindowsJobHandle.create_and_assign(
                proc.pid,
                max_process_memory_bytes=cfg.max_process_memory_bytes,
                max_active_processes=cfg.max_active_processes,
                kill_on_job_close=True,
            )

        assert proc.stdin is not None
        assert proc.stdout is not None
        assert proc.stderr is not None

        stderr_task = asyncio.create_task(proc.stderr.read())
        stdin_lock = asyncio.Lock()

        async def send_to_worker(payload: dict[str, Any]) -> None:
            if proc is None or proc.stdin is None or proc.returncode is not None:
                return
            line = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
            async with stdin_lock:
                if proc.returncode is not None or proc.stdin.is_closing():
                    return
                proc.stdin.write(line)
                await proc.stdin.drain()

        async def dispatch_tool_call(msg: dict[str, Any], meta: dict[str, Any]) -> None:
            call_id = str(msg.get("call_id") or "")
            operation = str(msg.get("operation") or "call")
            tool_name = str(msg.get("tool_name") or "")
            raw_args = msg.get("arguments")
            arguments = raw_args if isinstance(raw_args, dict) else {}
            task_ref = msg.get("task_ref")
            call_timeout = msg.get("timeout_seconds")

            if operation not in ("call", "start", "wait", "cancel"):
                meta["stage"] = "error"
                with suppress(Exception):
                    await send_to_worker(
                        {
                            "type": "tool_result",
                            "call_id": call_id,
                            "ok": False,
                            "error": {
                                "code": "invalid_operation",
                                "message": f"Unsupported operation: {operation}",
                                "retryable": False,
                            },
                        }
                    )
                return

            if tool_name.startswith("__workspace__."):
                meta["stage"] = "invoking"
                try:
                    res = _execute_workspace_call(workspace_transaction, tool_name, arguments)
                    meta["stage"] = "completed"
                    with suppress(Exception):
                        await send_to_worker(
                            {
                                "type": "tool_result",
                                "call_id": call_id,
                                "ok": True,
                                "result": res,
                            }
                        )
                except WorkspaceError as exc:
                    meta["stage"] = "error"
                    with suppress(Exception):
                        await send_to_worker(
                            {
                                "type": "tool_result",
                                "call_id": call_id,
                                "ok": False,
                                "error": {
                                    "code": exc.code,
                                    "message": exc.message,
                                    "retryable": False,
                                },
                            }
                        )
                except Exception as exc:
                    meta["stage"] = "error"
                    with suppress(Exception):
                        await send_to_worker(
                            {
                                "type": "tool_result",
                                "call_id": call_id,
                                "ok": False,
                                "error": _extract_error_payload(exc),
                            }
                        )
                return

            if invoke_callback is None:
                meta["stage"] = "error"
                with suppress(Exception):
                    await send_to_worker(
                        {
                            "type": "tool_result",
                            "call_id": call_id,
                            "ok": False,
                            "error": {
                                "code": "tool_bridge_unavailable",
                                "message": "No invoke_callback configured for host tool calls.",
                                "retryable": False,
                            },
                        }
                    )
                return

            req = ToolCallRequest(
                call_id=call_id,
                operation=operation,  # type: ignore[arg-type]
                tool_name=tool_name,
                arguments=arguments,
                task_ref=str(task_ref) if task_ref is not None else None,
                timeout_seconds=(
                    float(call_timeout)
                    if isinstance(call_timeout, (int, float)) and not isinstance(call_timeout, bool)
                    else None
                ),
            )
            meta["stage"] = "invoking"
            try:
                maybe_awaitable = invoke_callback(req)
                if inspect.isawaitable(maybe_awaitable):
                    res = await maybe_awaitable
                else:
                    res = maybe_awaitable
                if isinstance(res, dict):
                    res_ref = res.get("task_ref")
                    if isinstance(res_ref, str) and res_ref:
                        meta["task_ref"] = res_ref
                    res_status = res.get("status")
                    if isinstance(res_status, str) and res_status:
                        meta["result_status"] = res_status
                meta["stage"] = "completed"
                # Verify result is strictly JSON-serializable before writing over IPC.
                json.dumps(res, ensure_ascii=False, allow_nan=False)
                with suppress(Exception):
                    await send_to_worker(
                        {
                            "type": "tool_result",
                            "call_id": call_id,
                            "ok": True,
                            "result": res,
                        }
                    )
            except asyncio.CancelledError:
                meta["stage"] = "cancelled"
                raise
            except Exception as exc:
                meta["stage"] = "error"
                with suppress(Exception):
                    await send_to_worker(
                        {
                            "type": "tool_result",
                            "call_id": call_id,
                            "ok": False,
                            "error": _extract_error_payload(exc),
                        }
                    )

        await send_to_worker(
            {
                "type": "run",
                "code": code,
                "preamble_js": preamble_js,
                "config": {
                    "max_heap_bytes": cfg.max_heap_bytes,
                    "max_concurrent": cfg.max_concurrent,
                    "max_tool_calls": cfg.max_tool_calls,
                    "max_output_bytes": cfg.max_output_bytes,
                    "max_console_entries": cfg.max_console_entries,
                    "max_console_bytes": cfg.max_console_bytes,
                    "disallow_code_generation_from_strings": cfg.disallow_code_generation_from_strings,
                },
            }
        )

        final_msg: dict[str, Any] | None = None
        outcome_kind: Literal["worker_msg", "cancelled", "timeout"] = "worker_msg"
        cancel_wait_task = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None

        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    outcome_kind = "cancelled"
                    break

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    outcome_kind = "timeout"
                    break

                read_task = asyncio.create_task(proc.stdout.readline())
                wait_set: set[asyncio.Task[Any]] = {read_task}
                if cancel_wait_task is not None and not cancel_wait_task.done():
                    wait_set.add(cancel_wait_task)

                done, _ = await asyncio.wait(
                    wait_set,
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )

                if not done:
                    read_task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await read_task
                    outcome_kind = "timeout"
                    break

                if cancel_wait_task is not None and cancel_wait_task in done:
                    if read_task not in done:
                        read_task.cancel()
                        with suppress(asyncio.CancelledError, Exception):
                            await read_task
                    outcome_kind = "cancelled"
                    break

                raw_line = await read_task
                if not raw_line:
                    # EOF before final result/error -> worker crashed or exited early.
                    break

                line_text = raw_line.decode("utf-8", errors="replace").strip()
                if not line_text:
                    continue
                try:
                    msg = json.loads(line_text)
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue

                msg_type = msg.get("type")
                if msg_type == "tool_call":
                    call_meta: dict[str, Any] = {
                        "call_id": str(msg.get("call_id") or ""),
                        "operation": str(msg.get("operation") or "call"),
                        "tool_name": str(msg.get("tool_name") or ""),
                        "task_ref": str(msg["task_ref"]) if msg.get("task_ref") is not None else None,
                        "stage": "queued",
                    }
                    task = asyncio.create_task(dispatch_tool_call(msg, call_meta))
                    active_call_tasks.add(task)
                    active_call_meta[task] = call_meta

                    def _on_call_done(done_task: asyncio.Task[None]) -> None:
                        active_call_tasks.discard(done_task)
                        active_call_meta.pop(done_task, None)

                    task.add_done_callback(_on_call_done)
                elif msg_type in ("result", "error"):
                    final_msg = msg
                    if isinstance(msg.get("diagnostics"), dict):
                        last_diag = msg["diagnostics"]
                    break
        finally:
            if cancel_wait_task is not None and not cancel_wait_task.done():
                cancel_wait_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_wait_task

        if outcome_kind in ("cancelled", "timeout"):
            killed = await _terminate_worker(proc, job_handle, wait_seconds=cfg.kill_wait_seconds)
            safe_discard_workspace()
            unsettled_calls, cleanup_results = await settle_inflight_and_cleanup(aborting=True)
            stderr_bytes = await stderr_task if stderr_task is not None else b""
            diag = _build_diagnostics(
                last_diag,
                duration_ms=(time.monotonic() - started_at) * 1000.0,
                worker_pid=proc.pid,
                worker_exit_code=proc.returncode,
                job_handle=job_handle,
                killed=killed,
                stderr_text=stderr_bytes.decode("utf-8", errors="replace"),
                unsettled_inflight_calls=unsettled_calls,
                cleanup_results=cleanup_results,
            )
            if outcome_kind == "cancelled":
                return RuntimeResult(
                    ok=False,
                    status="cancelled",
                    error=RuntimeErrorInfo(
                        code="execution_cancelled",
                        message="JS orchestration execution was cancelled.",
                        phase="execute",
                    ),
                    diagnostics=diag,
                )
            return RuntimeResult(
                ok=False,
                status="timeout",
                error=RuntimeErrorInfo(
                    code="execution_timeout",
                    message=f"JS orchestration execution exceeded timeout ({effective_timeout:.3f}s) and worker was terminated.",
                    phase="timeout",
                    details={"timeout_seconds": effective_timeout},
                ),
                diagnostics=diag,
            )

        if proc.stdin is not None and not proc.stdin.is_closing():
            with suppress(Exception):
                proc.stdin.close()

        with suppress(asyncio.TimeoutError, ProcessLookupError, OSError):
            await asyncio.wait_for(proc.wait(), timeout=cfg.kill_wait_seconds)
        if proc.returncode is None:
            killed = await _terminate_worker(proc, job_handle, wait_seconds=cfg.kill_wait_seconds)

        is_success = final_msg is not None and final_msg.get("type") == "result" and final_msg.get("ok") is True
        if not is_success:
            safe_discard_workspace()

        unsettled_calls, cleanup_results = await settle_inflight_and_cleanup(aborting=not is_success)

        stderr_bytes = await stderr_task if stderr_task is not None else b""
        stderr_text = stderr_bytes.decode("utf-8", errors="replace")
        duration_ms = (time.monotonic() - started_at) * 1000.0
        diag = _build_diagnostics(
            last_diag,
            duration_ms=duration_ms,
            worker_pid=proc.pid,
            worker_exit_code=proc.returncode,
            job_handle=job_handle,
            killed=killed,
            stderr_text=stderr_text,
            unsettled_inflight_calls=unsettled_calls,
            cleanup_results=cleanup_results,
        )

        if final_msg is None:
            return RuntimeResult(
                ok=False,
                status="worker_crashed",
                error=RuntimeErrorInfo(
                    code="worker_crashed",
                    message=f"JS worker exited unexpectedly (exit_code={proc.returncode}) before reporting a result.",
                    phase="worker",
                    details={"exit_code": proc.returncode},
                ),
                diagnostics=diag,
            )

        if is_success:
            commit_result: WorkspaceCommitResult | None = None
            if workspace_transaction is not None:
                commit_result = workspace_transaction.commit()
                if not commit_result.ok:
                    return RuntimeResult(
                        ok=False,
                        status="error",
                        value=final_msg.get("value"),
                        error=RuntimeErrorInfo(
                            code=commit_result.error_code or f"workspace_{commit_result.status}",
                            message=commit_result.error_message or "Workspace commit failed.",
                            phase="workspace_commit",
                        ),
                        diagnostics=diag,
                        workspace_commit=commit_result,
                    )
            return RuntimeResult(
                ok=True,
                status="completed",
                value=final_msg.get("value"),
                diagnostics=diag,
                workspace_commit=commit_result,
            )

        err_dict = final_msg.get("error") if isinstance(final_msg.get("error"), dict) else {}
        return RuntimeResult(
            ok=False,
            status="error",
            error=RuntimeErrorInfo(
                code=str(err_dict.get("code") or "js_runtime_error"),
                message=str(err_dict.get("message") or "JavaScript execution failed."),
                phase=str(err_dict.get("phase") or "execute"),
                js_name=str(err_dict["js_name"]) if err_dict.get("js_name") is not None else None,
                js_stack=str(err_dict["js_stack"]) if err_dict.get("js_stack") is not None else None,
                details=err_dict.get("details") if isinstance(err_dict.get("details"), dict) else {},
            ),
            diagnostics=diag,
        )
    except asyncio.CancelledError:
        safe_discard_workspace()
        with suppress(Exception):
            await _terminate_worker(proc, job_handle, wait_seconds=cfg.kill_wait_seconds)
        await settle_inflight_and_cleanup(aborting=True)
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await stderr_task
        raise
    finally:
        safe_discard_workspace()
        for task in list(active_call_tasks):
            if not task.done():
                task.cancel()
        if proc is not None and proc.returncode is None:
            with suppress(Exception):
                await _terminate_worker(proc, job_handle, wait_seconds=cfg.kill_wait_seconds)
        if stderr_task is not None and not stderr_task.done():
            stderr_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await stderr_task
        if job_handle is not None:
            job_handle.close()
        with suppress(OSError):
            tmpdir.cleanup()
