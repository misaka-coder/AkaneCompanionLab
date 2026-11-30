"""Resolve exact participants in one physical desktop owner scope."""
from __future__ import annotations

import sqlite3

from .models import Participant, Principal, participant_kind


_CHILD = "json_extract(payload_json, '$.child_session_id')"
_SCOPE = "profile_user_id = ? AND session_id = ? AND character_pack_id = ? AND channel = 'desktop_pet'"
_SOURCE = "capability_source IN ('subagent', 'subagent_session')"

# The existing Jobs expression index seeks by scope, exact child ID and sequence.
# Fetch only roster metadata from the head, not a whole Job or any checkpoint JSON.
WORKING_PARTICIPANT_SQL = f"""
    SELECT capability_source, status, subagent_deleted_at, subagent_deleting,
           json_extract(payload_json, '$.label') AS label,
           json_extract(payload_json, '$.model') AS model
    FROM host_jobs WHERE {_SCOPE} AND {_CHILD} = ? AND {_SOURCE}
    ORDER BY sequence DESC LIMIT 1
"""
NEXT_WORKING_REF_SQL = f"""
    SELECT {_CHILD} AS participant_ref FROM host_jobs
    WHERE {_SCOPE} AND {_CHILD} > ? AND {_CHILD} < 'subagent`' AND {_SOURCE}
    ORDER BY {_CHILD} LIMIT 1
"""


def _scope(principal: Principal) -> tuple[str, str, str]:
    return principal.profile_user_id, principal.session_id, principal.character_pack_id


class ParticipantDirectory:
    def __init__(self, engine=None) -> None:
        self.engine = engine

    def role(self, principal: Principal) -> Participant:
        settings = getattr(self.engine, "settings", None)
        return Participant("parent_model", "parent_model", principal.character_pack_id,
                           status="unknown", model=str(getattr(settings, "chat_model_name", "") or ""))

    def get(self, conn: sqlite3.Connection, principal: Principal, ref: str) -> Participant | None:
        kind = participant_kind(ref)
        if kind == "human":
            return Participant(ref, kind, "我")
        if kind == "parent_model":
            return self.role(principal)
        scope = (*_scope(principal), ref)
        job = conn.execute(WORKING_PARTICIPANT_SQL, scope).fetchone()
        if not job or job["subagent_deleted_at"] or job["subagent_deleting"]:
            return None
        preference = conn.execute(
            "SELECT label, archived FROM agent_view_preferences "
            "WHERE profile=? AND session=? AND character=? AND channel='desktop_pet' AND agent=?", scope,
        ).fetchone()
        label = str((preference and preference["label"]) or job["label"] or ref)
        return Participant(ref, kind, label[:160],
                           "idle" if job["capability_source"] == "subagent_session" else job["status"],
                           str(job["model"] or "")[:160], bool(preference and preference["archived"]))

    def next_working_ref(self, conn: sqlite3.Connection, principal: Principal, after: str) -> str | None:
        # Repeated >ref index seeks skip previous heads' old runs without GROUP BY.
        row = conn.execute(NEXT_WORKING_REF_SQL, (*_scope(principal), after)).fetchone()
        return row["participant_ref"] if row else None
