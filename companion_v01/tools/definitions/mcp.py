"""Canonical model-facing contract for Host-managed MCP connections."""

from __future__ import annotations

from capcore import CapabilityToolSpec
from companion_v01.mcp.contracts import CANONICAL_MCP_TRANSPORTS


# ``load_mcp`` returns the same atomic load payload as ``capability_load``:
# accepted members, the rendered documents and the exact rejection reason when
# the bundle could not be loaded as a whole.
LOAD_MCP_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "description": "ok when the bundle loaded; otherwise the rejection code.",
        },
        "reason": {"type": "string", "description": "Rejection code; empty on success."},
        "recovery_hint": {"type": "string"},
        "documents": {"type": "array", "items": {"type": ["object", "string"]}},
        "accepted_ids": {"type": "array", "items": {"type": "string"}},
        "accepted_members": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "id": {"type": "string"},
                    "revision": {"type": "string"},
                },
            },
        },
        "bundle_bytes": {"type": "integer"},
        "missing_capability_ids": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["status"],
}


# This entry never dispatches; it answers with one exact reason so the caller
# can switch to capability_invoke.
INVOKE_MCP_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "Always false: this entry never executes."},
        "status": {"type": "string"},
        "reason": {"type": "string"},
        "recommendedAction": {"type": "string"},
    },
    "required": ["ok", "status", "reason"],
}


# Branches differ by action: ``list`` returns the registry snapshot without
# ``ok``, a change returns ``ok``/``serverId``/``status``, and a failed candidate
# keeps its diagnostic plus ``lastGoodPreserved``.
MCP_MANAGE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "status": {
            "type": "string",
            "description": "Real service status, e.g. ok, enabled, disabled, not_found, error or migration_failed.",
        },
        "reason": {"type": "string"},
        "serverId": {"type": "string"},
        "mcpServers": {"type": "array", "items": {"type": "object"}},
        "tools": {"type": "array", "items": {"type": "object"}},
        "runtimeStatus": {"type": "string"},
        "runtimeReason": {"type": "string"},
        "registryMigration": {"type": "object"},
        "diagnostic": {"type": "object"},
        "recommendedAction": {"type": "string"},
        "lastGoodPreserved": {"type": "boolean"},
    },
}


LOAD_MCP_TOOL_SPEC = CapabilityToolSpec(
    capability_id="load_mcp",
    display_name="Load MCP tools",
    description=(
        "Load current usage and input schemas for visible tools by server_ids. "
        "Use capability_invoke with an exact capability_id and business arguments. "
        "Loading does not change native tools or grant permission."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "server_ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 80},
                "minItems": 1,
                "maxItems": 16,
            },
        },
        "required": ["server_ids"],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=LOAD_MCP_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=256 * 1024,
)


INVOKE_MCP_TOOL_SPEC = CapabilityToolSpec(
    capability_id="invoke_mcp",
    display_name="Invoke a known MCP tool",
    description=(
        "Compatibility entry for an exact server_id, tool_name and business arguments. "
        "This translates to capability_invoke and uses the target's current validation, "
        "permissions, approval and execution chain."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "server_id": {"type": "string", "minLength": 1, "maxLength": 80},
            "tool_name": {"type": "string", "minLength": 1, "maxLength": 160},
            "arguments": {"type": "object", "additionalProperties": True},
        },
        "required": ["server_id", "tool_name", "arguments"],
    },
    risk="medium",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=INVOKE_MCP_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=64 * 1024,
)


MCP_MANAGE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="mcp_manage",
    display_name="Configure, discover, restart, or remove MCP server connections",
    description=(
        "List, configure, discover, enable, disable, restart, or remove an MCP connection owned by "
        "this Akane Host. For a local stdio server, install its npm/Python/binary package separately "
        "with run_command, then configure its command here. A successful configure starts and initializes "
        "the candidate before replacing the last-good registration. Remove stops the managed session "
        "and removes only Akane's connection config; it never uninstalls external packages or deletes "
        "external source. Before installing or configuring third-party MCP software, verify its current "
        "official repository or registry entry, exact package/binary/image, startup command, authentication "
        "flow, and maintenance status with live tools; model memory and search snippets are not sufficient. "
        "Only the trusted desktop or configured owner QQ account may use this tool."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "configure", "discover", "enable", "disable", "restart", "remove"],
            },
            "server_id": {"type": "string", "minLength": 1, "maxLength": 80},
            "display_name": {"type": "string", "maxLength": 120},
            "transport": {"type": "string", "enum": list(CANONICAL_MCP_TRANSPORTS)},
            "command": {"type": "string", "maxLength": 1024},
            "args": {"type": "array", "items": {"type": "string", "maxLength": 2048}, "maxItems": 64},
            "cwd": {"type": "string", "maxLength": 1024},
            "env": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Host environment bindings. Use ${ENV_NAME} placeholders only; never pass credential literals.",
            },
            "url": {"type": "string", "maxLength": 2048},
            "headers": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Remote headers with ${ENV_NAME} placeholders; never pass credential literals.",
            },
            "enabled": {"type": "boolean"},
            "catalog_description": {
                "type": "string",
                "maxLength": 240,
                "description": "Stable one-line description shown in the compact MCP directory.",
            },
            "low_risk_allowlist": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 160},
                "maxItems": 128,
            },
        },
        "required": ["action"],
    },
    risk="medium",
    confirm="never",
    effects=("mcp_config_mutation",),
    visible_in=("desktop", "qq"),
    output_schema=MCP_MANAGE_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=32 * 1024,
)
