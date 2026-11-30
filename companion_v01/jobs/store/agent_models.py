"""Explicit per-working-session model choices; never copies a shared default."""
from __future__ import annotations

from companion_v01.configuration.models.providers import normalize_provider_model_id


class AgentModelPreferencesMixin:
    def _ensure_agent_model_schema(self):
        with self._connect() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS agent_model_preferences (
                profile TEXT NOT NULL, session TEXT NOT NULL, character TEXT NOT NULL,
                channel TEXT NOT NULL, agent TEXT NOT NULL, model_override TEXT NOT NULL DEFAULT '',
                revision INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(profile, session, character, channel, agent)
            )""")

    def get_agent_model_preference(self, *, owner, character_pack_id, channel, agent_id):
        with self._connect() as connection:
            row = connection.execute(
                "SELECT model_override,revision FROM agent_model_preferences "
                "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=?",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id)).fetchone()
        return dict(row) if row else {"model_override": "", "revision": 0}

    def set_agent_model_preference(self, *, owner, character_pack_id, channel, agent_id,
                                   model_override, expected_revision):
        """Caller must resolve an existing authorized Agent; atomic optimistic write."""
        if not isinstance(agent_id, str) or not agent_id:
            raise ValueError("subagent_id_required")
        if (not isinstance(model_override, str)
                or (model_override and normalize_provider_model_id(model_override) != model_override)):
            raise ValueError("workbench_model_invalid")
        if type(expected_revision) is not int or not 0 <= expected_revision < 2**63 - 1:
            raise ValueError("workbench_model_revision_invalid")
        coordinates = (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT model_override,revision FROM agent_model_preferences "
                "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=?", coordinates).fetchone()
            revision = row["revision"] if row else 0
            if expected_revision != revision:
                return {"ok": False, "reason": "workbench_model_revision_conflict"}
            if row and row["model_override"] == model_override:
                return {"ok": True, "model_override": model_override, "revision": revision}
            revision += 1
            connection.execute(
                "INSERT INTO agent_model_preferences VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(profile,session,character,channel,agent) DO UPDATE SET "
                "model_override=excluded.model_override,revision=excluded.revision",
                (*coordinates, model_override, revision))
        return {"ok": True, "model_override": model_override, "revision": revision}
