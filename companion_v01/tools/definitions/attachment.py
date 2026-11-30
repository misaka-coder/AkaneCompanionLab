"""Attachment focus, image material reload and paged document-reading contracts."""
from __future__ import annotations

from capcore import CapabilityToolSpec


# Real payloads from AttachmentInspectionMixin.inspect_attachment and
# RetryMixin.retry_attachment: ``item`` is the stored attachment record (kept as
# an opaque object here, its internals are not a stable contract) and may be
# null when nothing matched. ``status`` stays a free string on purpose: failure
# branches report specific reasons such as current_attachment_kind_unavailable.
_ATTACHMENT_ITEM_PROPERTY = {
    "anyOf": [{"type": "object"}, {"type": "null"}],
    "description": "匹配到的附件记录；没有匹配时为 null。内部字段不作为稳定契约。",
}

_TEXT_FALLBACK_PROPERTY = {
    "type": "string",
    "description": "没有结构化业务字段时，这里是可直接引用的回执正文。",
}

INSPECT_ATTACHMENT_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "只有确实匹配到目标附件或清单时才为 true。",
        },
        "status": {
            "type": "string",
            "description": "失败原因或匹配状态；未列入固定枚举，按实际分支返回。",
        },
        "item": _ATTACHMENT_ITEM_PROPERTY,
        "ambiguous_targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "匹配到多个候选的目标；需改用精确句柄重新指定。",
        },
        "text": _TEXT_FALLBACK_PROPERTY,
    },
    "required": ["ok"],
}

# AttachmentPagingMixin.read_section_page returns exactly one page of the
# snapshot plus the pagination facts needed to continue without re-reading.
READ_ATTACHMENT_SECTION_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "只有这一页真正读出来时才为 true；失败分支见 text。",
        },
        "content": {
            "type": "string",
            "description": "本页正文，只有这一页；不是整篇内容。",
        },
        "item": _ATTACHMENT_ITEM_PROPERTY,
        "page": {
            "type": "object",
            "description": "分页事实；用于判断是否读完以及内容是否变化。",
            "properties": {
                "fingerprint": {
                    "type": "string",
                    "description": "本页内容指纹；续读时作为游标绑定依据，内容变化后旧游标失效。",
                },
                "start_offset": {"type": "integer", "minimum": 0},
                "next_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "下一页的起始偏移；等于 total_chars 表示已读到底。",
                },
                "total_chars": {"type": "integer", "minimum": 0},
                "complete": {"type": "boolean", "description": "本页是否已到结尾。"},
                "window_done": {"type": "boolean"},
                "source_truncated": {
                    "type": "boolean",
                    "description": "true 表示原始文档本身超过抽取上限，后面还有未解析内容。",
                },
            },
        },
        "text": _TEXT_FALLBACK_PROPERTY,
    },
    "required": ["ok"],
}

RETRY_ATTACHMENT_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "重试是否被受理并执行成功。"},
        "status": {
            "type": "string",
            "description": "重试结果状态；未列入固定枚举，按实际分支返回。",
        },
        "item": _ATTACHMENT_ITEM_PROPERTY,
        "locator_available": {
            "type": "boolean",
            "description": "原始文件是否仍可定位；false 时重试无法继续。",
        },
        "retry_source": {
            "type": "string",
            "description": "这次重试的来源或触发方式，例如原始文件改写。",
        },
        "text": _TEXT_FALLBACK_PROPERTY,
    },
    "required": ["ok"],
}

# LoadMaterialToolHandler projects SessionImageMaterialResolver.build_model_image_inputs
# into stable handles plus the per-target reasons that kept an image out. Image bytes
# stay in model_image_inputs and never enter this value.
LOAD_IMAGES_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "至少加载到一张可用原图时才为 true。",
        },
        "status": {
            "type": "string",
            "description": "ready=全部请求目标都加载成功；partial=有目标没加载（见 unresolved）；"
            "失败分支为 unavailable。",
        },
        "handles": {
            "type": "array",
            "items": {"type": "string"},
            "description": "本次真正进入视觉证据消息的材料句柄，按加载顺序；只出现在成功分支。",
        },
        "image_count": {
            "type": "integer",
            "minimum": 1,
            "description": "已加载原图数量。",
        },
        "unresolved": {
            "type": "array",
            "description": "没有加载成功的目标及原因；全部成功时为空数组。",
            "items": {
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "调用方给出的目标原文。"},
                    "reason": {
                        "type": "string",
                        "description": "稳定原因 token，例如 image_not_found / image_size_limit / "
                        "image_total_size_limit / image_unreadable。",
                    },
                },
                "required": ["target", "reason"],
            },
        },
        "total_bytes": {
            "type": "integer",
            "minimum": 0,
            "description": "本次加载原图的总字节数。",
        },
        "targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "失败分支回显的请求目标；成功分支不带这个字段。",
        },
    },
    "required": ["ok", "status", "handles", "image_count", "unresolved"],
}

# ClearAttachmentFocusToolHandler projects AttachmentCleanupMixin.clear_focus. Store
# records stay inside the handler; the value carries the handles and storage facts a
# caller must not have to infer from the model-facing prose.
CLEAR_ATTACHMENT_FOCUS_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "至少有一个材料真正退出工作台时才为 true。",
        },
        "status": {
            "type": "string",
            "description": "成功为 cleared；失败分支为 not_found（没有匹配目标）或 "
            "ambiguous_target（目标存在多个候选）。",
        },
        "cleared": {
            "type": "array",
            "items": {"type": "string"},
            "description": "已退出工作台的材料句柄（attachment_handle 优先，回退 attachment_id）。",
        },
        "cleared_count": {
            "type": "integer",
            "minimum": 0,
            "description": "真正退出工作台的材料数量；cleared 可能因缺少句柄而更短。",
        },
        "purged_files": {
            "type": "array",
            "items": {"type": "string"},
            "description": "已真正删除托管副本的目标名；只有 delete_storage=true 时才可能非空。",
        },
        "purge_failures": {
            "type": "array",
            "description": "声明删除但实际未删除的副本；这些文件仍在磁盘上。",
            "items": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "code": {
                        "type": "string",
                        "description": "external_source_retained / storage_unavailable / "
                        "unmanaged_storage / storage_not_file / delete_failed。",
                    },
                },
                "required": ["target", "code"],
            },
        },
        "already_absent_files": {
            "type": "array",
            "items": {"type": "string"},
            "description": "本来就没有可删除本地副本的目标。",
        },
        "unresolved": {
            "type": "array",
            "items": {"type": "string"},
            "description": "没有匹配到的目标原文。",
        },
        "ambiguous_targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "存在多个候选、需要用户确认的目标。",
        },
        "target": {
            "type": "string",
            "description": "失败分支回显的单个目标；成功分支不带这个字段。",
        },
        "targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "失败分支回显的请求目标；成功分支不带这个字段。",
        },
    },
    "required": ["ok", "status", "cleared", "cleared_count"],
}


INSPECT_ATTACHMENT_TOOL_SPEC = CapabilityToolSpec(
    capability_id="inspect_attachment",
    display_name="Inspect attachment",
    description=(
        "List workbench materials or read a material's metadata and existing summary. Image pixels and visual details require load_images with up to five exact returned handles. In QQ groups, latest selects only attachments bound to this turn; use all or an exact handle for historical materials."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "target": {"type": "string", "maxLength": 120, "description": "'all' to list, or attachment id / title / filename / 'latest'. In QQ groups, latest only selects a current-turn bound attachment. Defaults to latest."},
            "kind": {"type": "string", "enum": ["any", "image", "file", "document", "audio"], "description": "Optional kind filter. Default any."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=INSPECT_ATTACHMENT_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=16384,
)

LOAD_MATERIAL_TOOL_SPEC = CapabilityToolSpec(
    capability_id="load_images",
    display_name="Load session images into visual context for viewing",
    description=(
        "Send the pixels of one to five images from the current session's workspace into the next multimodal "
        "model round. By default each image is transported at the smallest size that still meets the request "
        "budget; the pixels a transport step changed are reported in the result. Pass detail=\"original\" to "
        "re-read an image at the highest fidelity that fits, e.g. when small text or code was unreadable. "
        "It examines historical image contents regardless of who sent them. Use inspect_attachment first "
        "when the exact handle is unknown."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "targets": {"type": "array", "items": {"type": "string", "maxLength": 120}, "minItems": 1, "maxItems": 5, "description": "Current-session image handles such as img_001 or gen_002."},
            "purpose": {"type": "string", "maxLength": 240, "description": "Optional neutral verification goal. It is not image evidence and must not presuppose people, numbers, or conclusions."},
            "detail": {"type": "string", "enum": ["auto", "original"], "default": "auto", "description": "auto keeps resolution but may re-encode to meet the budget; original keeps the highest fidelity that fits when fine text must be read."},
        },
        "required": ["targets"],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=LOAD_IMAGES_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=8192,
)
RETRY_ATTACHMENT_TOOL_SPEC = CapabilityToolSpec(
    capability_id="retry_attachment",
    display_name="Retry attachment",
    description="Retry processing a failed or pending attachment in the workspace.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "target": {"type": "string", "maxLength": 120, "description": "Attachment id / title / filename, or 'latest'."},
            "kind": {"type": "string", "enum": ["any", "image", "file", "document", "audio"], "description": "Optional kind filter."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=("attachment_retry",),
    visible_in=("desktop", "qq"),
    output_schema=RETRY_ATTACHMENT_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=4096,
)

CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC = CapabilityToolSpec(
    capability_id="clear_attachment_focus",
    display_name="Clear attachment focus",
    description=(
        "Remove user-provided materials from the current workbench context when finished. "
        "Only deletes managed attachment bytes when the user explicitly asks. "
        "This tool never manages gen_* results; when the user asks to clear the whole workbench, "
        "also call manage_generated_file for generated results in the same tool round."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "target": {"type": "string", "maxLength": 120, "description": "current | latest | all | attachment id/title/filename."},
            "targets": {"type": "array", "items": {"type": "string", "maxLength": 120}, "maxItems": 30, "description": "Multiple specific materials to clear."},
            "kind": {"type": "string", "enum": ["any", "image", "file", "document", "audio"], "description": "Optional kind filter. Default any."},
            "delete_storage": {"type": "boolean", "description": "Delete original file bytes. Default false."},
            "reason": {"type": "string", "maxLength": 160, "description": "Optional reason."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=("workspace_clear",),
    visible_in=("desktop", "qq"),
    output_schema=CLEAR_ATTACHMENT_FOCUS_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=4096,
)
READ_ATTACHMENT_SECTION_TOOL_SPEC = CapabilityToolSpec(
    capability_id="read_attachment_section",
    display_name="Read attachment section",
    description=(
        "Expand a specific page, line range, table, or sheet of a long attachment. "
        "Only reveals already-parsed text; reports when no text layer exists."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "target": {"type": "string", "maxLength": 120, "description": "file id / title / filename / 'latest'."},
            "section": {"type": "string", "maxLength": 120, "description": "e.g. '第2页' / '第10-30行' / '第1个表' / 'Sheet1'."},
            "kind": {"type": "string", "enum": ["any", "file", "document"], "description": "Optional. Default document."},
            "cursor": {"type": "string", "description": "Opaque continuation cursor from a previous read_attachment_section page. Pass only the cursor to continue the same attachment section."},
        },
        "required": [],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=READ_ATTACHMENT_SECTION_OUTPUT_SCHEMA,
    spec_version="1.2.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=65536,
)
