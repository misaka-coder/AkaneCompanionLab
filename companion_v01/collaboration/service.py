"""Transactional room management and the passive, epoch-scoped model inbox."""
from __future__ import annotations

from dataclasses import asdict
import base64
import binascii
import hashlib
import hmac
import json
import re
from pathlib import Path
import secrets
import time
from uuid import uuid4

from companion_v01.channels.protocol import ClientMode
from companion_v01.conversation.targets import is_service_domain
from companion_v01.store.collaboration import (
    CollaborationStore,
    ROOM_ACTIVE_MEMBERSHIP_EXISTS_SQL,
    ROOM_EVENTS_SQL,
    ROOM_INBOX_SQL,
    ROOM_WAKES_SQL,
)

from .artifacts import (
    authorize_and_load_grant,
    insert_artifact_grants,
    prepare_artifact_grants,
    resolve_grant_file,
)
from .models import (
    MAX_JS_INT, CollaborationError, Participant, Principal, RoomDelta,
    canonical_json, integer, limit_value, participant_key, participant_kind, refs, text,
)
from .p2p_index import P2PIndex
from .participants import ParticipantDirectory
from .routing import ToolPostOrigin
from .wakes import (
    RoomWakeDispatcher,
    WAKE_ORDERS,
    cancel_wakes_for_membership,
    cancel_wakes_for_room,
    insert_room_wakes,
    note_membership_posted,
    upsert_space_binding,
)


def _ref(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def _epoch_ms() -> int:
    return time.time_ns() // 1_000_000


def _event_payload(row):
    data = json.loads(row["payload_json"])
    artifacts = data.pop("artifacts", [])
    return {
        "seq": row["seq"], "event_id": row["event_id"], "kind": row["kind"],
        "created_at": row["created_at"], "sender_ref": row["sender_ref"],
        "sender_label": row["sender_label_at_send"], "subject_membership_id": row["subject_membership_id"],
        "body": row["body"], "mentions": data.pop("mentions", []), "artifacts": artifacts,
        "reply_to_seq": row["caused_by_seq"], "data": data,
    }


def _visible_events(conn, room_id, rows, joined_seq):
    """Enrich one page, not each row. Quoting cannot widen the viewer's interval."""
    events = [_event_payload(row) for row in rows]
    refs = {e['reply_to_seq'] for e in events if e['reply_to_seq'] and e['reply_to_seq'] >= joined_seq}
    quotes = {}
    if refs:
        slots = ','.join('?' for _ in refs)
        for seq, sender, body in conn.execute(
            f"SELECT seq,sender_label_at_send,substr(body,1,121) FROM room_messages "
            f"WHERE room_id=? AND seq IN ({slots}) AND kind='message'", (room_id, *refs),
        ):
            quotes[seq] = {'seq': seq, 'sender': sender, 'excerpt': body[:120] + ('…' if len(body) > 120 else '')}
    ids = {mid for e in events for mid in (*e['mentions'], *e['data'].get('membership_ids', []))}
    names = {}
    if ids:
        # Chunk page-sized unions to stay below SQLite's host parameter limit.
        ordered = sorted(ids)
        for start in range(0, len(ordered), 400):
            part = ordered[start:start + 400]
            slots = ','.join('?' for _ in part)
            names.update(conn.execute(f'SELECT membership_id,display_name FROM room_memberships '
                                      f'WHERE room_id=? AND membership_id IN ({slots})', (room_id, *part)))
    for event in events:
        if event['reply_to_seq'] in quotes:
            event['reply_preview'] = quotes[event['reply_to_seq']]
        for key, mids in (('mention_labels', event['mentions']), ('target_labels', event['data'].get('membership_ids', []))):
            if mids:
                event[key] = [names[mid] for mid in mids if mid in names]
    return events


class CollaborationService:
    def __init__(self, db_path: Path, *, bot_id: str, engine=None, store: CollaborationStore | None = None,
                 reference_resolver=None) -> None:
        self.bot_id = bot_id
        self.engine = engine
        self.store = store if store is not None else CollaborationStore(db_path)
        self.directory = ParticipantDirectory(engine)
        self._resolve_reference = reference_resolver
        self.p2p = P2PIndex(db_path, bot_id=bot_id, reference_resolver=reference_resolver)
        self.wakes = RoomWakeDispatcher(self)
        self._cursor_key = secrets.token_bytes(32)

    def bind_runtime(self, **kwargs) -> None:
        self.wakes.bind_runtime(**kwargs)

    def _check_principal(self, principal: Principal) -> None:
        if principal.bot_id != self.bot_id or principal.profile_user_id != "master":
            raise CollaborationError(403, "desktop_owner_required")
        text(principal.session_id, name="session_id", max_bytes=512)
        text(principal.character_pack_id, name="character_pack_id", max_bytes=512)
        if is_service_domain(principal.character_pack_id):
            raise CollaborationError(403, "collaboration_character_required")
        participant_kind(principal.participant_ref)

    def desktop_principal(self, scope) -> Principal:
        """The Bot desktop/admin credential was already checked by the ingress."""
        principal = Principal(self.bot_id, scope.profile, scope.session, scope.character, "human")
        self._check_principal(principal)
        return principal

    def _principal_from_desktop_reference(
        self,
        *,
        reference: str | None,
        agent_session: object | None,
        fallback_profile: str = "",
        fallback_session: str = "",
        fallback_character: str = "",
    ) -> Principal | None:
        if self._resolve_reference is None or not isinstance(reference, str) or not reference:
            return None
        origin = self._resolve_reference(reference)
        if not origin or origin.get("channel") != "desktop_pet":
            return None
        origin_profile = str(origin.get("profile") or "")
        origin_session = str(origin.get("session") or "")
        origin_character = str(origin.get("character") or "")
        if agent_session is not None:
            if getattr(agent_session, "activity_kind", ""):
                return None
            parent_profile = str(getattr(agent_session, "parent_profile_user_id", "") or "")
            parent_session = str(getattr(agent_session, "parent_session_id", "") or "")
            parent_character = str(getattr(agent_session, "parent_character_pack_id", "") or "")
            if (origin_profile, origin_session, origin_character) != (parent_profile, parent_session, parent_character):
                return None
            principal = Principal(self.bot_id, parent_profile, parent_session, parent_character,
                                  str(getattr(agent_session, "agent_id", "") or ""))
        else:
            # A role ingress carries the owner-private authorization marker.
            # When owner_private_shared=True, MemCore identity uses the shared alias,
            # while the host-signed desktop reference retains the physical desktop audience.
            if origin.get("owner_private") != "true":
                return None
            if fallback_character and origin_character != fallback_character:
                return None
            principal = Principal(self.bot_id, origin_profile, origin_session, origin_character, "parent_model")
        try:
            self._check_principal(principal)
        except CollaborationError:
            return None
        return principal

    def principal_for_turn(self, turn) -> Principal | None:
        # Never trust canonical memory coordinates alone: shared QQ/desktop may have
        # the same profile and session in MemCore, but not the same physical audience.
        if (self._resolve_reference is None or turn.request.client_context.effective_mode != ClientMode.DESKTOP_PET
                or turn.persistence.speculative_voice_candidate):
            return None
        if turn.agent_session is not None:
            return self._principal_from_desktop_reference(
                reference=turn.agent_session.conversation_ref,
                agent_session=turn.agent_session,
            )
        return self._principal_from_desktop_reference(
            reference=turn.request.payload.get("_memory_desktop_ref"),
            agent_session=None,
            fallback_profile=turn.identity.profile_user_id,
            fallback_session=turn.identity.session_id,
            fallback_character=turn.identity.character_pack_id,
        )

    def principal_for_tool_context(self, context) -> Principal | None:
        """Resolve trusted physical desktop Principal from ToolExecutionContext; fail-closed on QQ."""
        if str(getattr(context, "client_mode", "") or "") != ClientMode.DESKTOP_PET.value:
            return None
        agent_session = getattr(context, "agent_session", None)
        if agent_session is not None:
            return self._principal_from_desktop_reference(
                reference=getattr(agent_session, "conversation_ref", ""),
                agent_session=agent_session,
            )
        req_ctx = getattr(context, "request_context", None) or {}
        if req_ctx.get("_memory_qq_ref") or req_ctx.get("qq_delivery_context"):
            return None
        return self._principal_from_desktop_reference(
            reference=req_ctx.get("_memory_desktop_ref"),
            agent_session=None,
            fallback_profile=str(getattr(context, "profile_user_id", "") or ""),
            fallback_session=str(getattr(context, "session_id", "") or ""),
            fallback_character=str(getattr(context, "character_pack_id", "") or ""),
        )

    def principal_for_request(self, request, *, client_mode: str = "") -> Principal | None:
        """Resolve trusted physical desktop Principal at turn start (before tool exposure freezes)."""
        effective_mode = client_mode or str(getattr(getattr(request, "client_context", None), "effective_mode", "") or "")
        if hasattr(effective_mode, "value"):
            effective_mode = str(effective_mode.value)
        if effective_mode != ClientMode.DESKTOP_PET.value:
            return None
        agent_config = getattr(request, "agent_config", None)
        if agent_config is not None:
            scope = getattr(agent_config, "scope", None)
            if scope is None:
                return None
            return self._principal_from_desktop_reference(
                reference=getattr(scope, "conversation_ref", ""),
                agent_session=scope,
            )
        payload = getattr(request, "payload", None) or {}
        if payload.get("_memory_qq_ref") or payload.get("qq_delivery_context"):
            return None
        return self._principal_from_desktop_reference(
            reference=payload.get("_memory_desktop_ref"),
            agent_session=None,
            fallback_character=str(getattr(request, "character_pack_id", "") or ""),
        )

    def has_active_membership(self, principal: Principal) -> bool:
        """One narrow indexed EXISTS probe to drive turn-start native exposure of tool:agent_room."""
        try:
            self._check_principal(principal)
        except CollaborationError:
            return False
        if principal.is_human:
            return False
        with self.store.read() as conn:
            row = conn.execute(ROOM_ACTIVE_MEMBERSHIP_EXISTS_SQL, (principal.key, principal.space_key)).fetchone()
            return row is not None

    def should_auto_expose_room_tool(self, request, *, client_mode: str = "") -> bool:
        """True at turn start when the desktop session was woken by a room or belongs to an active room."""
        principal = self.principal_for_request(request, client_mode=client_mode)
        if principal is None:
            return False
        payload = getattr(request, "payload", None) or {}
        if isinstance(payload.get("_room_wake"), dict) and payload["_room_wake"].get("room_id"):
            return True
        try:
            return self.has_active_membership(principal)
        except Exception:
            return False

    def _cursor(self, principal: Principal, kind: str, *parts) -> str:
        payload = canonical_json([principal.key, kind, *parts]).encode("ascii")
        signature = hmac.digest(self._cursor_key, payload, "sha256")
        return base64.urlsafe_b64encode(signature + payload).decode("ascii").rstrip("=")

    def _open_cursor(self, principal: Principal, kind: str, cursor: str, *, fields: int) -> list:
        try:
            cursor = text(cursor, name="cursor", max_bytes=2048)
            raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            signature, payload = raw[:32], raw[32:]
            if not hmac.compare_digest(signature, hmac.digest(self._cursor_key, payload, "sha256")):
                raise ValueError
            decoded = json.loads(payload)
            if len(decoded) != fields + 2 or decoded[:2] != [principal.key, kind]:
                raise ValueError
            return decoded[2:]
        except (ValueError, TypeError, binascii.Error) as exc:
            raise CollaborationError(422, "invalid_cursor") from exc

    def _participant(self, conn, principal: Principal, ref: str) -> Participant:
        participant = self.directory.get(conn, principal, ref)
        if participant is None:
            raise CollaborationError(404, "participant_not_found")
        return participant

    def list_participants(self, principal: Principal, *, cursor=None, limit=50, include_archived=False) -> dict:
        self._check_principal(principal)
        limit = limit_value(limit)
        members = []
        after = "subagent_"
        if cursor is None:
            members.append(asdict(self.directory.role(principal)))
        else:
            archived_setting, after = self._open_cursor(principal, "participants", cursor, fields=2)
            if archived_setting != include_archived:
                raise CollaborationError(422, "invalid_cursor")
        # Deleted heads may leave holes; bound even a page of all-deleted entries.
        with self.store.read() as conn:
            for _ in range(limit):
                if len(members) >= limit:
                    break
                candidate = self.directory.next_working_ref(conn, principal, after)
                if candidate is None:
                    break
                after = candidate
                member = self.directory.get(conn, principal, candidate)
                if member is not None and (include_archived or not member.archived):
                    members.append(asdict(member))
            has_more = self.directory.next_working_ref(conn, principal, after) is not None
        return {"ok": True, "participants": members,
                "next_cursor": self._cursor(principal, "participants", include_archived, after) if has_more else None}

    def _room(self, conn, principal: Principal, room_id: str):
        text(room_id, name="room_id", max_bytes=96)
        room = conn.execute("SELECT * FROM rooms WHERE room_id=? AND space_key=?",
                            (room_id, principal.space_key)).fetchone()
        if room is None:
            raise CollaborationError(404, "room_not_found")
        membership = self._active_member(conn, room_id, principal.key)
        if not (principal.is_human or membership):
            raise CollaborationError(404, "room_not_found")
        return room, membership

    def resolve_tool_room(self, principal: Principal, reference: str, *, request_id: str = "") -> str:
        """Normalize a space-local model alias without granting membership or management."""
        self._check_principal(principal)
        match = re.fullmatch(r"room([1-9][0-9]{0,15})", reference)
        if not match:
            return reference  # legacy long IDs still go through the original operation's ACL
        with self.store.read() as conn:
            row = conn.execute("SELECT room_id FROM room_aliases WHERE space_key=? AND short_number=?",
                               (principal.space_key, int(match[1]))).fetchone()
            if not row:
                raise CollaborationError(404, "room_not_found")
            room_id = row[0]
            # A closing/removal operation can retire its own membership. Preserve
            # that principal's exact idempotent retry, never another caller's.
            if request_id and conn.execute(
                "SELECT 1 FROM room_mutation_receipts WHERE space_key=? AND principal_key=? AND request_id=? AND room_id=?",
                (principal.space_key, principal.key, request_id, room_id),
            ).fetchone():
                return room_id
            self._room(conn, principal, room_id)
        return room_id

    def short_refs_for_receipt(self, principal: Principal, room_ids: list[str]) -> dict[str, str]:
        """Project *already authorized* tool results (including a just-closed room)."""
        if not room_ids:
            return {}
        marks = ','.join('?' for _ in room_ids)
        with self.store.read() as conn:
            return {row[0]: f"room{row[1]}" for row in conn.execute(
                f"SELECT room_id, short_number FROM room_aliases WHERE space_key=? AND room_id IN ({marks})",
                (principal.space_key, *room_ids))}

    @staticmethod
    def _active_member(conn, room_id: str, key: str):
        return conn.execute("SELECT * FROM room_memberships WHERE room_id=? AND participant_key=? AND left_seq IS NULL",
                            (room_id, key)).fetchone()

    def _room_payload(self, principal: Principal, room, membership) -> dict:
        permissions = ["read"]
        if room["status"] == "active":
            permissions.append("post")
            if principal.is_human or (membership and membership["role"] in ("owner", "moderator")):
                permissions.extend(("set_announcement", "invite", "remove", "archive", "dissolve", "wake"))
        result = {key: room[key] for key in (
            "room_id", "owner_ref", "title", "announcement", "status", "revision", "last_seq", "close_seq",
            "member_count", "created_at", "updated_at",
        )}
        return {**result, "my_membership_id": membership["membership_id"] if membership else None,
                "permissions": permissions}

    def list_rooms(self, principal: Principal, *, cursor=None, limit=50, include_archived=False) -> dict:
        self._check_principal(principal)
        limit = limit_value(limit)
        query = "SELECT r.* FROM rooms AS r"
        where = ["r.space_key=?"]
        arguments = [principal.space_key]
        if not principal.is_human:
            query += " JOIN room_memberships AS m ON m.room_id=r.room_id AND m.left_seq IS NULL"
            where.append("m.participant_key=?")
            arguments.append(principal.key)
        if not include_archived or not principal.is_human:
            where.append("r.status='active'")
        if cursor is not None:
            archived_setting, updated_at, room_id = self._open_cursor(principal, "rooms", cursor, fields=3)
            if archived_setting != include_archived:
                raise CollaborationError(422, "invalid_cursor")
            where.append("(r.updated_at, r.room_id) < (?, ?)")
            arguments.extend((updated_at, room_id))
        with self.store.read() as conn:
            rows = conn.execute(query + " WHERE " + " AND ".join(where) +
                                " ORDER BY r.updated_at DESC, r.room_id DESC LIMIT ?", (*arguments, limit + 1)).fetchall()
            result = [self._room_payload(principal, row, self._active_member(conn, row["room_id"], principal.key))
                      for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            last = rows[limit - 1]
            next_cursor = self._cursor(principal, "rooms", include_archived, last["updated_at"], last["room_id"])
        return {"ok": True, "rooms": result, "next_cursor": next_cursor}

    def get_room(self, principal: Principal, room_id: str) -> dict:
        self._check_principal(principal)
        with self.store.read() as conn:
            room, membership = self._room(conn, principal, room_id)
            members = []
            for row in conn.execute("SELECT * FROM room_memberships WHERE room_id=? AND left_seq IS NULL "
                                    "ORDER BY joined_seq, membership_id", (room_id,)):
                current = self.directory.get(conn, principal, row["participant_ref"])
                if current is None:
                    ref = row["participant_ref"]
                    current = Participant(ref, participant_kind(ref), row["display_name"], status="unavailable")
                members.append({**asdict(current), **{key: row[key] for key in (
                    "membership_id", "role", "joined_seq", "left_seq",
                )}})
            return {"ok": True, "room": self._room_payload(principal, room, membership), "members": members}

    def _mutation(self, principal, request_id, action, inputs, execute) -> dict:
        self._check_principal(principal)
        text(request_id, name="request_id", max_bytes=192)
        fingerprint = hashlib.sha256(canonical_json([action, inputs]).encode("ascii")).hexdigest()
        key = (principal.space_key, principal.key, request_id)
        should_nudge = False
        with self.store.write() as conn:
            prior = conn.execute("SELECT fingerprint, response_min FROM room_mutation_receipts "
                                 "WHERE space_key=? AND principal_key=? AND request_id=?", key).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise CollaborationError(409, "request_id_conflict")
                return {**json.loads(prior["response_min"]), "duplicate": True}
            actor = self._participant(conn, principal, principal.participant_ref)
            now = _epoch_ms()
            upsert_space_binding(conn, principal, now)
            outcome = execute(conn, actor, now)
            if len(outcome) == 6:
                room_id, seq, event_id, revision, wakes, extra = outcome
            else:
                room_id, seq, event_id, revision, wakes = outcome
                extra = None
            result = {"ok": True, "status": "committed", "room_id": room_id, "seq": seq,
                      "event_id": event_id, "revision": revision, "duplicate": False, "wakes": wakes}
            if extra:
                result.update(extra)
            conn.execute("INSERT INTO room_mutation_receipts "
                         "(space_key, principal_key, request_id, fingerprint, room_id, event_seq, response_min) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", (*key, fingerprint, room_id, seq, canonical_json(result)))
            should_nudge = any(isinstance(item, dict) and item.get("status") == "pending" for item in wakes)
        if should_nudge:
            self.wakes.nudge()
        return result

    def _managed(self, conn, principal, room_id, revision):
        room, membership = self._room(conn, principal, room_id)
        if not principal.is_human and membership["role"] not in ("owner", "moderator"):
            raise CollaborationError(403, "room_management_forbidden")
        if room["status"] != "active":
            raise CollaborationError(409, "room_closed")
        if room["revision"] != revision:
            raise CollaborationError(409, "room_revision_conflict")
        return room

    @staticmethod
    def _advance(conn, room, seq, now, *, member_change=0, announcement=None, close=None) -> int:
        revision = room["revision"] + 1
        if seq > MAX_JS_INT or revision > MAX_JS_INT:
            raise CollaborationError(409, "room_sequence_exhausted")
        conn.execute("UPDATE rooms SET last_seq=?, revision=?, updated_at=?, member_count=?, "
                     "announcement=?, status=?, close_seq=? WHERE room_id=?", (
                         seq, revision, max(now, room["updated_at"]),
                         0 if close else room["member_count"] + member_change,
                         room["announcement"] if announcement is None else announcement,
                         close or "active", seq if close else None, room["room_id"],
                     ))
        return revision

    @staticmethod
    def _append(conn, principal, actor, room_id, seq, kind, now, *, subject=None, body="", data=None, reply=None):
        event_id = _ref("rmsg")
        conn.execute("INSERT INTO room_messages (room_id, seq, event_id, kind, sender_key, sender_ref, "
                     "sender_label_at_send, subject_membership_id, body, payload_json, caused_by_seq, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                         room_id, seq, event_id, kind, principal.key, actor.participant_ref, actor.display_name,
                         subject, body, canonical_json(data or {}), reply, now,
                     ))
        return event_id

    @staticmethod
    def _join(conn, principal, participant, room_id, seq, now, *, role="member"):
        membership_id = _ref("rmember")
        key = participant_key(principal.space_key, participant.participant_ref)
        conn.execute("INSERT INTO room_memberships (membership_id, room_id, participant_key, participant_ref, "
                     "display_name, role, joined_seq, last_delivered_seq, joined_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                         membership_id, room_id, key, participant.participant_ref, participant.display_name,
                         role, seq, seq - 1, now,
                     ))
        return membership_id

    def _invite(self, conn, principal, actor, room_id, title, references, start_seq, now):
        seq, event_id = start_seq, ""
        for ref in references:
            target = self._participant(conn, principal, ref)
            if self._active_member(conn, room_id, participant_key(principal.space_key, ref)):
                raise CollaborationError(409, "room_member_already_active")
            seq += 1
            membership = self._join(conn, principal, target, room_id, seq, now)
            event_id = self._append(conn, principal, actor, room_id, seq, "member_joined", now, subject=membership,
                                    data={"participant_ref": ref, "display_name": target.display_name, "title": title})
        return seq, event_id

    def create_room(self, principal: Principal, *, request_id: str, title: str, announcement="", participants=()) -> dict:
        title = text(title, name="title", max_bytes=512).strip()
        announcement = text(announcement, name="announcement", max_bytes=4096, required=False)
        references = refs(participants, name="participants")

        def execute(conn, actor, now):
            room_id = _ref("room")
            conn.execute("INSERT INTO rooms (room_id, space_key, owner_participant_key, owner_ref, title, announcement, "
                         "status, last_seq, member_count, created_at, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, 'active', 1, ?, ?, ?)", (
                             room_id, principal.space_key, principal.key, actor.participant_ref,
                             title, announcement, 1 + len(references), now, now,
                         ))
            membership = self._join(conn, principal, actor, room_id, 1, now, role="owner")
            first = self._append(conn, principal, actor, room_id, 1, "room_created", now, subject=membership,
                                 data={"title": title, "announcement": announcement})
            seq, event_id = self._invite(conn, principal, actor, room_id, title, references, 1, now)
            conn.execute("UPDATE rooms SET last_seq=? WHERE room_id=?", (seq, room_id))
            return room_id, seq, event_id or first, 1, []

        return self._mutation(principal, request_id, "create", (title, announcement, references), execute)

    def set_announcement(self, principal: Principal, room_id: str, *, request_id: str,
                         expected_revision: int, announcement: str) -> dict:
        new = text(announcement, name="announcement", max_bytes=4096, required=False)
        expected = integer(expected_revision, name="expected_revision", minimum=1)

        def execute(conn, actor, now):
            room = self._managed(conn, principal, room_id, expected)
            seq = room["last_seq"] + 1
            revision = self._advance(conn, room, seq, now, announcement=new)
            event_id = self._append(conn, principal, actor, room_id, seq, "announcement_changed", now, body=new)
            return room_id, seq, event_id, revision, []

        return self._mutation(principal, request_id, "set_announcement", (room_id, expected, new), execute)

    def invite_members(self, principal: Principal, room_id: str, *, request_id: str,
                       expected_revision: int, participants) -> dict:
        references = refs(participants, name="participants", required=True)
        expected = integer(expected_revision, name="expected_revision", minimum=1)

        def execute(conn, actor, now):
            room = self._managed(conn, principal, room_id, expected)
            revision = self._advance(conn, room, room["last_seq"] + len(references), now, member_change=len(references))
            seq, event_id = self._invite(conn, principal, actor, room_id, room["title"], references, room["last_seq"], now)
            return room_id, seq, event_id, revision, []

        return self._mutation(principal, request_id, "invite", (room_id, expected, references), execute)

    @staticmethod
    def _cancel_wakes(conn, room_id, now, membership_id=None):
        if membership_id is not None:
            cancel_wakes_for_membership(
                conn,
                room_id=room_id,
                membership_id=membership_id,
                reason="room_membership_closed",
                now_ms=now,
            )
        else:
            cancel_wakes_for_room(
                conn,
                room_id=room_id,
                reason="room_closed",
                now_ms=now,
            )

    def remove_member(self, principal: Principal, room_id: str, membership_id: str, *, request_id: str,
                      expected_revision: int) -> dict:
        expected = integer(expected_revision, name="expected_revision", minimum=1)
        text(membership_id, name="membership_id", max_bytes=96)

        def execute(conn, actor, now):
            room = self._managed(conn, principal, room_id, expected)
            member = conn.execute("SELECT * FROM room_memberships WHERE room_id=? AND membership_id=? AND left_seq IS NULL",
                                  (room_id, membership_id)).fetchone()
            if member is None:
                raise CollaborationError(404, "room_member_not_found")
            if member["role"] == "owner":
                raise CollaborationError(409, "cannot_remove_room_owner")
            seq = room["last_seq"] + 1
            revision = self._advance(conn, room, seq, now, member_change=-1)
            conn.execute("UPDATE room_memberships SET left_seq=?, left_at=? WHERE membership_id=?", (seq, now, membership_id))
            self._cancel_wakes(conn, room_id, now, membership_id)
            event_id = self._append(conn, principal, actor, room_id, seq, "member_left", now, subject=membership_id,
                                    data={"participant_ref": member["participant_ref"], "display_name": member["display_name"],
                                          "title": room["title"]})
            return room_id, seq, event_id, revision, []

        return self._mutation(principal, request_id, "remove", (room_id, membership_id, expected), execute)

    def _close(self, principal, room_id, *, request_id, expected_revision, status):
        expected = integer(expected_revision, name="expected_revision", minimum=1)

        def execute(conn, actor, now):
            room = self._managed(conn, principal, room_id, expected)
            seq = room["last_seq"] + 1
            revision = self._advance(conn, room, seq, now, close=status)
            conn.execute("UPDATE room_memberships SET left_seq=?, left_at=? WHERE room_id=? AND left_seq IS NULL",
                         (seq, now, room_id))
            self._cancel_wakes(conn, room_id, now)
            event_id = self._append(conn, principal, actor, room_id, seq, status, now, data={"title": room["title"]})
            return room_id, seq, event_id, revision, []

        return self._mutation(principal, request_id, status, (room_id, expected), execute)

    def archive_room(self, principal: Principal, room_id: str, *, request_id: str, expected_revision: int) -> dict:
        return self._close(principal, room_id, request_id=request_id, expected_revision=expected_revision, status="archived")

    def dissolve_room(self, principal: Principal, room_id: str, *, request_id: str, expected_revision: int) -> dict:
        return self._close(principal, room_id, request_id=request_id, expected_revision=expected_revision, status="dissolved")

    def post_message(self, principal: Principal, room_id: str, *, request_id: str, body: str, mentions=(),
                     wake_policy: str | None = None, reply_to_seq: int | None = None, artifact_handles=(), conversation_ref: str = "",
                     tool_origin: ToolPostOrigin | None = None) -> dict:
        self._check_principal(principal)
        body = text(body, name="body", max_bytes=12000)
        mentions = refs(mentions, name="mentions")
        default_policy = "all" if principal.is_human else "sync"
        policy = default_policy if wake_policy is None else wake_policy
        if policy not in ("sync", "all"):
            raise CollaborationError(422, "invalid_wake_policy")
        if reply_to_seq is not None:
            integer(reply_to_seq, name="reply_to_seq", minimum=1)
        prepared_grants = prepare_artifact_grants(
            self.engine,
            principal,
            artifact_handles,
            conversation_ref=conversation_ref,
        )
        handle_fingerprint = tuple(item["source_resource_id"] for item in prepared_grants)

        def execute(conn, actor, now):
            room, membership = self._room(conn, principal, room_id)
            if room["status"] != "active":
                raise CollaborationError(409, "room_closed")
            posted_intent = (tool_origin.posted_intent(conn, principal=principal, room_id=room_id,
                             membership_id=membership["membership_id"] if membership else "") if tool_origin else None)
            if reply_to_seq is not None:
                lower = 0 if principal.is_human else membership["joined_seq"] - 1
                if not conn.execute("SELECT 1 FROM room_messages WHERE room_id=? AND seq=? AND seq>? AND kind='message'",
                                    (room_id, reply_to_seq, lower)).fetchone():
                    raise CollaborationError(404, "room_reply_target_not_found")
            wake_specs = []
            if policy == "all" and not mentions:
                # Select the audience in the same transaction as the message, not from
                # a client's possibly stale member list. This is not a synthetic @.
                peers = conn.execute(
                    "SELECT membership_id FROM room_memberships WHERE room_id=? AND left_seq IS NULL "
                    "AND participant_ref!='human' AND participant_key!=? ORDER BY joined_seq, membership_id",
                    (room_id, principal.key),
                )
                wake_specs.extend({"membership_id": row[0], "status": "pending"} for row in peers)
            for target_id in mentions:
                target = conn.execute("SELECT participant_key, participant_ref FROM room_memberships "
                                      "WHERE room_id=? AND membership_id=? AND left_seq IS NULL",
                                      (room_id, target_id)).fetchone()
                if not target:
                    raise CollaborationError(404, "room_member_not_found")
                if target["participant_key"] == principal.key:
                    wake_specs.append({"membership_id": target_id, "status": "skipped_self", "reason": "self_mention"})
                elif target["participant_ref"] == "human":
                    wake_specs.append({"membership_id": target_id, "status": "not_requested", "reason": "human_not_model"})
                else:
                    wake_specs.append({"membership_id": target_id, "status": "pending", "reason": ""})
            seq = room["last_seq"] + 1
            revision = self._advance(conn, room, seq, now)
            artifact_summaries = [dict(item["summary"]) for item in prepared_grants]
            payload_data = {"mentions": list(mentions), "wake_policy": policy}
            if artifact_summaries:
                payload_data["artifacts"] = artifact_summaries
            event_id = self._append(conn, principal, actor, room_id, seq, "message", now, body=body,
                                    data=payload_data, reply=reply_to_seq)
            if prepared_grants:
                insert_artifact_grants(conn, room_id=room_id, event_seq=seq, grants=prepared_grants)
            wakes = insert_room_wakes(
                conn,
                room_id=room_id,
                event_seq=seq,
                entries=wake_specs,
                order_mode="parallel",
                now_ms=now,
            )
            if tool_origin is None and membership is not None:
                note_membership_posted(conn, room_id=room_id, membership_id=membership["membership_id"], now_ms=now)
            if posted_intent:
                # Includes the narrow race with dispatcher admission writeback;
                # never marks another queued wake for the same room or membership.
                conn.execute("UPDATE room_wakes SET posted=1, updated_at=? WHERE intent_id=?", (now, posted_intent))
            extra = {"artifacts": artifact_summaries} if artifact_summaries else None
            return room_id, seq, event_id, revision, wakes, extra

        fingerprint_inputs = (
            (room_id, body, mentions, reply_to_seq, handle_fingerprint)
            if handle_fingerprint
            else (room_id, body, mentions, reply_to_seq)
        )
        # Keep default requests replayable across the upgrade, even if an old
        # human post originally committed without wakes. Never fan out on replay.
        if policy != default_policy and not mentions:
            fingerprint_inputs += (f"wake_policy:{policy}",)
        return self._mutation(principal, request_id, "post", fingerprint_inputs, execute)

    def wake_members(
        self,
        principal: Principal,
        room_id: str,
        *,
        request_id: str,
        membership_ids,
        order: str = "parallel",
        body: str = "",
    ) -> dict:
        self._check_principal(principal)
        order_mode = str(order or "parallel").strip().lower()
        if order_mode not in WAKE_ORDERS:
            raise CollaborationError(422, "invalid_wake_order")
        targets = refs(membership_ids, name="membership_ids", required=True)
        note = text(body, name="body", max_bytes=12000, required=False)

        def execute(conn, actor, now):
            room, membership = self._room(conn, principal, room_id)
            if not principal.is_human and (membership is None or membership["role"] not in ("owner", "moderator")):
                raise CollaborationError(403, "room_management_forbidden")
            if room["status"] != "active":
                raise CollaborationError(409, "room_closed")
            wake_specs = []
            for target_id in targets:
                target = conn.execute(
                    "SELECT participant_key, participant_ref FROM room_memberships "
                    "WHERE room_id=? AND membership_id=? AND left_seq IS NULL",
                    (room_id, target_id),
                ).fetchone()
                if not target:
                    raise CollaborationError(404, "room_member_not_found")
                if target["participant_key"] == principal.key:
                    wake_specs.append({"membership_id": target_id, "status": "skipped_self", "reason": "self_mention"})
                elif target["participant_ref"] == "human":
                    wake_specs.append({"membership_id": target_id, "status": "not_requested", "reason": "human_not_model"})
                else:
                    wake_specs.append({"membership_id": target_id, "status": "pending", "reason": ""})
            seq = room["last_seq"] + 1
            revision = self._advance(conn, room, seq, now)
            event_id = self._append(
                conn,
                principal,
                actor,
                room_id,
                seq,
                "speak_requested",
                now,
                body=note,
                data={"order": order_mode, "membership_ids": list(targets)},
            )
            wakes = insert_room_wakes(
                conn,
                room_id=room_id,
                event_seq=seq,
                entries=wake_specs,
                order_mode=order_mode,
                now_ms=now,
            )
            return room_id, seq, event_id, revision, wakes

        return self._mutation(principal, request_id, "wake", (room_id, targets, order_mode, note), execute)

    def list_wakes(self, principal: Principal, room_id: str, *, after_seq: int | None = None, limit: int = 50) -> dict:
        self._check_principal(principal)
        limit = limit_value(limit)
        if after_seq is not None:
            integer(after_seq, name="after_seq")
        with self.store.read() as conn:
            room, membership = self._room(conn, principal, room_id)
            lower = max(after_seq or 0, 0 if principal.is_human else membership["joined_seq"] - 1)
            rows = conn.execute(ROOM_WAKES_SQL, (room_id, lower, limit)).fetchall()
        wakes = [
            {
                "wake_id": str(row["wake_id"]),
                "event_seq": int(row["event_seq"]),
                "membership_id": str(row["membership_id"]),
                "participant_ref": str(row["participant_ref"]),
                "display_name": str(row["display_name"]),
                "state": str(row["state"]),
                "depends_on_wake_id": row["depends_on_wake_id"],
                "reason": str(row["reason"] or ""),
                "updated_at": int(row["updated_at"] or 0),
            }
            for row in rows
        ]
        return {"ok": True, "room_id": room_id, "wakes": wakes}

    def resolve_artifact_grant(self, principal: Principal, room_id: str, grant_ref: str) -> dict:
        self._check_principal(principal)
        text(room_id, name="room_id", max_bytes=96)
        with self.store.read() as conn:
            grant = authorize_and_load_grant(conn, principal=principal, room_id=room_id, grant_ref=grant_ref)
        return resolve_grant_file(self.engine, grant)

    def read_messages(self, principal: Principal, room_id: str, *, cursor=None, after_seq=None, limit=50) -> dict:
        self._check_principal(principal)
        limit = limit_value(limit)
        if cursor is not None and after_seq is not None:
            raise CollaborationError(422, "conflicting_message_selectors")
        bound_epoch, snapshot = None, None
        if cursor is not None:
            cursor_room, bound_epoch, after_seq, snapshot = self._open_cursor(principal, "messages", cursor, fields=4)
            if cursor_room != room_id:
                raise CollaborationError(422, "invalid_cursor")
        if after_seq is not None:
            integer(after_seq, name="after_seq")
        with self.store.read() as conn:
            room, membership = self._room(conn, principal, room_id)
            epoch = "desktop_owner" if principal.is_human else membership["membership_id"]
            if bound_epoch is not None and bound_epoch != epoch:
                raise CollaborationError(409, "room_membership_changed")
            upper = room["last_seq"] if snapshot is None else min(snapshot, room["last_seq"])
            lower = max(after_seq or 0, 0 if principal.is_human else membership["joined_seq"] - 1)
            rows = conn.execute(ROOM_EVENTS_SQL, (room_id, lower, upper, limit + 1)).fetchall()
            events = _visible_events(conn, room_id, rows[:limit], 0 if principal.is_human else membership['joined_seq'])
        next_after = int(events[-1]["seq"]) if events else min(lower, upper)
        has_more = len(rows) > limit
        return {"ok": True, "room_id": room_id, "events": events, "next_after_seq": next_after,
                "high_water_seq": upper, "has_more": has_more,
                "next_cursor": self._cursor(principal, "messages", room_id, epoch, next_after, upper) if has_more else None}

    def collect_room_deltas(self, principal: Principal, *, limit=24) -> list[RoomDelta]:
        self._check_principal(principal)
        if principal.is_human:
            return []
        remaining = limit_value(limit)
        deltas = []
        budget = 24000
        with self.store.read() as conn:
            inbox = conn.execute(ROOM_INBOX_SQL, {
                "participant": principal.key, "space": principal.space_key, "limit": remaining,
            }).fetchall()
            for row in inbox:
                old, upper = row["last_delivered_seq"], row["upper_seq"]
                terminal = bool(row["terminal"])
                lower = upper - 1 if terminal else old
                events = []
                rows = conn.execute(ROOM_EVENTS_SQL, (row["room_id"], lower, upper, min(remaining, 8)))
                for event in _visible_events(conn, row['room_id'], rows, row['joined_seq']):
                    if terminal and not (event["kind"] in ("archived", "dissolved") or
                                         (event["kind"] == "member_left" and
                                          event["subject_membership_id"] == row["membership_id"])):
                        break  # Fail closed on an inconsistent terminal marker.
                    size = len(json.dumps(event, ensure_ascii=False).encode("utf-8"))
                    if size > budget and (deltas or events):
                        break
                    events.append(event)
                    remaining -= 1
                    budget -= size
                if events:
                    deltas.append(RoomDelta(row["room_id"], row["membership_id"], old,
                                            events[-1]["seq"], terminal, tuple(events),
                                            f"room{row['short_number']}", row['title']))
                if remaining == 0 or budget <= 0:
                    break
        return deltas

    def ack_room_deltas(self, principal: Principal, deltas: list[RoomDelta]) -> int:
        self._check_principal(principal)
        if principal.is_human or not deltas:
            return 0
        count = 0
        with self.store.write() as conn:
            for delta in deltas:
                identity = (delta.room_id, delta.membership_id, principal.key)
                if delta.terminal:
                    receipt = conn.execute("UPDATE room_memberships SET close_ack=1 "
                                           "WHERE room_id=? AND membership_id=? AND participant_key=? "
                                           "AND left_seq=? AND close_ack=0", (*identity, delta.through_seq))
                else:
                    if delta.through_seq <= delta.previous_seq:
                        continue
                    receipt = conn.execute("UPDATE room_memberships SET last_delivered_seq=? "
                                           "WHERE room_id=? AND membership_id=? AND participant_key=? "
                                           "AND left_seq IS NULL AND last_delivered_seq=? "
                                           "AND ?>=joined_seq AND ? <= (SELECT last_seq FROM rooms WHERE room_id=?)",
                                           (delta.through_seq, *identity, delta.previous_seq,
                                            delta.through_seq, delta.through_seq, delta.room_id))
                count += receipt.rowcount
        return count
