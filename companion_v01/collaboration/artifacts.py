"""Interval-scoped room artifact grants; never expose host paths or raw scopes."""
from __future__ import annotations

import hashlib
import json
import mimetypes
from pathlib import Path
from typing import Any
from uuid import uuid4

from companion_v01.materials.references.transfer import (
    CANONICAL_ARTIFACT_PREFIXES,
    LEGACY_ATTACHMENT_PREFIXES,
)

from .models import CollaborationError, Principal, canonical_json

MAX_ROOM_ARTIFACTS = 16


def _grant_id() -> str:
    return f"rgrant_{uuid4().hex}"


def normalize_artifact_handles(handles: Any) -> tuple[str, ...]:
    if handles is None:
        return ()
    if not isinstance(handles, (list, tuple)):
        raise CollaborationError(422, "invalid_artifact_handles")
    if len(handles) > MAX_ROOM_ARTIFACTS:
        raise CollaborationError(422, "too_many_artifact_handles")
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in handles:
        if not isinstance(raw, str):
            raise CollaborationError(422, "invalid_artifact_handle")
        value = raw.strip()
        if not value or len(value) > 120 or any(ch in value for ch in "/\\\x00"):
            raise CollaborationError(422, "invalid_artifact_handle")
        if not _handle_kind(value):
            raise CollaborationError(422, "invalid_artifact_handle")
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return tuple(ordered)


def _handle_kind(handle: str) -> str:
    if handle.startswith("gen_"):
        return "generated"
    if handle.startswith((*CANONICAL_ARTIFACT_PREFIXES, *LEGACY_ATTACHMENT_PREFIXES)):
        return "attachment"
    return ""


def _material_identity(engine: Any, principal: Principal, *, conversation_ref: str = "") -> tuple[str, str]:
    """Match DesktopWorkbench.material_identity: subagents use parent coords; role/human honor private alias."""
    if principal.participant_ref.startswith("subagent_"):
        return principal.profile_user_id, principal.session_id
    policy = getattr(engine, "owner_private_policy", None) if engine is not None else None
    if policy is None:
        return principal.profile_user_id, principal.session_id
    payload: dict[str, Any] = {
        "real_user_id": principal.profile_user_id,
        "user_id": principal.session_id,
        "client_mode": "desktop_pet",
    }
    if conversation_ref:
        payload["_memory_desktop_ref"] = conversation_ref
    try:
        resolved = policy.resolve(payload, character=principal.character_pack_id)
        if getattr(resolved, "memory_identity", None):
            return tuple(resolved.memory_identity)
    except Exception:
        pass
    return principal.profile_user_id, principal.session_id


def _sanitize_name(item: dict[str, Any], path: Path) -> str:
    raw = str(item.get("origin_name") or item.get("output_title") or item.get("name") or path.name or "file")
    name = Path(raw).name or path.name or "file"
    if path.suffix and not name.lower().endswith(path.suffix.lower()):
        name += path.suffix
    return name


def _resolve_existing_handle(
    engine: Any,
    *,
    profile: str,
    session: str,
    character: str,
    handle: str,
    kind: str,
) -> tuple[dict[str, Any], Path]:
    if engine is None:
        raise CollaborationError(503, "room_artifact_service_unavailable")
    resolver = (
        getattr(engine, "resolve_desktop_pet_generated_file", None)
        if kind == "generated"
        else getattr(engine, "resolve_desktop_pet_attachment_file", None)
    )
    if not callable(resolver):
        raise CollaborationError(503, "room_artifact_service_unavailable")
    found = resolver(profile_user_id=profile, session_id=session, target=handle)
    if found is None:
        raise CollaborationError(404, "room_artifact_not_found")
    item, raw_path = found
    expected_key = "generated_handle" if kind == "generated" else "attachment_handle"
    if handle != item.get(expected_key):
        raise CollaborationError(404, "room_artifact_not_found")
    if kind == "attachment":
        item_char = str((item.get("detail") or {}).get("character_pack_id") or "")
        if item_char != character:
            raise CollaborationError(404, "room_artifact_not_found")
    path = Path(raw_path)
    if not path.is_file():
        raise CollaborationError(404, "room_artifact_unavailable")
    return dict(item), path


def prepare_artifact_grants(
    engine: Any,
    principal: Principal,
    artifact_handles: Any,
    *,
    conversation_ref: str = "",
) -> list[dict[str, Any]]:
    """Verify exact sender handles outside SQLite lock and build minimal auditable grant rows."""
    handles = normalize_artifact_handles(artifact_handles)
    if not handles:
        return []
    profile, session = _material_identity(engine, principal, conversation_ref=conversation_ref)
    grants: list[dict[str, Any]] = []
    for handle in handles:
        kind = _handle_kind(handle)
        item, path = _resolve_existing_handle(
            engine,
            profile=profile,
            session=session,
            character=principal.character_pack_id,
            handle=handle,
            kind=kind,
        )
        # Also try parent coordinates if role/human share-alias didn't hold the handle (never cross-user).
        stat = path.stat()
        name = _sanitize_name(item, path)
        mime_type = str(item.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        grant_ref = _grant_id()
        scope_payload = canonical_json({
            "profile": profile,
            "session": session,
            "character": principal.character_pack_id,
            "kind": kind,
            "name": name,
            "mime_type": mime_type,
        })
        fingerprint = hashlib.sha256(
            canonical_json([handle, scope_payload, int(stat.st_size), str(item.get("sha256") or "")]).encode("ascii")
        ).hexdigest()
        summary = {
            "grant_ref": grant_ref,
            "name": name,
            "kind": kind,
            "size_bytes": int(stat.st_size),
        }
        grants.append({
            "room_grant_id": grant_ref,
            "source_resource_id": handle,
            "source_scope": scope_payload,
            "fingerprint": fingerprint,
            "summary": summary,
        })
    return grants


def insert_artifact_grants(conn: Any, *, room_id: str, event_seq: int, grants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for grant in grants:
        conn.execute(
            "INSERT INTO room_artifact_grants "
            "(room_grant_id, room_id, event_seq, source_resource_id, source_scope, fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                grant["room_grant_id"],
                room_id,
                event_seq,
                grant["source_resource_id"],
                grant["source_scope"],
                grant["fingerprint"],
            ),
        )
        summaries.append(dict(grant["summary"]))
    return summaries


def authorize_and_load_grant(
    conn: Any,
    *,
    principal: Principal,
    room_id: str,
    grant_ref: str,
) -> dict[str, Any]:
    """Validate room membership interval [joined_seq, left_seq) against grant.event_seq."""
    if not isinstance(grant_ref, str) or not grant_ref.strip() or len(grant_ref) > 96:
        raise CollaborationError(422, "invalid_grant_ref")
    room = conn.execute(
        "SELECT * FROM rooms WHERE room_id = ? AND space_key = ?",
        (room_id, principal.space_key),
    ).fetchone()
    if room is None:
        raise CollaborationError(404, "room_not_found")
    grant = conn.execute(
        "SELECT * FROM room_artifact_grants WHERE room_grant_id = ? AND room_id = ?",
        (grant_ref, room_id),
    ).fetchone()
    event_seq = int(grant["event_seq"]) if grant is not None else -1

    # Membership interval enforcement: [joined_seq, left_seq)
    latest_member = conn.execute(
        "SELECT * FROM room_memberships WHERE room_id = ? AND participant_key = ? "
        "ORDER BY joined_seq DESC LIMIT 1",
        (room_id, principal.key),
    ).fetchone()

    if not principal.is_human:
        if room["status"] != "active" or latest_member is None or latest_member["left_seq"] is not None:
            raise CollaborationError(404, "room_not_found")
        if grant is None:
            raise CollaborationError(404, "room_artifact_not_found")
        if event_seq < int(latest_member["joined_seq"]):
            raise CollaborationError(403, "room_artifact_forbidden")
    else:
        if room["status"] == "dissolved":
            raise CollaborationError(403, "room_artifact_forbidden")
        if grant is None:
            raise CollaborationError(404, "room_artifact_not_found")
        if latest_member is not None:
            if latest_member["left_seq"] is None:
                if event_seq < int(latest_member["joined_seq"]):
                    raise CollaborationError(403, "room_artifact_forbidden")
            elif room["status"] == "archived":
                if not (int(latest_member["joined_seq"]) <= event_seq < int(latest_member["left_seq"])):
                    raise CollaborationError(403, "room_artifact_forbidden")
            else:
                # Explicitly removed from an active room: no longer entitled to download.
                raise CollaborationError(403, "room_artifact_forbidden")

    return dict(grant)


def resolve_grant_file(engine: Any, grant: dict[str, Any]) -> dict[str, Any]:
    """Re-resolve backing material file from stored grant scope; never trusts client paths."""
    try:
        scope = json.loads(str(grant.get("source_scope") or "{}"))
    except (ValueError, TypeError) as exc:
        raise CollaborationError(404, "room_artifact_unavailable") from exc
    kind = str(scope.get("kind") or "")
    profile = str(scope.get("profile") or "")
    session = str(scope.get("session") or "")
    character = str(scope.get("character") or "")
    handle = str(grant.get("source_resource_id") or "")
    if kind not in {"generated", "attachment"} or not profile or not session or not handle:
        raise CollaborationError(404, "room_artifact_unavailable")
    item, path = _resolve_existing_handle(
        engine,
        profile=profile,
        session=session,
        character=character,
        handle=handle,
        kind=kind,
    )
    name = str(scope.get("name") or _sanitize_name(item, path))
    media_type = str(scope.get("mime_type") or item.get("mime_type") or mimetypes.guess_type(path.name)[0] or "application/octet-stream")
    return {
        "grant_ref": str(grant["room_grant_id"]),
        "handle": handle,
        "kind": kind,
        "item": item,
        "path": path,
        "file_name": name,
        "media_type": media_type,
    }
