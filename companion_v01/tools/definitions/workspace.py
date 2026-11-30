"""Workspace registration and generated-file lifecycle tool contracts."""
from __future__ import annotations

from capcore import CapabilityToolSpec


# Live listing pages return only workspace:/ relative URIs.  A successful page
# always carries ok/status/results/complete/next_cursor/continuation, but the
# failure evidence (cursor_invalid, stale_cursor, ...) reuses this schema, so
# ``required`` stays at the keys every branch really has.
LIST_MATERIAL_DIRECTORY_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "这一页目录是否真的列出来了。"},
        "status": {"type": "string", "description": "服务返回的真实状态，例如 ok、partial；失败时为 cursor_invalid 等。"},
        "results": {
            "type": "array",
            "description": "每个目标目录的条目或该目标自己的失败状态。",
            "items": {
                "type": "object",
                "properties": {
                    "requested": {"type": "string", "description": "请求的 workspace:/ 路径；被拒绝时为占位文本。"},
                    "status": {"type": "string", "description": "目标状态：ok、missing、denied 等。"},
                    "reason": {"type": "string", "description": "该目标未列出的原因。"},
                    "entries": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "uri": {"type": "string", "description": "workspace:/ 相对路径。"},
                                "name": {"type": "string"},
                                "kind": {"type": "string", "description": "file、directory、symlink 或 other。"},
                                "workspace_status": {"type": "string", "description": "present、focused 或 hidden。"},
                                "size": {"type": "integer", "minimum": 0},
                                "modified_at": {"type": "integer"},
                                "file_ext": {"type": "string"},
                                "mime_type": {"type": "string"},
                                "readable": {"type": "boolean"},
                            },
                            "required": ["uri", "kind"],
                        },
                    },
                },
                "required": ["status", "entries"],
            },
        },
        "complete": {"type": "boolean", "description": "是否已经列出全部扫描到的条目。"},
        "next_cursor": {"type": "string", "description": "下一页游标；为空表示没有更多页。"},
        "continuation": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "下一页的完整调用参数；没有下一页时为 null。",
        },
        "shown_entries": {"type": "integer", "minimum": 0},
        "page_entries": {"type": "integer", "minimum": 0},
        "total_entries": {"type": "integer", "minimum": 0},
        "truncated": {"type": "boolean", "description": "目录扫描是否达到本次技术上限。"},
        "reason": {"type": "string", "description": "失败原因 token；成功时不出现。"},
        "detail": {"type": "string", "description": "失败诊断原文；成功时不出现。"},
        "requested": {"type": "string", "description": "失败时涉及的目标 URI。"},
    },
    "required": ["ok", "status"],
}

LIST_WORKSPACE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="list_material_directory",
    display_name="List material directories",
    description="List directories in Akane's material storage, addressed as workspace:/ paths. Use it to discover files available for reading, registration or delivery. Source projects are inspected with project_inspect.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "paths": {"type": "array", "items": {"type": "string"}, "maxItems": 50, "description": "workspace:/ relative directories. Omit to list the workspace root."},
            "depth": {"type": "integer", "minimum": 0, "maximum": 8, "description": "1 lists direct children; larger expands subdirectories. Default 1."},
            "max_entries": {"type": "integer", "minimum": 1, "maximum": 50000, "description": "Maximum entries to return. Default 10000."},
            "cursor": {"type": "string", "description": "Opaque continuation cursor from a previous list_material_directory page. Pass only the cursor to list the next page of complete entries; do not combine it with paths/depth/max_entries."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop",),
    output_schema=LIST_MATERIAL_DIRECTORY_OUTPUT_SCHEMA,
    spec_version="1.2.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=65536,
)

# Read pages keep complete text pages, per-file status and the continuation
# cursor in the business value instead of only inside follow-up prose.
READ_MATERIAL_FILES_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "这一页读取是否真的执行了。"},
        "status": {"type": "string", "description": "服务返回的真实状态，例如 ok；失败时为 cursor_invalid、source_missing 等。"},
        "items": {
            "type": "array",
            "description": "本页展示的文件块，顺序与请求的 targets 一致。",
            "items": {
                "type": "object",
                "properties": {
                    "uri": {"type": "string", "description": "workspace:/ 相对路径。"},
                    "status": {"type": "string", "description": "ok 或该文件的失败状态（source_missing、too_large 等）。"},
                    "content": {"type": "string", "description": "本页文本；仅 status=ok 时出现。"},
                    "reason": {"type": "string", "description": "该文件未读出的原因。"},
                    "source_kind": {"type": "string", "description": "文本提取来源，例如 text、docx、pdf。"},
                    "page_start": {"type": "integer", "minimum": 0},
                    "page_end": {"type": "integer", "minimum": 0},
                    "shown_chars": {"type": "integer", "minimum": 0},
                    "total_chars": {"type": "integer", "minimum": 0},
                    "file_complete": {"type": "boolean", "description": "这个文件是否已经整份读完。"},
                },
                "required": ["uri", "status"],
            },
        },
        "complete": {"type": "boolean", "description": "本次读取窗口是否已经结束。"},
        "next_cursor": {"type": "string", "description": "续读游标；为空表示没有更多页。"},
        "continuation": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "下一页的完整调用参数；没有下一页时为 null。",
        },
        "extraction_capped": {
            "type": "boolean",
            "description": "Word/Excel/PDF/ZIP 的渲染文本是否触及单次提取窗口上限。",
        },
        "shown_chars": {"type": "integer", "minimum": 0},
        "file_count": {"type": "integer", "minimum": 0, "description": "本次解析到的文件数量。"},
        "reason": {"type": "string", "description": "失败原因 token；成功时不出现。"},
        "detail": {"type": "string", "description": "失败诊断原文；成功时不出现。"},
        "requested": {"type": "string", "description": "失败时涉及的目标 URI。"},
    },
    "required": ["ok", "status"],
}

READ_WORKSPACE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="read_material_files",
    display_name="Read material files",
    description="Read material-storage files by workspace:/ paths from list_material_directory. Supports text/Word/Excel/PDF and ZIP listings. Long files return complete line pages and a continuation cursor.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 200, "description": "workspace:/ relative file paths from list_material_directory."},
            "cursor": {"type": "string", "description": "Opaque continuation cursor from a previous read_material_files page. Pass only the cursor to read the next page of the same files; do not combine it with targets."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop",),
    output_schema=READ_MATERIAL_FILES_OUTPUT_SCHEMA,
    spec_version="1.3.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=65536,
)

# Registration receipts pair each workspace URI with its real attachment
# handle.  The per-call status is derived from those receipts, never from prose.
REGISTER_MATERIAL_FILES_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "本页是否至少登记出一个真实 handle。"},
        "status": {
            "type": "string",
            "description": "registered（全部带 handle）、partial（部分失败）、failed（全部失败）、empty（没有可登记文件）。",
        },
        "items": {
            "type": "array",
            "description": "本页每个文件的登记回执。",
            "items": {
                "type": "object",
                "properties": {
                    "uri": {"type": "string", "description": "workspace:/ 相对路径。"},
                    "status": {"type": "string", "description": "registered、already_registered、missing 或 failed。"},
                    "item_status": {"type": "string", "description": "附件本身的处理状态。"},
                    "handle": {"type": "string", "description": "后续工具使用的 file_*/img_*/audio_* 句柄；失败时为空。"},
                    "reason": {"type": "string", "description": "未登记成功的原因。"},
                },
                "required": ["uri", "status", "handle"],
            },
        },
        "targets": {
            "type": "array",
            "description": "首页的目标解析结果；续读页为空。",
            "items": {
                "type": "object",
                "properties": {
                    "uri": {"type": "string"},
                    "requested": {"type": "string"},
                    "status": {"type": "string", "description": "resolved、missing、denied、unsupported 等。"},
                    "reason": {"type": "string"},
                    "file_count": {"type": "integer", "minimum": 0},
                },
                "required": ["status"],
            },
        },
        "registered_count": {"type": "integer", "minimum": 0, "description": "本页回执条目数。"},
        "shown_receipts": {"type": "integer", "minimum": 0},
        "handle_count": {"type": "integer", "minimum": 0, "description": "本页真正拿到 handle 的数量。"},
        "registered_through": {"type": "integer", "minimum": 0, "description": "已推进到的文件集合下标。"},
        "total_files": {"type": "integer", "minimum": 0},
        "truncated": {"type": "boolean", "description": "文件数量是否达到本次技术上限。"},
        "complete": {"type": "boolean"},
        "continuation": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "下一页的完整调用参数；没有下一页时为 null。",
        },
        "reason": {"type": "string", "description": "失败原因 token；登记成功时不出现。"},
        "detail": {"type": "string", "description": "失败诊断原文；登记成功时不出现。"},
    },
    "required": ["ok", "status"],
}

REGISTER_WORKSPACE_ITEMS_TOOL_SPEC = CapabilityToolSpec(
    capability_id="register_material_files",
    display_name="Register material files",
    description="Register existing workspace files as attachment handles for media processing and delivery. Large batches return complete handle receipts in continuation pages.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 500, "description": "workspace:/ file or directory paths from list_material_directory."},
            "recursive": {"type": "boolean", "description": "Recursively register files under directory targets. Default true."},
            "max_files": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "Maximum files in this registration operation. Default 500."},
            "cursor": {"type": "string", "description": "Opaque continuation cursor from a previous registration page. Pass only the cursor to continue registering the same resolved file set."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=("workspace_register",),
    visible_in=("desktop",),
    output_schema=REGISTER_MATERIAL_FILES_OUTPUT_SCHEMA,
    spec_version="1.2.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=32768,
)
# manage_generated_file reports two families: a register receipt (handle, name,
# size_bytes, sha256) and a shelf operation (managed/failures/unresolved).
# ``managed`` is projected to public file facts; host storage paths stay out.
MANAGE_GENERATED_FILE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "这次管理是否至少完成了一个真实动作。"},
        "action": {"type": "string", "description": "register、archive、delete 或 purge。"},
        "status": {
            "type": "string",
            "description": "register 时为 succeeded；归档/清理为 completed、partial、failed 或 empty。",
        },
        "handle": {"type": "string", "description": "register 成功后的 gen_* 句柄。"},
        "name": {"type": "string", "description": "register 的源文件名。"},
        "size_bytes": {"type": "integer", "minimum": 0},
        "sha256": {"type": "string", "description": "register 复制后的真实字节摘要。"},
        "managed": {
            "type": "array",
            "description": "已归档/删除/清理的生成文件事实。",
            "items": {
                "type": "object",
                "properties": {
                    "generated_id": {"type": "string"},
                    "generated_handle": {"type": "string"},
                    "output_title": {"type": "string"},
                    "output_format": {"type": "string"},
                    "file_size": {"type": "integer", "minimum": 0},
                    "status": {"type": "string", "description": "记录状态，通常为 removed。"},
                    "delivery_status": {"type": "string", "description": "本次动作：archive、delete 或 purge。"},
                    "file_deleted": {"type": "boolean", "description": "本次是否真的删掉了托管文件字节。"},
                    "file_already_absent": {"type": "boolean"},
                },
                "required": ["generated_id", "status"],
            },
        },
        "failures": {
            "type": "array",
            "description": "未能安全完成的生成文件；请按 code 如实说明。",
            "items": {
                "type": "object",
                "properties": {
                    "generated_id": {"type": "string"},
                    "generated_handle": {"type": "string"},
                    "target": {"type": "string"},
                    "code": {"type": "string", "description": "unsafe_path、not_file、delete_failed、record_update_failed 等。"},
                    "file_deleted": {"type": "boolean"},
                    "reason": {"type": "string"},
                    "cause": {"type": "string"},
                    "delete_error": {"type": "string"},
                },
                "required": ["generated_id", "code"],
            },
        },
        "unresolved": {"type": "array", "items": {"type": "string"}, "description": "没有匹配到生成记录的请求目标。"},
        "reason": {"type": "string", "description": "失败原因 token；成功时不出现。"},
    },
    "required": ["ok", "action", "status"],
}

# NoteContentReader.inspect_generated_file returns ok/generated/inspection and
# adds ``error`` when the read failed. ``generated`` and ``inspection`` are null
# on the branches that found no target or no inspection section.
INSPECT_GENERATED_FILE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "这一页是否真的读出来了。"},
        "error": {
            "type": "string",
            "description": "读取失败原因，例如 generated_file_not_found；成功时不出现。",
        },
        "generated": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "被读取的生成文件记录；没找到目标时为 null。",
        },
        "inspection": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "本次小节、截断与分页等读取事实；不适用时为 null。",
        },
        "text": {
            "type": "string",
            "description": "没有结构化业务字段时，这里是可直接引用的回执正文。",
        },
    },
    "required": ["ok"],
}

INSPECT_GENERATED_FILE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="inspect_generated_file",
    display_name="Inspect generated file",
    description=(
        "Re-read a file you generated: its body, head/tail, zip file list, or manifest. "
        "Read-only — does not send, modify, or delete."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "target": {"type": "string", "maxLength": 120, "description": "Generated id / 'latest' / file title. Default latest."},
            "section": {"type": "string", "maxLength": 260, "description": "content | head | tail | summary | file_list | manifest | file:<name>. Default content."},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 40000, "description": "Maximum characters. Default 12000."},
            "cursor": {"type": "string", "description": "Opaque continuation cursor from a previous inspect_generated_file content page; pass only the cursor to read the next page."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=INSPECT_GENERATED_FILE_OUTPUT_SCHEMA,
    spec_version="1.2.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=65536,
)
MANAGE_GENERATED_FILE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="manage_generated_file",
    display_name="Manage generated file",
    description=(
        "Manage files Akane generated in the current workbench. "
        "register copies an existing project file unchanged into managed storage and returns a gen_* handle and SHA-256; it does not send the file. "
        "archive only hides results; delete removes managed file bytes and hides results; "
        "purge also clears the stored content card. This tool never manages user attachments. "
        "When the user asks to clear the whole workbench, call this for generated results and "
        "clear_attachment_focus for user materials in the same tool round."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["register", "archive", "delete", "purge"],
                "description": "register copies an existing project file unchanged and returns its gen_* handle and SHA-256. archive hides; delete removes managed bytes; purge also clears stored content.",
            },
            "target": {
                "type": "string",
                "maxLength": 120,
                "description": "One generated handle/title, or latest/all. Prefer targets for multiple items.",
            },
            "targets": {
                "type": "array",
                "items": {"type": "string", "maxLength": 120},
                "maxItems": 50,
                "description": "Multiple generated handles/titles; use ['all'] for the whole generated shelf.",
            },
            "reason": {"type": "string", "maxLength": 200, "description": "Optional user-facing cleanup reason."},
            "path": {"type": "string", "maxLength": 4096, "description": "Required for register: project-relative file path, or an absolute file path inside your registered project."},
            "cwd": {"type": "string", "maxLength": 4096, "description": "Optional register directory; defaults to this task's project. Omit with an absolute path."},
        },
        "required": ["action"],
    },
    risk="medium",
    confirm="never",
    effects=("file_manage",),
    visible_in=("desktop", "qq"),
    output_schema=MANAGE_GENERATED_FILE_OUTPUT_SCHEMA,
    spec_version="1.3.0",
    schema_version=4,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)
