"""Isolated V8 worker subprocess for Akane JS tool orchestration.

This file is launched as a standalone ``python -I -u worker.py`` subprocess in a
clean temporary directory with a minimal OS environment. It imports only the
Python standard library and ``py_mini_racer``; it exposes no filesystem,
network, subprocess, or environment primitives to JavaScript.

IPC protocol over UTF-8 JSON-lines (stdin / stdout):
  Host -> Worker:
    {"type": "run", "code": str, "preamble_js": str, "config": {...}}
    {"type": "tool_result", "call_id": str, "ok": bool, "result": any, "error": {...}}
    {"type": "cancel"}
  Worker -> Host:
    {"type": "tool_call", "call_id": str, "operation": "call"|"start"|"wait"|"cancel",
     "tool_name": str, "arguments": dict, "task_ref": str|None, "timeout_seconds": float|None}
    {"type": "result", "ok": true, "value": any, "diagnostics": {...}}
    {"type": "error", "ok": false, "error": {...}, "diagnostics": {...}}
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from typing import Any


def _apply_cli_site_dirs() -> None:
    """Allow isolated base python (-I) to import venv site-packages without venv stub."""

    remaining: list[str] = [sys.argv[0]] if sys.argv else []
    args = sys.argv[1:]
    idx = 0
    extra_dirs: list[str] = []
    while idx < len(args):
        if args[idx] == "--site-dir" and idx + 1 < len(args):
            extra_dirs.append(args[idx + 1])
            idx += 2
            continue
        remaining.append(args[idx])
        idx += 1
    sys.argv[:] = remaining
    for path_str in reversed(extra_dirs):
        if path_str and path_str not in sys.path:
            sys.path.insert(0, path_str)


_apply_cli_site_dirs()

from py_mini_racer import (
    DEFAULT_V8_FLAGS,
    JSEvalException,
    JSOOMException,
    JSParseException,
    JSPromiseError,
    JSTimeoutException,
    MiniRacer,
    init_mini_racer,
)

_BOOTSTRAP_JS = r"""
(function(rawFinish, rawInvoke, rawConsole) {
  "use strict";

  const _JSON_stringify = JSON.stringify;
  const _JSON_parse = JSON.parse;
  const _Object_freeze = Object.freeze;
  const _Object_defineProperty = Object.defineProperty;
  const _Promise_resolve = Promise.resolve.bind(Promise);
  const _Error = Error;
  const _String = String;
  const _Number_isFinite = Number.isFinite;

  function makeHostError(code, message, extra) {
    const err = new _Error(typeof message === "string" && message ? message : _String(code || "tool_error"));
    err.name = "OrchestrationHostError";
    err.code = typeof code === "string" && code ? code : "tool_error";
    if (extra && typeof extra === "object") {
      if (extra.retryable !== undefined) err.retryable = Boolean(extra.retryable);
      if (extra.details !== undefined) err.details = extra.details;
      if (extra.call_id !== undefined) err.call_id = extra.call_id;
    }
    return err;
  }

  function formatConsoleArg(arg) {
    if (typeof arg === "string") return arg;
    if (arg === null) return "null";
    if (arg === undefined) return "undefined";
    if (typeof arg === "number" || typeof arg === "boolean" || typeof arg === "bigint") {
      return _String(arg);
    }
    if (arg instanceof _Error) {
      return arg.stack ? _String(arg.stack) : `${arg.name || "Error"}: ${arg.message || ""}`;
    }
    try {
      const encoded = _JSON_stringify(arg);
      if (encoded !== undefined) return encoded;
    } catch (_ignored) {
      // Fall back to String(arg) for circular objects or non-JSON values.
    }
    try {
      return _String(arg);
    } catch (_ignored) {
      return "[unprintable]";
    }
  }

  function logConsole(level, args) {
    const parts = [];
    for (let i = 0; i < args.length; i += 1) {
      parts.push(formatConsoleArg(args[i]));
    }
    rawConsole(level, parts.join(" "));
  }

  const consoleApi = _Object_freeze({
    log: (...args) => logConsole("log", args),
    info: (...args) => logConsole("info", args),
    warn: (...args) => logConsole("warn", args),
    error: (...args) => logConsole("error", args),
    debug: (...args) => logConsole("debug", args),
  });

  async function invokeHost(request) {
    if (!request || typeof request !== "object" || Array.isArray(request)) {
      throw makeHostError("invalid_request", "Host invoke request must be a plain object.");
    }
    const operation = request.operation === undefined ? "call" : request.operation;
    if (operation !== "call" && operation !== "start" && operation !== "wait" && operation !== "cancel") {
      throw makeHostError("invalid_operation", `Unsupported operation: ${_String(operation)}`);
    }
    const payload = {
      operation,
      tool_name: typeof request.tool_name === "string" ? request.tool_name : "",
      arguments:
        request.arguments && typeof request.arguments === "object" && !Array.isArray(request.arguments)
          ? request.arguments
          : {},
      task_ref: request.task_ref === undefined ? null : request.task_ref,
      timeout_seconds: request.timeout_seconds === undefined ? null : request.timeout_seconds,
    };

    let requestJson;
    try {
      requestJson = _JSON_stringify(payload);
    } catch (err) {
      throw makeHostError(
        "serialization_error",
        "Tool call arguments are not JSON-serializable: " + (err && err.message ? err.message : _String(err))
      );
    }
    if (typeof requestJson !== "string") {
      throw makeHostError("serialization_error", "Tool call request could not be serialized.");
    }

    const rawResponse = await rawInvoke(requestJson);
    const response = _JSON_parse(rawResponse);
    if (!response || response.ok !== true) {
      const errObj = response && typeof response.error === "object" && response.error !== null
        ? response.error
        : {};
      throw makeHostError(
        errObj.code || "tool_call_error",
        errObj.message || "Tool call failed.",
        errObj
      );
    }
    return response.result;
  }

  function extractTaskRef(taskOrRef) {
    if (typeof taskOrRef === "string" && taskOrRef) {
      return taskOrRef;
    }
    if (taskOrRef && typeof taskOrRef === "object" && typeof taskOrRef.task_ref === "string" && taskOrRef.task_ref) {
      return taskOrRef.task_ref;
    }
    return null;
  }

  function makeTaskHandle(startPayload) {
    const taskRef = extractTaskRef(startPayload);
    if (!taskRef) {
      throw makeHostError("invalid_task_ref", "Start operation did not produce a valid task_ref.");
    }
    const base = startPayload && typeof startPayload === "object" && !Array.isArray(startPayload)
      ? { ...startPayload }
      : {};
    base.task_ref = taskRef;
    base.initial = startPayload;
    base.wait = function wait(timeoutSeconds = null) {
      return toolsApi.wait(taskRef, timeoutSeconds);
    };
    base.cancel = function cancel() {
      return toolsApi.cancel(taskRef);
    };
    return _Object_freeze(base);
  }

  const toolsApi = _Object_freeze({
    call(toolName, args = {}, options = null) {
      if (typeof toolName !== "string" || !toolName) {
        return Promise.reject(makeHostError("invalid_tool_name", "tools.call requires a non-empty string tool_name."));
      }
      if (args !== null && args !== undefined && (typeof args !== "object" || Array.isArray(args))) {
        return Promise.reject(makeHostError("invalid_arguments", "tools.call arguments must be a plain object."));
      }
      let timeoutSeconds = null;
      if (options !== null && options !== undefined) {
        if (typeof options !== "object" || Array.isArray(options)) {
          return Promise.reject(makeHostError("invalid_options", "tools.call options must be an object."));
        }
        if (options.timeout_seconds !== undefined && options.timeout_seconds !== null) {
          if (typeof options.timeout_seconds !== "number" || !_Number_isFinite(options.timeout_seconds) || options.timeout_seconds < 0) {
            return Promise.reject(makeHostError("invalid_timeout", "timeout_seconds must be a non-negative finite number."));
          }
          timeoutSeconds = options.timeout_seconds;
        }
      }
      return invokeHost({
        operation: "call",
        tool_name: toolName,
        arguments: args || {},
        task_ref: null,
        timeout_seconds: timeoutSeconds,
      });
    },
    async start(toolName, args = {}, options = null) {
      if (typeof toolName !== "string" || !toolName) {
        throw makeHostError("invalid_tool_name", "tools.start requires a non-empty string tool_name.");
      }
      if (args !== null && args !== undefined && (typeof args !== "object" || Array.isArray(args))) {
        throw makeHostError("invalid_arguments", "tools.start arguments must be a plain object.");
      }
      let timeoutSeconds = null;
      if (options !== null && options !== undefined) {
        if (typeof options !== "object" || Array.isArray(options)) {
          throw makeHostError("invalid_options", "tools.start options must be an object.");
        }
        if (options.timeout_seconds !== undefined && options.timeout_seconds !== null) {
          if (typeof options.timeout_seconds !== "number" || !_Number_isFinite(options.timeout_seconds) || options.timeout_seconds < 0) {
            throw makeHostError("invalid_timeout", "timeout_seconds must be a non-negative finite number.");
          }
          timeoutSeconds = options.timeout_seconds;
        }
      }
      const started = await invokeHost({
        operation: "start",
        tool_name: toolName,
        arguments: args || {},
        task_ref: null,
        timeout_seconds: timeoutSeconds,
      });
      return makeTaskHandle(started);
    },
    wait(taskOrRef, timeoutSeconds = null) {
      const taskRef = extractTaskRef(taskOrRef);
      if (!taskRef) {
        return Promise.reject(makeHostError("invalid_task_ref", "tools.wait requires a task handle or non-empty task_ref string."));
      }
      if (timeoutSeconds !== null && timeoutSeconds !== undefined) {
        if (typeof timeoutSeconds !== "number" || !_Number_isFinite(timeoutSeconds) || timeoutSeconds < 0) {
          return Promise.reject(
            makeHostError("invalid_timeout", "Task wait timeout_seconds must be a non-negative finite number.")
          );
        }
      }
      return invokeHost({
        operation: "wait",
        tool_name: "",
        arguments: {},
        task_ref: taskRef,
        timeout_seconds: timeoutSeconds === undefined ? null : timeoutSeconds,
      });
    },
    cancel(taskOrRef) {
      const taskRef = extractTaskRef(taskOrRef);
      if (!taskRef) {
        return Promise.reject(makeHostError("invalid_task_ref", "tools.cancel requires a task handle or non-empty task_ref string."));
      }
      return invokeHost({
        operation: "cancel",
        tool_name: "",
        arguments: {},
        task_ref: taskRef,
        timeout_seconds: null,
      });
    },
  });

  const workspaceApi = _Object_freeze({
    get(key, defaultValue = null) {
      return invokeHost({
        operation: "call",
        tool_name: "__workspace__.get",
        arguments: {
          key,
          default: defaultValue === undefined ? null : defaultValue,
        },
      });
    },
    set(key, value, options = null) {
      if (value === undefined) {
        return Promise.reject(
          makeHostError(
            "workspace_value_error",
            "Workspace value cannot be undefined; pass null or a JSON-serializable value."
          )
        );
      }
      const args = { key, value };
      if (options !== null && options !== undefined) {
        if (typeof options === "object" && !Array.isArray(options) && options.expected_revision !== undefined) {
          args.expected_revision = options.expected_revision;
        } else {
          return Promise.reject(
            makeHostError("workspace_invalid_options", "workspace.set options must be an object with optional expected_revision.")
          );
        }
      }
      return invokeHost({
        operation: "call",
        tool_name: "__workspace__.set",
        arguments: args,
      });
    },
    list() {
      return invokeHost({
        operation: "call",
        tool_name: "__workspace__.list",
        arguments: {},
      });
    },
    delete(key, options = null) {
      const args = { key };
      if (options !== null && options !== undefined) {
        if (typeof options === "object" && !Array.isArray(options) && options.expected_revision !== undefined) {
          args.expected_revision = options.expected_revision;
        } else {
          return Promise.reject(
            makeHostError("workspace_invalid_options", "workspace.delete options must be an object with optional expected_revision.")
          );
        }
      }
      return invokeHost({
        operation: "call",
        tool_name: "__workspace__.delete",
        arguments: args,
      });
    },
    clear() {
      return invokeHost({
        operation: "call",
        tool_name: "__workspace__.clear",
        arguments: {},
      });
    },
  });

  function freezeGlobal(name, value) {
    _Object_defineProperty(globalThis, name, {
      value,
      writable: false,
      configurable: false,
      enumerable: true,
    });
  }

  freezeGlobal("console", consoleApi);
  freezeGlobal("workspace", workspaceApi);
  freezeGlobal("tools", toolsApi);
  freezeGlobal("__akane_invoke", invokeHost);
  freezeGlobal("__akane_make_task_handle", makeTaskHandle);

  function serializeRejection(err) {
    if (err && typeof err === "object") {
      const name = typeof err.name === "string" ? err.name : "Error";
      const message = typeof err.message === "string" ? err.message : _String(err);
      const stack = typeof err.stack === "string" ? err.stack : null;
      const code = typeof err.code === "string" && err.code ? err.code : "js_promise_rejected";
      const details = {};
      if (err.retryable !== undefined) details.retryable = Boolean(err.retryable);
      if (err.call_id !== undefined) details.call_id = err.call_id;
      if (err.details !== undefined) {
        try {
          details.tool_details = _JSON_parse(_JSON_stringify(err.details));
        } catch (_ignored) {
          details.tool_details = _String(err.details);
        }
      }
      return {
        ok: false,
        error: {
          code,
          message,
          phase: "execute",
          js_name: name,
          js_stack: stack,
          details,
        },
      };
    }
    return {
      ok: false,
      error: {
        code: "js_promise_rejected",
        message: _String(err),
        phase: "execute",
        js_name: typeof err,
        js_stack: null,
        details: {},
      },
    };
  }

  let finished = false;
  function complete(payload) {
    if (finished) return;
    finished = true;
    try {
      rawFinish(_JSON_stringify(payload));
    } catch (serErr) {
      rawFinish(_JSON_stringify({
        ok: false,
        error: {
          code: "serialization_error",
          message: "Failed to serialize execution envelope: " + (serErr && serErr.message ? serErr.message : _String(serErr)),
          phase: "serialize",
          js_name: serErr && serErr.name ? serErr.name : "Error",
          js_stack: serErr && typeof serErr.stack === "string" ? serErr.stack : null,
          details: {},
        },
      }));
    }
  }

  return function runUserFunction(userFn) {
    let promise;
    try {
      promise = _Promise_resolve(userFn());
    } catch (syncErr) {
      complete(serializeRejection(syncErr));
      return;
    }
    promise.then(
        (value) => {
          if (value === undefined) {
            complete({ ok: true, value: null });
            return;
          }
          try {
            const encoded = _JSON_stringify({ ok: true, value });
            if (typeof encoded !== "string") {
              complete({
                ok: false,
                error: {
                  code: "serialization_error",
                  message: "Return value could not be serialized to JSON.",
                  phase: "serialize",
                  js_name: "TypeError",
                  js_stack: null,
                  details: {},
                },
              });
              return;
            }
            if (!finished) {
              finished = true;
              rawFinish(encoded);
            }
          } catch (serErr) {
            complete({
              ok: false,
              error: {
                code: "serialization_error",
                message: "Return value is not JSON-serializable: " + (serErr && serErr.message ? serErr.message : _String(serErr)),
                phase: "serialize",
                js_name: serErr && serErr.name ? serErr.name : "TypeError",
                js_stack: serErr && typeof serErr.stack === "string" ? serErr.stack : null,
                details: {},
              },
            });
          }
        },
        (err) => {
          complete(serializeRejection(err));
        }
      );
  };
})
"""


def _write_message(write_lock: threading.Lock, payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
    with write_lock:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()


def _positive_int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _compile_user_function(mr: MiniRacer, code: str):
    """Compile user code without executing it, supporting expressions/IIFEs and statements."""

    # Try wrapping as a single expression / IIFE / Promise first so both
    # `(async () => 42)()` and `Promise.resolve(42)` return their resolved values.
    # Because the arrow function is NOT invoked during eval, parsing has zero side effects.
    expr_wrapper = '(async () => {"use strict"; return (\n' + code + "\n); })"
    try:
        return mr.eval(expr_wrapper)
    except JSParseException:
        stmt_wrapper = '(async () => {"use strict";\n' + code + "\n})"
        return mr.eval(stmt_wrapper)


async def _run_worker() -> int:
    write_lock = threading.Lock()
    loop = asyncio.get_running_loop()
    first_line_future: asyncio.Future[dict[str, Any] | None] = loop.create_future()
    pending_calls: dict[str, asyncio.Future[dict[str, Any]]] = {}
    pending_call_meta: dict[str, dict[str, Any]] = {}
    cancel_requested = asyncio.Event()

    def stdin_reader() -> None:
        first_dispatched = False
        fd = sys.stdin.fileno()
        buf = bytearray()
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    if not first_dispatched:
                        first_dispatched = True
                        loop.call_soon_threadsafe(
                            lambda: first_line_future.done() or first_line_future.set_result(None)
                        )
                    loop.call_soon_threadsafe(cancel_requested.set)
                    break
                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    raw = bytes(buf[:nl])
                    del buf[: nl + 1]
                    text = raw.decode("utf-8", errors="strict").strip()
                    if not text:
                        continue
                    try:
                        msg = json.loads(text)
                    except Exception:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    msg_type = msg.get("type")
                    if not first_dispatched and msg_type == "run":
                        first_dispatched = True
                        loop.call_soon_threadsafe(
                            lambda m=msg: first_line_future.done() or first_line_future.set_result(m)
                        )
                    elif msg_type == "tool_result":
                        call_id = str(msg.get("call_id") or "")
                        fut = pending_calls.get(call_id)
                        if fut is not None:
                            loop.call_soon_threadsafe(
                                lambda f=fut, m=msg: f.done() or f.set_result(m)
                            )
                    elif msg_type == "cancel":
                        loop.call_soon_threadsafe(cancel_requested.set)
        except Exception:
            if not first_dispatched:
                loop.call_soon_threadsafe(
                    lambda: first_line_future.done() or first_line_future.set_result(None)
                )
            loop.call_soon_threadsafe(cancel_requested.set)

    reader_thread = threading.Thread(target=stdin_reader, name="akane-worker-stdin", daemon=True)
    reader_thread.start()

    init_msg = await first_line_future
    if init_msg is None:
        return 2

    code = init_msg.get("code")
    preamble_js = init_msg.get("preamble_js") or ""
    config = init_msg.get("config") or {}
    if not isinstance(code, str):
        _write_message(
            write_lock,
            {
                "type": "error",
                "ok": False,
                "error": {
                    "code": "invalid_code",
                    "message": "Execution code must be a string.",
                    "phase": "init",
                },
                "diagnostics": {},
            },
        )
        return 0

    max_heap_bytes = _positive_int_or_none(config.get("max_heap_bytes"))
    max_concurrent = _positive_int_or_none(config.get("max_concurrent")) or 32
    max_tool_calls = _positive_int_or_none(config.get("max_tool_calls"))
    max_output_bytes = _positive_int_or_none(config.get("max_output_bytes"))
    max_console_entries = _positive_int_or_none(config.get("max_console_entries"))
    max_console_bytes = _positive_int_or_none(config.get("max_console_bytes"))
    disallow_eval = bool(config.get("disallow_code_generation_from_strings", False))

    flags = list(DEFAULT_V8_FLAGS)
    if disallow_eval and "--disallow-code-generation-from-strings" not in flags:
        flags.append("--disallow-code-generation-from-strings")
    init_mini_racer(flags=tuple(flags), ignore_duplicate_init=True)

    console_entries: list[dict[str, Any]] = []
    console_total_count = 0
    console_dropped_count = 0
    console_total_bytes = 0
    console_overflow = False
    console_overflow_reason: str | None = None

    call_seq = 0
    tool_call_count = 0
    workspace_call_count = 0
    in_flight = 0
    max_concurrent_observed = 0
    semaphore = asyncio.Semaphore(max_concurrent)

    def build_diagnostics() -> dict[str, Any]:
        in_flight_calls = [
            dict(pending_call_meta[cid])
            for cid in list(pending_calls)
            if cid in pending_call_meta
        ]
        return {
            "tool_call_count": tool_call_count,
            "workspace_call_count": workspace_call_count,
            "max_concurrent_observed": max_concurrent_observed,
            "in_flight_call_count": len(in_flight_calls),
            "in_flight_calls": in_flight_calls,
            "console_entries": console_entries,
            "console_total_count": console_total_count,
            "console_dropped_count": console_dropped_count,
            "console_overflow": console_overflow,
            "console_overflow_reason": console_overflow_reason,
        }

    def handle_console(level: str, message: str) -> None:
        nonlocal console_total_count, console_dropped_count, console_total_bytes
        nonlocal console_overflow, console_overflow_reason
        console_total_count += 1
        seq = console_total_count
        msg_str = str(message)
        byte_len = len(msg_str.encode("utf-8"))
        if max_console_entries is not None and len(console_entries) >= max_console_entries:
            console_overflow = True
            console_dropped_count += 1
            if console_overflow_reason is None:
                console_overflow_reason = "max_console_entries"
            return
        if max_console_bytes is not None and console_total_bytes + byte_len > max_console_bytes:
            console_overflow = True
            console_dropped_count += 1
            if console_overflow_reason is None:
                console_overflow_reason = "max_console_bytes"
            return
        console_total_bytes += byte_len
        console_entries.append(
            {
                "seq": seq,
                "level": str(level),
                "message": msg_str,
                "byte_length": byte_len,
            }
        )

    async def handle_invoke(req_json: str) -> str:
        nonlocal call_seq, tool_call_count, workspace_call_count, in_flight, max_concurrent_observed
        try:
            req = json.loads(req_json)
        except Exception as exc:
            return json.dumps(
                {
                    "ok": False,
                    "error": {
                        "code": "serialization_error",
                        "message": f"Invalid tool request JSON: {exc}",
                        "retryable": False,
                    },
                },
                ensure_ascii=False,
            )

        tool_name = str(req.get("tool_name") or "")
        is_workspace = tool_name.startswith("__workspace__.")
        if not is_workspace:
            tool_call_count += 1
            if max_tool_calls is not None and tool_call_count > max_tool_calls:
                return json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "code": "tool_call_limit_exceeded",
                            "message": f"Exceeded max_tool_calls={max_tool_calls}.",
                            "retryable": False,
                        },
                    },
                    ensure_ascii=False,
                )
        else:
            workspace_call_count += 1

        async with semaphore:
            if cancel_requested.is_set():
                return json.dumps(
                    {
                        "ok": False,
                        "error": {
                            "code": "execution_cancelled",
                            "message": "Execution cancelled.",
                            "retryable": False,
                        },
                    },
                    ensure_ascii=False,
                )
            call_seq += 1
            call_id = f"call_{call_seq}"
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            pending_calls[call_id] = fut
            pending_call_meta[call_id] = {
                "call_id": call_id,
                "operation": str(req.get("operation", "call") or "call"),
                "tool_name": tool_name,
                "task_ref": str(req["task_ref"]) if req.get("task_ref") is not None else None,
            }
            in_flight += 1
            if in_flight > max_concurrent_observed:
                max_concurrent_observed = in_flight
            try:
                _write_message(
                    write_lock,
                    {
                        "type": "tool_call",
                        "call_id": call_id,
                        "operation": req.get("operation", "call"),
                        "tool_name": tool_name,
                        "arguments": req.get("arguments") if isinstance(req.get("arguments"), dict) else {},
                        "task_ref": req.get("task_ref"),
                        "timeout_seconds": req.get("timeout_seconds"),
                    },
                )
                resp = await fut
            finally:
                pending_calls.pop(call_id, None)
                pending_call_meta.pop(call_id, None)
                in_flight -= 1

            return json.dumps(
                {
                    "ok": bool(resp.get("ok")),
                    "result": resp.get("result"),
                    "error": resp.get("error"),
                },
                ensure_ascii=False,
            )

    mr = MiniRacer()
    try:
        if max_heap_bytes is not None:
            mr.set_hard_memory_limit(max_heap_bytes)

        done_future: asyncio.Future[str] = loop.create_future()

        def handle_finish(result_json: str) -> None:
            if not done_future.done():
                done_future.set_result(result_json)

        async with (
            mr.wrap_py_function(handle_finish) as finish_js,
            mr.wrap_py_function(handle_invoke) as invoke_js,
            mr.wrap_py_function(handle_console) as console_js,
        ):
            bootstrap_factory = mr.eval(_BOOTSTRAP_JS)
            runner_fn = bootstrap_factory(finish_js, invoke_js, console_js)

            if preamble_js:
                try:
                    mr.eval(str(preamble_js))
                except JSParseException as exc:
                    _write_message(
                        write_lock,
                        {
                            "type": "error",
                            "ok": False,
                            "error": {
                                "code": "preamble_syntax_error",
                                "message": str(exc),
                                "phase": "preamble",
                                "js_name": "SyntaxError",
                            },
                            "diagnostics": build_diagnostics(),
                        },
                    )
                    return 0
                except JSOOMException:
                    _write_message(
                        write_lock,
                        {
                            "type": "error",
                            "ok": False,
                            "error": {
                                "code": "js_memory_limit_exceeded",
                                "message": "JavaScript heap memory limit exceeded during preamble.",
                                "phase": "preamble",
                            },
                            "diagnostics": build_diagnostics(),
                        },
                    )
                    return 0
                except JSEvalException as exc:
                    is_oom = mr.was_hard_memory_limit_reached()
                    _write_message(
                        write_lock,
                        {
                            "type": "error",
                            "ok": False,
                            "error": {
                                "code": "js_memory_limit_exceeded" if is_oom else "preamble_runtime_error",
                                "message": (
                                    "JavaScript heap memory limit exceeded during preamble."
                                    if is_oom
                                    else str(exc)
                                ),
                                "phase": "preamble",
                            },
                            "diagnostics": build_diagnostics(),
                        },
                    )
                    return 0

            try:
                user_fn = _compile_user_function(mr, code)
            except JSParseException as exc:
                _write_message(
                    write_lock,
                    {
                        "type": "error",
                        "ok": False,
                        "error": {
                            "code": "js_syntax_error",
                            "message": str(exc),
                            "phase": "compile",
                            "js_name": "SyntaxError",
                        },
                        "diagnostics": build_diagnostics(),
                    },
                )
                return 0
            except JSOOMException:
                _write_message(
                    write_lock,
                    {
                        "type": "error",
                        "ok": False,
                        "error": {
                            "code": "js_memory_limit_exceeded",
                            "message": "JavaScript heap memory limit exceeded while compiling script.",
                            "phase": "compile",
                        },
                        "diagnostics": build_diagnostics(),
                    },
                )
                return 0

            try:
                runner_fn(user_fn)
            except JSOOMException:
                _write_message(
                    write_lock,
                    {
                        "type": "error",
                        "ok": False,
                        "error": {
                            "code": "js_memory_limit_exceeded",
                            "message": "JavaScript heap memory limit exceeded.",
                            "phase": "execute",
                        },
                        "diagnostics": build_diagnostics(),
                    },
                )
                return 0
            except (JSEvalException, JSPromiseError, JSTimeoutException) as exc:
                is_oom = mr.was_hard_memory_limit_reached()
                _write_message(
                    write_lock,
                    {
                        "type": "error",
                        "ok": False,
                        "error": {
                            "code": "js_memory_limit_exceeded" if is_oom else "js_runtime_error",
                            "message": (
                                "JavaScript heap memory limit exceeded."
                                if is_oom
                                else str(exc)
                            ),
                            "phase": "execute",
                        },
                        "diagnostics": build_diagnostics(),
                    },
                )
                return 0

            cancel_task = asyncio.create_task(cancel_requested.wait())
            try:
                while not done_future.done():
                    if mr.was_hard_memory_limit_reached():
                        _write_message(
                            write_lock,
                            {
                                "type": "error",
                                "ok": False,
                                "error": {
                                    "code": "js_memory_limit_exceeded",
                                    "message": "JavaScript heap memory limit exceeded.",
                                    "phase": "execute",
                                },
                                "diagnostics": build_diagnostics(),
                            },
                        )
                        return 0
                    done, _ = await asyncio.wait(
                        {done_future, cancel_task},
                        timeout=0.05,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if cancel_task in done and not done_future.done():
                        _write_message(
                            write_lock,
                            {
                                "type": "error",
                                "ok": False,
                                "error": {
                                    "code": "execution_cancelled",
                                    "message": "Worker received cancellation signal.",
                                    "phase": "execute",
                                },
                                "diagnostics": build_diagnostics(),
                            },
                        )
                        return 0
            finally:
                if not cancel_task.done():
                    cancel_task.cancel()

            # Allow any already-scheduled fire-and-forget invoke tasks to flush
            # their tool_call RPC and enter pending_calls before diagnostics snapshot.
            await asyncio.sleep(0)

            raw_result_json = await done_future
            try:
                envelope = json.loads(raw_result_json)
            except Exception as exc:
                _write_message(
                    write_lock,
                    {
                        "type": "error",
                        "ok": False,
                        "error": {
                            "code": "serialization_error",
                            "message": f"Invalid JSON envelope from JS runtime: {exc}",
                            "phase": "serialize",
                        },
                        "diagnostics": build_diagnostics(),
                    },
                )
                return 0

            if not envelope.get("ok"):
                err = envelope.get("error") or {}
                if mr.was_hard_memory_limit_reached():
                    err = {
                        "code": "js_memory_limit_exceeded",
                        "message": "JavaScript heap memory limit exceeded.",
                        "phase": "execute",
                    }
                _write_message(
                    write_lock,
                    {
                        "type": "error",
                        "ok": False,
                        "error": err,
                        "diagnostics": build_diagnostics(),
                    },
                )
                return 0

            value = envelope.get("value")
            if max_output_bytes is not None:
                encoded_value = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if len(encoded_value) > max_output_bytes:
                    _write_message(
                        write_lock,
                        {
                            "type": "error",
                            "ok": False,
                            "error": {
                                "code": "output_limit_exceeded",
                                "message": (
                                    f"Execution return value ({len(encoded_value)} bytes) exceeds "
                                    f"max_output_bytes ({max_output_bytes} bytes). Filter results or "
                                    "store large intermediate payloads in workspace."
                                ),
                                "phase": "output",
                                "details": {
                                    "actual_bytes": len(encoded_value),
                                    "max_output_bytes": max_output_bytes,
                                },
                            },
                            "diagnostics": build_diagnostics(),
                        },
                    )
                    return 0

            _write_message(
                write_lock,
                {
                    "type": "result",
                    "ok": True,
                    "value": value,
                    "diagnostics": build_diagnostics(),
                },
            )
            return 0
    except JSOOMException:
        _write_message(
            write_lock,
            {
                "type": "error",
                "ok": False,
                "error": {
                    "code": "js_memory_limit_exceeded",
                    "message": "JavaScript heap memory limit exceeded.",
                    "phase": "execute",
                },
                "diagnostics": build_diagnostics(),
            },
        )
        return 0
    except Exception as exc:
        # Never leak Python tracebacks or host file paths across the boundary.
        _write_message(
            write_lock,
            {
                "type": "error",
                "ok": False,
                "error": {
                    "code": "worker_internal_error",
                    "message": f"{type(exc).__name__}: {exc}",
                    "phase": "worker",
                },
                "diagnostics": build_diagnostics(),
            },
        )
        return 1
    finally:
        for fut in list(pending_calls.values()):
            if not fut.done():
                fut.set_result({"ok": False, "error": {"code": "worker_shutdown", "message": "Worker shutting down."}})
        try:
            mr.close()
        except Exception:
            pass


def main() -> int:
    try:
        return asyncio.run(_run_worker())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
