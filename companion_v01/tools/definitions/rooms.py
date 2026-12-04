"""Canonical built-in tool spec for desktop multi-Agent collaboration rooms."""
from __future__ import annotations

from typing import Any

from capcore import CapabilityToolSpec

from ..protocol.action_arguments import action_usage
from ..results.continuation import FINISH_TURN_PARAMETER


AGENT_ROOM_ACTION_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "list": ((), ("cursor", "include_archived", "limit")),
    "info": (("room_id",), ()),
    "read": (("room_id",), ("after_seq", "cursor", "limit")),
    "create": (("title",), ("announcement", "participants", "request_id")),
    "set_announcement": (("room_id", "expected_revision", "announcement"), ("request_id",)),
    "invite": (("room_id", "expected_revision", "participants"), ("request_id",)),
    "remove": (("room_id", "expected_revision", "membership_id"), ("request_id",)),
    "archive": (("room_id", "expected_revision"), ("request_id",)),
    "dissolve": (("room_id", "expected_revision"), ("request_id",)),
    "post": (("body",), ("room_id", "mentions", "wake_policy", "reply_to_seq", "artifact_handles", "finish_turn", "request_id")),
    "wake": (("room_id", "membership_ids"), ("order", "body", "request_id")),
}

_WAKE_RECEIPT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "wake_id": {"type": ["string", "null"]},
        "membership_id": {"type": "string"},
        "status": {
            "type": "string",
            "enum": ["pending", "skipped_self", "not_requested", "deferred", "cancelled", "rejected"],
        },
        "depends_on_wake_id": {"type": ["string", "null"]},
        "reason": {"type": "string"},
    },
    "required": ["membership_id", "status"],
    "additionalProperties": True,
}

_ARTIFACT_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "grant_ref": {"type": "string"},
        "name": {"type": "string"},
        "kind": {"type": "string", "enum": ["generated", "attachment"]},
        "size_bytes": {"type": "integer", "minimum": 0},
    },
    "required": ["grant_ref", "name", "kind"],
    "additionalProperties": True,
}

AGENT_ROOM_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "True when the room read or write succeeded."},
        "status": {"type": "string", "description": "committed on writes, ok on reads, rejected/failed on errors."},
        "reason": {"type": "string", "description": "Optional failure or rejection reason token."},
        "http_status": {"type": "integer", "description": "Optional domain HTTP-equivalent status code on error."},
        "room_id": {"type": "string", "description": "Target collaboration room ID."},
        "seq": {"type": "integer", "description": "Committed room event sequence number."},
        "event_id": {"type": "string", "description": "Committed room event ID."},
        "revision": {"type": "integer", "description": "Room revision after mutation."},
        "duplicate": {"type": "boolean", "description": "True when request_id matched an already-committed write."},
        "wakes": {
            "type": "array",
            "items": _WAKE_RECEIPT_SCHEMA,
            "description": "Wake receipts; pending means queued in the outbox, not delivered or read.",
        },
        "artifacts": {
            "type": "array",
            "items": _ARTIFACT_SUMMARY_SCHEMA,
            "description": "Granted room attachment summaries without host filesystem paths.",
        },
        "rooms": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "room": {"type": "object", "additionalProperties": True},
        "members": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "events": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "next_after_seq": {"type": "integer"},
        "high_water_seq": {"type": "integer"},
        "has_more": {"type": "boolean"},
        "next_cursor": {"type": ["string", "null"]},
    },
    "required": ["ok"],
    "additionalProperties": True,
}

AGENT_ROOM_TOOL_SPEC = CapabilityToolSpec(
    capability_id="agent_room",
    display_name="Participate in or manage desktop collaboration rooms",
    description=(
        "Interact with desktop multi-Agent collaboration rooms. Your ordinary final reply stays in your "
        "own conversation and is NEVER forwarded to a room automatically; to speak in a room, explicitly "
        "call agent_room(action='post', body=...). Only a unique host-bound room wake supplies the default "
        "destination; otherwise use list, then pass room_id='roomN'. An explicit target always wins. "
        "Posts sync without waking by default. Use wake_policy='all' for a group handoff, mentions for specific members, or "
        "action='wake' (owner/moderator only; order='parallel' or 'serial') to explicitly wake model members. "
        "For post only, set finish_turn=true when posting to the room is your last step and no further reply "
        "in the current conversation is needed (errors always return for follow-up). Management actions "
        "(set_announcement, invite, remove, archive, dissolve) require expected_revision from info/list or the "
        "previous write receipt. Desktop-only; unavailable in QQ sessions."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": list(AGENT_ROOM_ACTION_FIELDS),
                "description": action_usage(AGENT_ROOM_ACTION_FIELDS),
            },
            "room_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 96,
                "pattern": "\\S",
                "description": "Stable roomN in this desktop space (legacy long IDs accepted). Optional only for a post from a uniquely bound room wake.",
            },
            "title": {
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "\\S",
                "description": "create only: room title.",
            },
            "announcement": {
                "type": "string",
                "maxLength": 4096,
                "description": "create / set_announcement: room announcement text (empty string clears it).",
            },
            "participants": {
                "type": "array",
                "maxItems": 32,
                "items": {"type": "string", "minLength": 1, "maxLength": 96, "pattern": "\\S"},
                "description": "create / invite: participant_refs to add (e.g. human, parent_model, subagent_<hex>).",
            },
            "membership_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 96,
                "pattern": "\\S",
                "description": "remove only: active membership_id to remove from the room.",
            },
            "membership_ids": {
                "type": "array",
                "minItems": 1,
                "maxItems": 32,
                "items": {"type": "string", "minLength": 1, "maxLength": 96, "pattern": "\\S"},
                "description": "wake only: ordered active membership_ids to wake.",
            },
            "order": {
                "type": "string",
                "enum": ["parallel", "serial"],
                "default": "parallel",
                "description": "wake only: parallel wakes all listed members concurrently; serial wakes them in order.",
            },
            "expected_revision": {
                "type": "integer",
                "minimum": 1,
                "maximum": 2**53 - 1,
                "description": "Latest room revision for optimistic concurrency on management mutations.",
            },
            "body": {
                "type": "string",
                "maxLength": 12000,
                "description": "post (required, non-empty) or wake (optional prompt note): UTF-8 message body.",
            },
            "mentions": {
                "type": "array",
                "maxItems": 32,
                "items": {"type": "string", "minLength": 1, "maxLength": 96, "pattern": "\\S"},
                "description": "post only: active membership_ids to explicitly @-mention and wake.",
            },
            "wake_policy": {
                "type": "string", "enum": ["sync", "all"],
                "description": "post only: sync by default; all wakes eligible peers without listing IDs. Nonempty mentions target only those members in either mode.",
            },
            "reply_to_seq": {
                "type": "integer",
                "minimum": 1,
                "maximum": 2**53 - 1,
                "description": "post only: optional message seq in this room to reply to.",
            },
            "artifact_handles": {
                "type": "array",
                "maxItems": 16,
                "items": {"type": "string", "minLength": 1, "maxLength": 120, "pattern": "\\S"},
                "description": "post only: exact material handles (file_*, img_*, audio_*, gen_*) to grant to room members.",
            },
            "finish_turn": dict(FINISH_TURN_PARAMETER),
            "request_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 192,
                "pattern": "\\S",
                "description": "Optional idempotency key for write actions; derived from the invocation when omitted.",
            },
            "after_seq": {
                "type": "integer",
                "minimum": 0,
                "maximum": 2**53 - 1,
                "description": "read only: return events strictly after this seq; mutually exclusive with cursor.",
            },
            "cursor": {
                "type": "string",
                "minLength": 1,
                "maxLength": 2048,
                "pattern": "\\S",
                "description": "list / read only: opaque pagination cursor from the prior page.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 50,
                "description": "list / read only: maximum items per page (1..100).",
            },
            "include_archived": {
                "type": "boolean",
                "default": False,
                "description": "list only: include archived rooms (desktop owner only).",
            },
        },
        "required": ["action"],
    },
    risk="medium",
    confirm="never",
    effects=("memory", "background_task"),
    visible_in=("desktop",),
    output_schema=AGENT_ROOM_OUTPUT_SCHEMA,
    spec_version="1.0.0",
    schema_version=1,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=131072,
)
