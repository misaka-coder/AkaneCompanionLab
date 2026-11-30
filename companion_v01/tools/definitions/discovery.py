"""Stable entry points for the host-owned capability directory and dispatch."""

from __future__ import annotations

from capcore import CapabilityToolSpec


CAPABILITY_SEARCH_TOOL_SPEC = CapabilityToolSpec(
    capability_id="capability_search",
    display_name="Search capabilities",
    description=(
        "Search the capabilities that are already available in this turn. "
        "Optional case-insensitive substring search, not semantic search. "
        "Known exact ids can be loaded directly without searching. "
        "Use capability_list to browse even when a query has no matches."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "maxLength": 160,
                "description": "Optional case-insensitive text matched against id, name, and short description.",
            },
            "cursor": {
                "type": "string",
                "maxLength": 2048,
                "description": "Opaque cursor returned by a previous capability_search page.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 32,
                "description": "Maximum number of short entries to return. Defaults to 12.",
            },
            "kind": {
                "type": "string",
                "enum": ["all", "tool", "skill"],
                "description": "Optional filter for capability kind: all (default), tool, or skill.",
            },
        },
        "required": [],
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "status": {"type": "string", "enum": ["ok", "rejected"]},
            "items": {"type": "array", "items": {"type": "object"}},
            "next_cursor": {"type": "string"},
            "catalog_size": {"type": "integer", "minimum": 0},
            "match_count": {"type": "integer", "minimum": 0},
            "reason": {"type": "string"},
            "recovery_hint": {"type": "string"},
        },
        "required": ["status", "items", "next_cursor", "reason"],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="1.0.0",
    schema_version=1,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=32768,
)


CAPABILITY_LOAD_TOOL_SPEC = CapabilityToolSpec(
    capability_id="capability_load",
    display_name="Load capability schemas",
    description=(
        "First-stop loader: atomically load exact tools (tool:<id> or legacy <id>) and skills "
        "(skill:<name>) together with their required dependencies into independent context snapshots "
        "until compaction. Tools and skills may be mixed in one call; a missing dependency or an "
        "exceeded budget rejects the whole bundle, so nothing partially lands. Use capability_list or "
        "capability_search when the exact id is unknown. "
        "This returns interfaces and instructions but no on-disk paths; to open a skill's individual "
        "references/ files or to run its scripts, use load_skill(name, resource=...) instead. "
        "Invoke loaded tools with capability_invoke. Loading grants no permission and adds no native "
        "tools."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "capability_ids": {
                "type": "array",
                "items": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                },
                "minItems": 1,
                "maxItems": 32,
                "description": "Exact capability ids (tool:<id>, legacy <id>, or skill:<name>) from the visible directory, enumeration or history; search is optional.",
            },
        },
        "required": ["capability_ids"],
    },
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "status": {"type": "string", "enum": ["ok", "rejected"]},
            "accepted_ids": {"type": "array", "items": {"type": "string"}},
            "invocation": {"type": "string"},
            "missing_capability_ids": {"type": "array", "items": {"type": "string"}},
            "recovery_hint": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": [
            "status",
            "accepted_ids",
            "reason",
        ],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq", "web"),
    spec_version="1.0.0",
    schema_version=1,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=32768,
)


CAPABILITY_LIST_TOOL_SPEC = CapabilityToolSpec(
    capability_id="capability_list",
    display_name="List capabilities",
    description=(
        "Enumerate the currently visible capability directory (tools and skills) with exact ids and short purposes. "
        "Optional kind filter: all (default), tool, or skill. No search required; follow next_cursor for further entries."
    ),
    input_schema={
        "type": "object", "additionalProperties": False,
        "properties": {
            "cursor": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 32},
            "kind": {"type": "string", "enum": ["all", "tool", "skill"]},
        }, "required": [],
    },
    risk="low", confirm="never", effects=(), visible_in=("desktop", "qq", "web"),
    spec_version="1.0.0", schema_version=1, execution_class="sync", idempotency="read_only",
)

CAPABILITY_INVOKE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="capability_invoke",
    display_name="Invoke a capability",
    description=(
        "Execute an exact capability_id with its business arguments inside one arguments object. "
        "Use capability_load if its current usage is unclear. Current validation and permissions apply. "
        "For writes with an unknown outcome, check the original operation before resubmitting. "
        "Read failures may be retried according to their feedback."
    ),
    input_schema={
        "type": "object", "additionalProperties": False,
        "properties": {
            "capability_id": {"type": "string", "minLength": 1},
            "arguments": {"type": "object", "additionalProperties": True},
        }, "required": ["capability_id", "arguments"],
    },
    risk="medium", confirm="never", effects=(), visible_in=("desktop", "qq", "web"),
    spec_version="1.0.0", schema_version=1, execution_class="sync", idempotency="effectful",
)

MANAGE_TOOL_EXPOSURE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="manage_tool_exposure",
    display_name="Manage this session's tool cabinet",
    description=(
        "Get, set or reset this session's presentation overrides for exact available capability ids "
        "(tool:<id>, <id>, or skill:<name>). "
        "Modes: resident (native schema for tools; full usage bundle for skills), "
        "on_demand (short directory), catalog_only (full catalog only). "
        "Set requires ids and mode; get without ids reads all overrides, reset without ids clears them. "
        "Changes do not grant permissions, disable tools, or require loading before invocation. "
        "The receipt distinguishes desired choices from published exposure and states the publication boundary."
    ),
    input_schema={
        "type": "object", "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": ["get", "set", "reset"]},
            "capability_ids": {"type": "array", "minItems": 1, "maxItems": 32,
                               "items": {"type": "string", "minLength": 1, "maxLength": 128}},
            "mode": {"type": "string", "enum": ["resident", "on_demand", "catalog_only"]},
        }, "required": ["action"],
    },
    risk="low", confirm="never", effects=(), visible_in=("desktop", "qq", "web"),
    spec_version="1.0.0", schema_version=1, execution_class="sync", idempotency="idempotent",
)

__all__ = ["CAPABILITY_SEARCH_TOOL_SPEC", "CAPABILITY_LOAD_TOOL_SPEC", "CAPABILITY_LIST_TOOL_SPEC", "CAPABILITY_INVOKE_TOOL_SPEC", "MANAGE_TOOL_EXPOSURE_TOOL_SPEC"]
