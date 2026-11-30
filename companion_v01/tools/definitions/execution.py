"""Canonical command tool schemas over shared execution status and wait contracts."""
from __future__ import annotations
from capcore import CapabilityToolSpec
from companion_v01.execution.runs.views import OUTPUT_VIEWS
from companion_v01.execution.contracts import (
    ARTIFACT_STATUS_NOT_REGISTERED,
    ARTIFACT_STATUS_NOT_REQUESTED,
    ARTIFACT_STATUS_REGISTERED,
    ARTIFACT_STATUS_REGISTRATION_FAILED,
    EXEC_CANCEL_RESULT_MAX_BYTES,
    EXEC_CANCEL_TOOL_NAME,
    EXEC_CURSOR_MAX_CHARS,
    EXEC_CWD_MAX_CHARS,
    EXEC_MAX_INITIAL_WAIT_SECONDS,
    EXEC_MAX_STATUS_WAIT_SECONDS,
    EXEC_MIN_INITIAL_WAIT_SECONDS,
    EXEC_MIN_STATUS_WAIT_SECONDS,
    EXEC_RUN_ID_MAX_CHARS,
    EXEC_RUN_RESULT_MAX_BYTES,
    EXEC_RUN_TOOL_NAME,
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_EXECUTION_UNKNOWN,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_RESULT_MAX_BYTES,
    EXEC_STATUS_RUNNING,
    EXEC_STATUS_TIMED_OUT,
    EXEC_STATUS_TOOL_NAME,
    EXEC_STATUS_UNAVAILABLE,
    EXEC_STATUS_UNKNOWN,
)

_EXEC_RUN_STATUS_ENUM: list[str] = [
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_TIMED_OUT,
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_RUNNING,
    EXEC_STATUS_UNAVAILABLE,
    EXEC_STATUS_UNKNOWN,
    EXEC_STATUS_EXECUTION_UNKNOWN,
    "rejected",
    "blocked",
    "approval_required",
    "accepted",
]
# Explicit, deterministic order (never derived from a set) so the projected
# schema and the real request-body tools prefix stay byte-identical across turns.
_EXEC_QUERY_STATUS_ENUM: list[str] = [
    EXEC_STATUS_RUNNING,
    "queued",
    "paused",
    "succeeded",
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_TIMED_OUT,
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_UNAVAILABLE,
    EXEC_STATUS_UNKNOWN,
    EXEC_STATUS_EXECUTION_UNKNOWN,
    "rejected",
    "blocked",
    "approval_required",
]
_EXEC_CANCEL_STATUS_ENUM: list[str] = [
    EXEC_STATUS_CANCELLED,
    "cancelling",
    "already_ended",
    "succeeded",
    "failed",
    EXEC_STATUS_UNKNOWN,
    "cancel_failed",
    "rejected",
    EXEC_STATUS_UNAVAILABLE,
    "blocked",
    "approval_required",
]


def _null_or_string() -> list[str]:
    return ["string", "null"]


def _null_or_integer() -> list[str]:
    return ["integer", "null"]


def _null_or_number() -> list[str]:
    return ["number", "null"]


_EXEC_PROGRESS_SCHEMA = {
    "type": "object",
    "properties": {
        "elapsed_seconds": {"type": "number"},
        "output_bytes": {"type": "integer"},
        "output_idle_seconds": {"type": "number"},
    },
    "additionalProperties": False,
    "description": "Observed elapsed_seconds, output_bytes and output_idle_seconds when available; captured stdout/stderr only, not process health.",
}

_EXEC_PARTIAL_LINE_SCHEMA = {
    "type": "object",
    "properties": {
        "line": {"type": "integer"},
        "partial_line": {"type": "boolean"},
        "start_column": {"type": _null_or_integer()},
        "end_column": {"type": _null_or_integer()},
    },
    "additionalProperties": False,
}

_EXEC_OUTPUT_VIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "output_view": {"type": "string", "enum": list(OUTPUT_VIEWS)},
        "shown_log_lines": {
            "type": "array",
            "items": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
        },
        "total_log_lines": {"type": _null_or_integer()},
        "partial_lines": {"type": "array", "items": _EXEC_PARTIAL_LINE_SCHEMA},
        "has_omitted_output": {"type": "boolean"},
        "scan_complete": {"type": "boolean"},
        "matched_log_lines": {"type": "array", "items": {"type": "integer"}},
        "display_complete": {"type": "boolean"},
        "task_status": {"type": "string"},
        "exit_code": {"type": _null_or_integer()},
        "reason": {"type": "string"},
        "progress": _EXEC_PROGRESS_SCHEMA,
        "snapshot_bytes": {"type": "integer"},
        "scanned_bytes": {"type": "integer"},
        "next_cursor": {"type": _null_or_string(), "maxLength": EXEC_CURSOR_MAX_CHARS},
        "output_source": {"type": "string"},
    },
    "additionalProperties": False,
    "description": "实际显示范围、部分行、扫描完整性及源日志范围。",
}

_EXEC_GENERATED_RESOURCES_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "handle": {"type": "string"},
            "name": {"type": "string"},
            "media_type": {"type": "string"},
            "size_bytes": {"type": "integer"},
            "sha256": {"type": "string"},
        },
        "required": ["handle"],
        "additionalProperties": False,
    },
}

_EXEC_NEXT_ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "tool": {"type": "string"},
        "targets": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["tool", "targets"],
    "additionalProperties": False,
}

_EXEC_ARTIFACT_STATUS_SCHEMA = {
    "type": "string",
    "enum": [
        ARTIFACT_STATUS_REGISTERED,
        ARTIFACT_STATUS_REGISTRATION_FAILED,
        ARTIFACT_STATUS_NOT_REGISTERED,
        ARTIFACT_STATUS_NOT_REQUESTED,
    ],
}


_OUTPUT_VIEW_PARAMETERS = {
    "output_view": {"type": "string", "enum": list(OUTPUT_VIEWS),
        "description": "输出视图：head/tail/head_tail/range/search/since。新命令及无 cursor 的命令查询默认 head_tail；普通工具结果默认 since 顺读原页。带 cursor 的查询用 since 读取增量。"},
    "line_count": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "head/tail/head_tail/range 视图最多返回的日志行数（search 为最多匹配行数），默认 80；since 使用原增量页预算，不按此项裁剪。"},
    "start_line": {"type": "integer", "minimum": 1, "description": "range/search 的起始日志行，默认 1。"},
    "query": {"type": "string", "maxLength": 4096, "description": "search 视图的必填字面关键词。"},
    "context_lines": {"type": "integer", "minimum": 0, "maximum": 20, "description": "search 匹配前后的上下文行数，默认 2。"},
}

EXEC_RUN_TOOL_SPEC = CapabilityToolSpec(
    capability_id=EXEC_RUN_TOOL_NAME,
    display_name="Run a command in the trusted execution workspace",
    description=(
        "使用宿主用户权限运行命令。按执行环境声明的 shell 编写；Windows 为 PowerShell，调用 cmd 时显式使用 cmd.exe /c。路径以实际观察为准，cwd 与资源规则见参数。 "
        "等待到期返回 running/task_ref，命令继续执行；进度与续读用 read_task_output，停止用 cancel_task。默认返回首尾输出。 "
        "下载前确定目录，只按实际日志/字节报告进度；完成后核验文件或程序。安装前核对实际解释器、环境和版本约束，优先复用兼容环境。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "要执行的命令或脚本。参数字段名必须是 command（不是 cmd）。"
                    "命令直接交给执行环境声明的 shell，不经过另一层隐式 Shell。"
                    "长源码或常规代码修改优先用 edit/write_file/apply_patch，但执行器不按命令字符数拒绝有效命令。"
                ),
            },
            **{
                **_OUTPUT_VIEW_PARAMETERS,
                "output_view": {
                    **_OUTPUT_VIEW_PARAMETERS["output_view"],
                    "description": "初始输出视图（head/tail/head_tail/range/search/since）；默认 head_tail。",
                },
            },
            "cwd": {
                "type": "string",
                "maxLength": EXEC_CWD_MAX_CHARS,
                "description": (
                    "启动目录（可选）：工作区相对路径、挂载别名或真实宿主绝对目录；已注册项目可使用 alias:project。"
                    "使用 input_resources 时必须省略 cwd；output_globs 可与 alias:project 同用。"
                    "output_globs 支持执行根或已登记项目内的绝对 cwd；已有文件用 manage_generated_file(action=register) 登记。"
                    "既无资源参数又省略时使用当前项目，没有当前项目时使用执行根；"
                    "省略但仅声明 output_globs 时，当前项目存在则在其中执行并登记，否则使用本次临时目录。"
                ),
            },
            "timeout_seconds": {
                "type": "integer",
                "minimum": 0,
                "description": "可选的命令运行期限：省略或 0 表示不限时，正数表示到时终止进程；与前台等待窗口无关。",
            },
            "initial_wait_seconds": {
                "type": "integer",
                "minimum": EXEC_MIN_INITIAL_WAIT_SECONDS,
                "maximum": EXEC_MAX_INITIAL_WAIT_SECONDS,
                "description": "单命令初始页等待上限，受整批共享窗口限制；未结束返回 running 和 task_ref。",
            },
            "background": {"type": "boolean", "description": "设 true 受理后立即返回 task_ref，跳过前台等待；默认 false。"},
            "interactive": {"type": "boolean", "description": "Keep stdin open for write_command_input UTF-8 writes (default false). This is a pipe, not a TTY; read output with read_task_output, stop with cancel_task."},
            "input_resources": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "handle": {
                            "type": "string",
                            "maxLength": 120,
                            "description": (
                                "当前会话材料索引实际显示的精确资源句柄，"
                                "如 file_001 / img_001 / audio_001 / gen_001（按索引原样抄写）；不接受 latest 等别名。"
                            ),
                        },
                        "as": {
                            "type": "string",
                            "maxLength": 512,
                            "description": "命令工作区内的安全相对路径，如 inputs/source.wav；拒绝绝对路径、.. 与盘符。",
                        },
                    },
                    "required": ["handle", "as"],
                    "additionalProperties": False,
                },
                "maxItems": 8,
                "description": "可选：要暂存进执行工作区的现有资源。输入会复制到本次运行的独立工作区，模型只使用 as 相对路径。",
            },
            "output_globs": {
                "type": "array",
                "items": {"type": "string", "maxLength": 1024},
                "maxItems": 32,
                "description": (
                    "可选：命令完成后要登记为 gen_* 的输出路径 glob。路径相对本次受管当前目录；"
                    "可在执行根或已登记项目内使用，包括其真实绝对 cwd，只登记本次新建或变更的匹配文件。"
                    "没有当前项目且省略 cwd，或使用 input_resources 时，在本次独立临时目录登记。"
                    "产物须写入本次目录内；全部展开并去重，只登记明确声明的输出。"
                ),
            },
        },
        "required": ["command"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": _EXEC_RUN_STATUS_ENUM},
            "task_ref": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "run_id": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "exit_code": {"type": _null_or_integer()},
            "stdout": {"type": "string"},
            "stderr": {"type": "string"},
            "output": {"type": "string", "description": "所选视图的实际输出；带日志行号。"},
            "output_view": _EXEC_OUTPUT_VIEW_SCHEMA,
            "progress": _EXEC_PROGRESS_SCHEMA,
            "next_cursor": {"type": _null_or_string(), "maxLength": EXEC_CURSOR_MAX_CHARS},
            "output_ref": {
                "type": _null_or_string(),
                "maxLength": EXEC_RUN_ID_MAX_CHARS + 16,
                "description": "完整输出已真实保存时返回的不透明引用；绝不包含宿主绝对路径。",
            },
            "reason": {"type": "string"},
            "effective_cwd": {
                "type": "string",
                "description": "该命令实际使用的工作目录；资源模式下为本次独立临时目录。",
            },
            "workspace_id": {
                "type": "string",
                "description": "命令继承或显式使用当前项目时返回；否则为空。",
            },
            "max_chars": {"type": _null_or_integer()},
            "actual_chars": {"type": _null_or_integer()},
            "recommended_action": {"type": _null_or_string()},
            "started_at": {"type": _null_or_number(), "description": "命令启动 epoch 秒。"},
            "finished_at": {"type": _null_or_number(), "description": "命令进入终态的 epoch 秒。"},
            "observed_at": {"type": _null_or_number(), "description": "本次工具观察 epoch 秒。"},
            "generated_resources": {
                **_EXEC_GENERATED_RESOURCES_SCHEMA,
                "description": "命令完成后按 output_globs 登记的 gen_* 资源，不含绝对路径。",
            },
            "artifact_status": _EXEC_ARTIFACT_STATUS_SCHEMA,
            "artifact_reason": {
                "type": "string",
                "description": "输出未完整登记时的结构化原因；为空表示没有额外登记错误。",
            },
            "next_action": _EXEC_NEXT_ACTION_SCHEMA,
            "feedback_notes": {"type": "array", "items": {"type": "string"}},
            "executed": {"type": "boolean"},
            "job_id": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "job_status": {"type": "string"},
            "control_state": {"type": "string"},
            "duplicate": {"type": "boolean"},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
    risk="high",
    confirm="always",
    effects=("command_exec",),
    visible_in=("desktop", "qq"),
    spec_version="1.4.0",
    schema_version=4,
    execution_class="long_task",
    idempotency="effectful",
    max_result_bytes=EXEC_RUN_RESULT_MAX_BYTES,
)


EXEC_STATUS_TOOL_SPEC = CapabilityToolSpec(
    capability_id=EXEC_STATUS_TOOL_NAME,
    display_name="Query a task and read its output",
    description=(
        "用返回的 task_ref（如 cmd1、task1）查询任务状态。传上次 next_cursor 可续读输出；全部读完后 next_cursor 为 null。"
        "命令无 cursor 查询默认首尾视图；普通工具结果默认顺读原页，需要首尾、范围或搜索时显式指定 output_view。"
        "wait_seconds 只限制本次查询等待，任务终止会提前返回，否则窗口结束时给出期间增量输出；"
        "进度行不结束等待，也不终止任务。终态仍可续读剩余输出；结果过期后返回 unknown。"
    ),
    input_schema={
        "type": "object",
        "properties": {
            "task_ref": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS, "description": "工具返回的任务引用；也接受原任务 ID。"},
            **_OUTPUT_VIEW_PARAMETERS,
            "cursor": {
                "type": _null_or_string(),
                "maxLength": EXEC_CURSOR_MAX_CHARS,
                "description": "上一次返回的 next_cursor；仅用于 since 视图，传 head/tail/head_tail/range/search 时须省略。",
            },
            "wait_seconds": {
                "type": "integer",
                "minimum": EXEC_MIN_STATUS_WAIT_SECONDS,
                "maximum": EXEC_MAX_STATUS_WAIT_SECONDS,
                "description": "运行中最多等待进入终态或窗口结束的秒数；默认 0。",
            },
        },
        "required": ["task_ref"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": _EXEC_QUERY_STATUS_ENUM},
            "task_ref": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "run_id": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "control_state": {"type": "string"},
            "exit_code": {"type": _null_or_integer()},
            "output": {"type": "string", "description": "所选视图的实际输出；带日志行号。"},
            "tail": {"type": "string"},
            "progress": _EXEC_PROGRESS_SCHEMA,
            "output_view": _EXEC_OUTPUT_VIEW_SCHEMA,
            "next_cursor": {"type": _null_or_string(), "maxLength": EXEC_CURSOR_MAX_CHARS},
            "output_ref": {
                "type": _null_or_string(),
                "maxLength": EXEC_RUN_ID_MAX_CHARS + 16,
                "description": "完整输出已真实保存时返回的不透明引用。",
            },
            "reason": {"type": "string"},
            "effective_cwd": {"type": "string"},
            "workspace_id": {"type": "string"},
            "max_chars": {"type": _null_or_integer()},
            "actual_chars": {"type": _null_or_integer()},
            "started_at": {"type": _null_or_number(), "description": "命令启动 epoch 秒。"},
            "finished_at": {"type": _null_or_number(), "description": "命令进入终态的 epoch 秒。"},
            "observed_at": {"type": _null_or_number(), "description": "本次状态查询 epoch 秒。"},
            "generated_resources": {
                **_EXEC_GENERATED_RESOURCES_SCHEMA,
                "description": "该 run 按 output_globs 登记且幂等返回的 gen_* 资源，不含绝对路径。",
            },
            "artifact_status": _EXEC_ARTIFACT_STATUS_SCHEMA,
            "artifact_reason": {
                "type": "string",
                "description": "输出未完整登记时的结构化原因；为空表示没有额外登记错误。",
            },
            "next_action": _EXEC_NEXT_ACTION_SCHEMA,
            "feedback_notes": {"type": "array", "items": {"type": "string"}},
            "executed": {"type": "boolean"},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
    risk="low",
    confirm="never",
    effects=("read_execution_status",),
    visible_in=("desktop", "qq"),
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=EXEC_STATUS_RESULT_MAX_BYTES,
)


EXEC_CANCEL_TOOL_SPEC = CapabilityToolSpec(
    capability_id=EXEC_CANCEL_TOOL_NAME,
    display_name="Request cancellation of a task",
    description=("用工具返回的 task_ref 请求停止任务；只有执行器确认停止才是 cancelled，cancelling 只是已请求。"),
    input_schema={
        "type": "object",
        "properties": {
            "task_ref": {
                "type": "string",
                "maxLength": EXEC_RUN_ID_MAX_CHARS,
                "description": "工具返回的任务引用（如 cmd1、task1）；也接受原任务 ID。",
            },
        },
        "required": ["task_ref"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "status": {"type": "string", "enum": _EXEC_CANCEL_STATUS_ENUM},
            "task_ref": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "run_id": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "reason": {"type": "string"},
            "executed": {"type": "boolean"},
            "generated_resources": _EXEC_GENERATED_RESOURCES_SCHEMA,
            "artifact_status": _EXEC_ARTIFACT_STATUS_SCHEMA,
            "artifact_reason": {"type": "string"},
            "next_action": _EXEC_NEXT_ACTION_SCHEMA,
            "feedback_notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
    risk="medium",
    confirm="never",
    effects=("cancel_execution",),
    visible_in=("desktop", "qq"),
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=EXEC_CANCEL_RESULT_MAX_BYTES,
)


EXEC_INPUT_TOOL_SPEC = CapabilityToolSpec(
    capability_id="write_command_input", display_name="Write to a running command",
    description="对 interactive=true 启动的命令写入 UTF-8 输入或关闭 stdin。action=status 查询上次写入；write 的 sequence 从 1 递增，重试同一序号不会重复输入。pending 时先查询；written 只表示写入管道，程序结果用 read_task_output 核验。不是 PTY，停止进程用 cancel_task。",
    input_schema={"type": "object", "properties": {
        "task_ref": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS, "description": "run_command 返回的命令引用，如 cmd1。"},
        "action": {"type": "string", "enum": ["write", "status"]},
        "sequence": {"type": "integer", "minimum": 1},
        "text": {"type": "string", "maxLength": 16384},
        "close": {"type": "boolean", "description": "Close stdin after this write to deliver EOF."},
    }, "required": ["task_ref", "action"], "additionalProperties": False},
    output_schema={
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": [
                    "idle",
                    "pending",
                    "written",
                    "input_unknown",
                    "rejected",
                    "unavailable",
                    "blocked",
                    "approval_required",
                    "unknown",
                ],
            },
            "reason": {"type": "string"},
            "task_ref": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "run_id": {"type": "string", "maxLength": EXEC_RUN_ID_MAX_CHARS},
            "sequence": {"type": _null_or_integer()},
            "next_sequence": {"type": "integer", "minimum": 1},
            "written_bytes": {"type": "integer", "minimum": 0},
            "stdin_closed": {"type": "boolean"},
            "executed": {"type": "boolean"},
        },
        "required": ["status"],
        "additionalProperties": False,
    },
    risk="high", confirm="always", effects=("command_exec",), visible_in=("desktop", "qq"),
    execution_class="sync", idempotency="effectful", max_result_bytes=4096,
)

EXEC_TOOL_SPECS: tuple[CapabilityToolSpec, ...] = (
    EXEC_RUN_TOOL_SPEC,
    EXEC_STATUS_TOOL_SPEC,
    EXEC_CANCEL_TOOL_SPEC,
    EXEC_INPUT_TOOL_SPEC,
)
EXEC_TOOL_SPEC_BY_ID: dict[str, CapabilityToolSpec] = {
    spec.capability_id: spec for spec in EXEC_TOOL_SPECS
}


def exec_tool_spec(tool_id: str) -> CapabilityToolSpec | None:
    return EXEC_TOOL_SPEC_BY_ID.get(str(tool_id or "").strip())
