"""Schemas and capability specs for programmatic JavaScript tool orchestration."""

from __future__ import annotations

from capcore import CapabilityToolSpec

from ..orchestration.runtime import DEFAULT_TIMEOUT_SECONDS


CAPABILITY_EXEC_DEFAULT_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS
CAPABILITY_EXEC_MAX_CODE_CHARS = 131072


CAPABILITY_EXEC_TOOL_SPEC = CapabilityToolSpec(
    capability_id="capability_exec",
    display_name="Execute capability script",
    description=(
        "Execute a bounded JavaScript orchestration script in an isolated worker. "
        "Prefer this when tool calls benefit from in-script chaining, conditional execution, or "
        "filtering and aggregation of intermediate results, especially to reduce model round-trips "
        "and avoid exposing large intermediate outputs to model context. Use direct calls, including "
        "parallel calls, for straightforward or independent steps that need no script-side processing. "
        "Available APIs: "
        "`tools.call(tool_name, args?, options?)` (options: `{timeout_seconds?}`), "
        "`tools.start(tool_name, args?, options?)`, "
        "`tools.wait(taskOrRef, timeoutSeconds?)`, "
        "`tools.cancel(taskOrRef)`, "
        "`workspace.{get,set,list,delete,clear}`, and `console.log(...)`. "
        "tools.call returns a result envelope (`kind`: \"ok\"|\"error\", `status`, `artifacts`, "
        "`data` on ok, `error` on failure, and optional `task_ref`/`complete`/`continuation`): "
        "check `result.kind` and `result.status`, and inspect `result.error` when present before "
        "consuming `result.data`. Each tool's TypeScript Return contract types `result.data` "
        "(only text-only tools use `result.data.text`; tools with no declared output schema keep "
        "`unknown` fields). Registered file handles are in `result.artifacts[].handle` "
        "(registration is not delivery). Direct native calls keep their tool-specific presentation, "
        "not this envelope. tools.start returns a task handle, and tools.wait returns task status "
        "(with the final call envelope in `.result` when terminal). "
        "workspace methods are async and retain JSON data across scripts and context compaction, "
        "not backend restarts. Load needed tool interfaces before scripting. "
        "Return concise structured JSON output via `return ...` (supports top-level `await`)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "minLength": 1,
                "maxLength": CAPABILITY_EXEC_MAX_CODE_CHARS,
                "description": (
                    "JavaScript program body (supports top-level `await` and `return`). "
                    "Do not invoke `capability_exec` or capability discovery/loading tools inside the script."
                ),
            },
            "timeout_seconds": {
                "type": "number",
                "exclusiveMinimum": 0,
                "description": (
                    f"Optional execution timeout in seconds (> 0; defaults to "
                    f"{int(CAPABILITY_EXEC_DEFAULT_TIMEOUT_SECONDS)}s and obeys configured runtime bounds)."
                ),
            },
        },
        "required": ["code"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "execution_id": {"type": "string"},
            "status": {"type": "string"},
            "value": {},
            "error": {"type": "object", "additionalProperties": True},
            "workspace": {"type": "object", "additionalProperties": True},
            "console": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "subcalls": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "reloadable_tasks": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "diagnostics": {"type": "object", "additionalProperties": True},
        },
        "required": ["ok", "execution_id", "status"],
        "additionalProperties": True,
    },
    risk="medium",
    confirm="never",
    effects=("orchestrate_capabilities",),
    visible_in=("desktop", "qq", "web"),
    execution_class="long_task",
    idempotency="effectful",
)


__all__ = [
    "CAPABILITY_EXEC_DEFAULT_TIMEOUT_SECONDS",
    "CAPABILITY_EXEC_MAX_CODE_CHARS",
    "CAPABILITY_EXEC_TOOL_SPEC",
]
