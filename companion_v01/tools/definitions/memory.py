"""Package-owned memory projection and character-context tool contracts."""
from __future__ import annotations

from capcore import CapabilityToolSpec
from typing import Any
from memcore import build_native_memory_tool_specs


def _memcore_tool_contract(package_name: str, product_name: str) -> tuple[str, dict[str, Any]]:
    """Project the package-owned memory schema into an Akane capability name."""

    specs = build_native_memory_tool_specs(tool_format="plain", include_material_tool=False)
    spec = next(
        (item for item in specs if str(item.get("name") or "") == package_name),
        None,
    )
    if spec is None:
        raise RuntimeError(f"memcore_native_tool_contract_missing:{package_name}")
    name_projection = {
        "retrieve_for_turn": "retrieve_memory",
        "read_timeline": "read_memory_timeline",
        package_name: product_name,
    }

    def _rename(value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key): _rename(item) for key, item in value.items()}
        if isinstance(value, list):
            return [_rename(item) for item in value]
        if isinstance(value, str):
            projected = value
            for source_name, target_name in name_projection.items():
                projected = projected.replace(source_name, target_name)
            return projected
        return value

    return str(_rename(spec.get("description")) or ""), dict(_rename(spec.get("parameters")) or {})


def _conversation_read_contract(description: str, schema: dict[str, Any], *, diagnostics: bool = True) -> tuple[str, dict[str, Any]]:
    properties = dict(schema.get("properties") or {})
    properties.pop("cross_conversation", None)
    ref_hints = {
        "memory_id": " Accept the exact returned memoryN (or sourceN for raw records) reference; legacy full IDs remain supported.",
        "memory_ids": " Accept exact returned memoryN (or sourceN for raw records) references; legacy full IDs remain supported.",
        "within_memory_id": " Accept the exact returned memoryN reference; legacy full IDs remain supported.",
        "anchor_source_id": " Accept the exact returned sourceN reference; legacy full source IDs remain supported.",
        "cursor": " Accept the exact returned pageN cursor; legacy full cursors remain supported.",
        "match_ref": " Accept the exact returned matchN reference; legacy full credentials remain supported.",
    }
    for key, hint in ref_hints.items():
        if key in properties:
            properties[key] = {**properties[key], "description": str(properties[key].get("description") or "") + hint}
    properties["conversation"] = {
        "type": "string", "maxLength": 48,
        "description": 'Optional single target: "current" (default), "master", or "group:123456" '
                       "(does not access other working Agent sessions; use list_memory_conversations if the group number is unknown).",
    }
    if diagnostics:
        properties["include_diagnostics"] = {
            "type": "boolean",
            "description": "Default false: return evidence, scope, coverage and continuation only. "
                           "Set true to inspect native read metadata/counts when diagnosing a read. "
                           "This host presentation option may accompany a cursor or match_ref; "
                           "it does not change the selected evidence or paging.",
        }
    return (
        "首次跨会话读取时指定 conversation（仅限 current、master 或可读 QQ 群；不含其他工作会话）；已选卡片 ID 和读取凭据继承可信工具结果的来源会话。"
        "空结果不会自动搜索其他会话；后续打开和分页保持所选来源。"
        "使用返回的 memoryN/sourceN/matchN/pageN，不自行构造；按 continuation 续读，通常只传 cursor。"
        "引用未知时重新 browse，不猜编号。回答范围以实际读到的证据为准；选取部分原话时说明是举例。 " + description,
        {**schema, "properties": properties},
    )


_RETRIEVE_MEMORY_DESCRIPTION, _RETRIEVE_MEMORY_SCHEMA = _memcore_tool_contract(
    "retrieve_for_turn",
    "retrieve_memory",
)
_READ_MEMORY_TIMELINE_DESCRIPTION, _READ_MEMORY_TIMELINE_SCHEMA = _memcore_tool_contract(
    "read_timeline",
    "read_memory_timeline",
)
_BROWSE_MEMORY_DESCRIPTION, _BROWSE_MEMORY_SCHEMA = _memcore_tool_contract(
    "browse_memory",
    "browse_memory",
)
_OPEN_MEMORY_DESCRIPTION, _OPEN_MEMORY_SCHEMA = _memcore_tool_contract(
    "open_memory",
    "open_memory",
)

_RETRIEVE_MEMORY_DESCRIPTION, _RETRIEVE_MEMORY_SCHEMA = _conversation_read_contract(
    _RETRIEVE_MEMORY_DESCRIPTION, _RETRIEVE_MEMORY_SCHEMA, diagnostics=False)
_READ_MEMORY_TIMELINE_DESCRIPTION, _READ_MEMORY_TIMELINE_SCHEMA = _conversation_read_contract(
    _READ_MEMORY_TIMELINE_DESCRIPTION, _READ_MEMORY_TIMELINE_SCHEMA)
_BROWSE_MEMORY_DESCRIPTION, _BROWSE_MEMORY_SCHEMA = _conversation_read_contract(
    _BROWSE_MEMORY_DESCRIPTION, _BROWSE_MEMORY_SCHEMA)
_OPEN_MEMORY_DESCRIPTION, _OPEN_MEMORY_SCHEMA = _conversation_read_contract(
    _OPEN_MEMORY_DESCRIPTION, _OPEN_MEMORY_SCHEMA)

_SOURCE_ID_NOTE = (
    "压缩结果卡片里给出的 source_id（形如 tooltrace:<hash>:tool_use 或 tooltrace:<hash>:tool_result）"
    "本身就是完整 id，可原样作为 memory_id 或 anchor_source_id 传入；它不是前缀，"
    "漏掉末尾的 :tool_use/:tool_result 会返回 memory_not_found_or_out_of_scope，"
    "那不是权限问题，补全后缀再读。"
)

_OPEN_MEMORY_DESCRIPTION = _SOURCE_ID_NOTE + _OPEN_MEMORY_DESCRIPTION
_READ_MEMORY_TIMELINE_DESCRIPTION = _SOURCE_ID_NOTE + _READ_MEMORY_TIMELINE_DESCRIPTION


def _clarify_explicit_kind_contract(schema: dict[str, Any]) -> dict[str, Any]:
    """State the include_explicit/kind_patterns coupling the package schema omits.

    Passing include_explicit=true without kind_patterns (or the reverse) is
    rejected by validation, which historically turned whole retrievals into
    empty results. The descriptions are patched Akane-side so the fix reaches
    the model without a memcore wheel change.
    """
    properties = dict(schema.get("properties") or {})
    if "include_explicit" in properties:
        properties["include_explicit"] = {
            **properties["include_explicit"],
            "description": (
                "Whether this query needs explicit trace/event/material records. "
                "Set true only WITH kind_patterns "
                '(e.g. ["tool.*"]); true without kind_patterns is rejected '
                "and returns nothing. Leave false for ordinary chat."
            ),
        }
    if "kind_patterns" in properties:
        properties["kind_patterns"] = {
            **properties["kind_patterns"],
            "description": (
                'Kinds of explicit trace/event/material records to include (e.g. "tool.*"). '
                "Only valid together with include_explicit=true; "
                "omit both unless tool/material traces are specifically needed."
            ),
        }
    return {**schema, "properties": properties}


_RETRIEVE_MEMORY_SCHEMA = _clarify_explicit_kind_contract(_RETRIEVE_MEMORY_SCHEMA)

_MEMORY_SOURCE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "source_id": {"type": "string"},
        "memory_id": {"type": "string"},
        "role": {"type": "string"},
        "actor_id": {"type": "string"},
        "actor_display_name": {"type": "string"},
        "entry_type": {"type": "string"},
        "kind": {"type": "string"},
        "timestamp": {"type": "integer"},
        "content": {"type": "string"},
        "text": {"type": "string"},
    },
    "additionalProperties": True,
}

_RETRIEVE_MEMORY_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "conversation": {"type": "string"},
        "source_label": {"type": "string"},
        "within_memory_id": {"type": ["string", "null"]},
        "returned_match_count": {"type": "integer", "minimum": 0},
        "truncated": {"type": "boolean"},
        "omitted_match_count": {"type": "integer", "minimum": 0},
        "entity_filter_relaxed": {"type": "boolean"},
        "candidate_counts": {"type": "object", "additionalProperties": True},
        "navigation": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "match_index": {"type": "integer"},
                    "layer": {"type": "string"},
                    "memory_id": {"type": "string"},
                    "source_id": {"type": "string"},
                    "turn_id": {"type": "string"},
                    "time": {"type": "string"},
                    "timestamp": {"type": "integer"},
                },
                "additionalProperties": False,
            },
        },
        "hits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "match_index": {"type": "integer"},
                    "snippet": {"type": "string"},
                    "layer": {"type": "string"},
                    "memory_id": {"type": "string"},
                    "source_id": {"type": "string"},
                    "time": {"type": "string"},
                    "timestamp": {"type": "integer"},
                },
                "required": ["match_index", "snippet"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["ok", "status", "reason"],
    "additionalProperties": False,
}

_READ_MEMORY_TIMELINE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "conversation": {"type": "string"},
        "source_label": {"type": "string"},
        "projection": {"type": "string"},
        "date_from": {"type": "string"},
        "date_to": {"type": "string"},
        "time_periods": {"type": "array", "items": {"type": "string"}},
        "anchor_source_id": {"type": "string"},
        "before_turns": {"type": "integer"},
        "after_turns": {"type": "integer"},
        "coverage_complete": {"type": "boolean"},
        "next_cursor": {"type": "string"},
        "selected_logical_unit_count": {"type": "integer"},
        "selected_entry_count": {"type": "integer"},
        "returned_logical_unit_count": {"type": "integer"},
        "returned_entry_count": {"type": "integer"},
        "message_count": {"type": "integer"},
        "coverage": {"type": "object", "additionalProperties": True},
        "sources": {"type": "array", "items": _MEMORY_SOURCE_ITEM_SCHEMA},
        "suggested_next_actions": {"type": "array"},
        "text": {"type": "string"},
    },
    "required": ["status"],
    "additionalProperties": True,
}

_BROWSE_MEMORY_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "conversation": {"type": "string"},
        "source_label": {"type": "string"},
        "node_types": {"type": "array", "items": {"type": "string"}},
        "matched_card_count": {"type": "integer"},
        "returned_card_count": {"type": "integer"},
        "remaining_card_count": {"type": "integer"},
        "page_complete": {"type": "boolean"},
        "page_size": {"type": "integer"},
        "next_cursor": {"type": "string"},
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "memory_id": {"type": "string"},
                    "node_type": {"type": "string"},
                    "memory_title": {"type": "string"},
                    "catalog_hint": {"type": "string"},
                    "period_start_at": {"type": "string"},
                    "period_end_at": {"type": "string"},
                    "matched_terms": {"type": "array", "items": {"type": "string"}},
                    "matched_source_count": {"type": "integer"},
                    "match_ref": {"type": "string"},
                    "match_preview": {"type": "object", "additionalProperties": True},
                },
                "additionalProperties": True,
            },
        },
        "coverage": {"type": "object", "additionalProperties": True},
        "suggested_next_actions": {"type": "array"},
        "text": {"type": "string"},
    },
    "required": ["status"],
    "additionalProperties": True,
}

_OPEN_MEMORY_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "conversation": {"type": "string"},
        "source_label": {"type": "string"},
        "view": {"type": "string"},
        "memory_id": {"type": "string"},
        "memory_ids": {"type": "array", "items": {"type": "string"}},
        "node_type": {"type": "string"},
        "detail": {"type": "string"},
        "projection": {"type": "string"},
        "read_mode": {"type": "string"},
        "source_mode": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "keyword_match": {"type": "string"},
        "speaker_ids": {"type": "array", "items": {"type": "string"}},
        "matched_source_count": {"type": "integer"},
        "returned_source_count": {"type": "integer"},
        "remaining_source_count": {"type": "integer"},
        "page_complete": {"type": "boolean"},
        "next_cursor": {"type": "string"},
        "result": {"type": "object", "additionalProperties": True},
        "sources": {"type": "array", "items": _MEMORY_SOURCE_ITEM_SCHEMA},
        "suggested_next_actions": {"type": "array"},
        "text": {"type": "string"},
    },
    "required": ["status"],
    "additionalProperties": True,
}

_LIST_MEMORY_CONVERSATIONS_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "conversation": {"type": "string"},
                    "display_name": {"type": "string"},
                    "current": {"type": "boolean"},
                },
                "additionalProperties": True,
            },
        },
        "next_cursor": {"type": "string"},
        "complete": {"type": "boolean"},
        "directory_complete": {"type": "boolean"},
        "directory_note": {"type": "string"},
        "suggested_next_actions": {"type": "array"},
    },
    "required": ["status"],
    "additionalProperties": True,
}


RETRIEVE_MEMORY_TOOL_SPEC = CapabilityToolSpec(
    capability_id="retrieve_memory",
    display_name="Retrieve memory",
    description=_RETRIEVE_MEMORY_DESCRIPTION,
    input_schema=_RETRIEVE_MEMORY_SCHEMA,
    output_schema=_RETRIEVE_MEMORY_OUTPUT_SCHEMA,
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="2.1.0",
    schema_version=3,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=16384,
)

READ_MEMORY_TIMELINE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="read_memory_timeline",
    display_name="Read memory timeline",
    description=_READ_MEMORY_TIMELINE_DESCRIPTION,
    input_schema=_READ_MEMORY_TIMELINE_SCHEMA,
    output_schema=_READ_MEMORY_TIMELINE_OUTPUT_SCHEMA,
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="2.2.0",
    schema_version=4,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=16384,
)

BROWSE_MEMORY_TOOL_SPEC = CapabilityToolSpec(
    capability_id="browse_memory",
    display_name="Browse memory catalog",
    description=_BROWSE_MEMORY_DESCRIPTION,
    input_schema=_BROWSE_MEMORY_SCHEMA,
    output_schema=_BROWSE_MEMORY_OUTPUT_SCHEMA,
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="2.2.0",
    schema_version=4,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=65536,
)

OPEN_MEMORY_TOOL_SPEC = CapabilityToolSpec(
    capability_id="open_memory",
    display_name="Open memory evidence",
    description=_OPEN_MEMORY_DESCRIPTION,
    input_schema=_OPEN_MEMORY_SCHEMA,
    output_schema=_OPEN_MEMORY_OUTPUT_SCHEMA,
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="2.4.0",
    schema_version=6,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=65536,
)

LIST_MEMORY_CONVERSATIONS_TOOL_SPEC = CapabilityToolSpec(
    capability_id="list_memory_conversations",
    display_name="List readable memory conversations",
    description=("列出当前角色域中可读的记忆会话目录（current，以及跨会话开启且授权时的 master 与 QQ 群），"
                 "不检索消息、也不含其他工作会话（工作会话请用 manage_subagents）。"
                 "关闭跨会话或非主人私聊时仅返回 current；返回的 conversation 可直接传入记忆读取工具。"),
    input_schema={
        "type": "object", "additionalProperties": False,
        "properties": {
            "cursor": {"type": "string", "description": "上一页返回的 opaque cursor；续页只传 cursor。"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页最多返回的会话数，默认 20。"},
        },
        "required": [],
    },
    output_schema=_LIST_MEMORY_CONVERSATIONS_OUTPUT_SCHEMA,
    risk="low", confirm="never", effects=(), visible_in=("desktop", "qq", "web"),
    spec_version="1.0.0", schema_version=1, execution_class="sync",
    idempotency="read_only", max_result_bytes=16384,
)

# ── M66-C: Canonical ToolSpecs for remaining built-in families ──────────────
# Each family below removes the corresponding TOOL_METADATA_BY_TYPE input_schema
# as a semantic authority for that tool; the spec itself is the only contract.

# LoadCharacterContextToolHandler projects CharacterContextLibraryService.load_context.
# ``loaded`` keeps the entry bodies the model also sees; ``failed`` keeps the
# service's per-target reason so a program consumer never has to guess why an
# entry is missing.
LOAD_CHARACTER_CONTEXT_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "至少读到一条角色资料正文时才为 true。",
        },
        "status": {
            "type": "string",
            "description": "loaded=全部目标都读到；partial=部分目标失败（见 failed）；"
            "unavailable=一条也没读到（失败分支）。",
        },
        "loaded": {
            "type": "array",
            "description": "真正读取到的角色资料条目及其正文；只出现在成功分支。",
            "items": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "资料条目的稳定引用，例如 relationships/魔理沙。",
                    },
                    "library": {"type": "string", "description": "所属资料库的展示名。"},
                    "name": {"type": "string", "description": "条目名。"},
                    "content": {
                        "type": "string",
                        "description": "条目正文，与模型看到的展开内容一致；不是整包资料。",
                    },
                },
                "required": ["target", "content"],
            },
        },
        "loaded_targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "已读取条目的稳定引用，与 state_updates.character_context.loaded 一致。",
        },
        "failed": {
            "type": "array",
            "description": "没有读取到的目标及稳定原因。",
            "items": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "status": {
                        "type": "string",
                        "description": "not_found / read_failed / empty 之一。",
                    },
                    "reason": {
                        "type": "string",
                        "description": "稳定原因 token，例如 target_not_in_character_manifest / "
                        "file_unavailable / file_empty。",
                    },
                },
                "required": ["target", "status"],
            },
        },
        "targets": {
            "type": "array",
            "items": {"type": "string"},
            "description": "失败分支回显的请求目标；成功分支不带这个字段。",
        },
    },
    "required": ["ok", "status", "loaded", "loaded_targets", "failed"],
}

LOAD_CHARACTER_CONTEXT_TOOL_SPEC = CapabilityToolSpec(
    capability_id="load_character_context",
    display_name="Load character context",
    description=(
        "Load specific entries from the active character pack's context libraries by their target names. "
        "Read-only; does not modify anything."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "targets": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": 20,
                "description": "Target names to load, taken from the character pack's listed libraries/entries.",
            },
        },
        "required": ["targets"],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    output_schema=LOAD_CHARACTER_CONTEXT_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=32768,
)
