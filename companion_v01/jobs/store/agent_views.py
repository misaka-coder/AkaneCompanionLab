"""Durable display observations and session labels; execution stays in Jobs."""
from __future__ import annotations

import json


class AgentViewRecordsMixin:
    @staticmethod
    def ensure_agent_view_schema(connection):
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS agent_view_preferences (
                profile TEXT NOT NULL, session TEXT NOT NULL, character TEXT NOT NULL,
                channel TEXT NOT NULL, agent TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (profile, session, character, channel, agent)
            );
            CREATE TABLE IF NOT EXISTS agent_view_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                profile TEXT NOT NULL, session TEXT NOT NULL, character TEXT NOT NULL,
                channel TEXT NOT NULL, agent TEXT NOT NULL, run TEXT NOT NULL,
                event_key TEXT NOT NULL, kind TEXT NOT NULL, data_json TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
                UNIQUE (profile, session, character, channel, agent, run, event_key)
            );
            CREATE INDEX IF NOT EXISTS idx_agent_view_events_scope
                ON agent_view_events(profile, session, character, channel, agent, sequence);
            CREATE INDEX IF NOT EXISTS idx_agent_view_run_starts
                ON agent_view_events(profile,session,character,channel,agent,json_extract(data_json,'$.control_id'))
                WHERE kind='run_start';
            CREATE INDEX IF NOT EXISTS idx_agent_view_usage_scope
                ON agent_view_events(profile,session,character,channel,agent,sequence)
                WHERE kind='model_end';
            -- agent_view_run_event() filters by run and kind, but idx_agent_view_events_scope
            -- stops at agent, so SQLite walked every event of the agent in reverse order.
            -- Workbench polling hit this per session (measured 292 ms/call on a 119k-event
            -- agent); this index turns it into a direct seek.
            CREATE INDEX IF NOT EXISTS idx_agent_view_run_scope
                ON agent_view_events(profile, session, character, channel, agent, run, kind, sequence);
        """)

    def agent_view_preferences(self, *, owner, character_pack_id, channel):
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT agent, label, archived FROM agent_view_preferences "
                "WHERE profile=? AND session=? AND character=? AND channel=?",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel)).fetchall()
        return {row["agent"]: {"label": row["label"], "archived": bool(row["archived"])} for row in rows}

    def set_agent_view_preference(self, *, owner, character_pack_id, channel, agent_id,
                                  label=None, archived=None):
        """The caller has resolved the actual session; never creates an Agent."""
        scope = (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id)
        with self._connect() as connection:
            # Session-list polling only enrolls the view. Once enrolled, a
            # refresh must not reserve the shared SQLite writer for a no-op.
            if label is None and archived is None and connection.execute(
                "SELECT 1 FROM agent_view_preferences WHERE profile=? AND session=? AND character=? AND channel=? AND agent=?",
                scope,
            ).fetchone() is not None:
                return
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT OR IGNORE INTO agent_view_preferences(profile,session,character,channel,agent) "
                "VALUES (?,?,?,?,?)", scope)
            if label is not None:
                connection.execute("UPDATE agent_view_preferences SET label=? "
                    "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=?",
                    (label, *scope))
            if archived is not None:
                connection.execute("UPDATE agent_view_preferences SET archived=? "
                    "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=?",
                    (int(archived), *scope))

    def append_agent_view_event(self, *, owner, character_pack_id, channel, agent_id,
                                run_id, event_key, kind, data, content="", expected_job_attempt=None):
        """Idempotent observation. No execution status or model-consumption writes."""
        values = (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id, run_id, event_key)
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if expected_job_attempt is not None:
                # Fence display-only streaming writes in the same transaction as the insert.
                # Reading the full Job (including checkpoint and payload) per delta stalls the reader.
                current = connection.execute(
                    "SELECT 1 FROM host_jobs WHERE job_id=? AND profile_user_id=? AND session_id=? AND attempts=?",
                    (run_id, owner.profile_user_id, owner.session_id, expected_job_attempt)).fetchone()
                if current is None:
                    return {"ok": True, "status": "skipped_stale_attempt"}
            connection.execute(
                "INSERT OR IGNORE INTO agent_view_events "
                "(profile,session,character,channel,agent,run,event_key,kind,data_json,content,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*values, kind, encoded, content, self._clock()))
            row = connection.execute("SELECT sequence,kind,data_json,content=? AS content_matches FROM agent_view_events "
                "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=? AND run=? AND event_key=?",
                (content, *values)).fetchone()
            if row["kind"] != kind or row["data_json"] != encoded or not row["content_matches"]:
                return {"ok": False, "reason": "agent_view_event_identity_collision"}
        return {"ok": True, "status": "stored", "sequence": row["sequence"]}

    def agent_view_run_event(self, *, owner, character_pack_id, channel, agent_id, run_id, event_key="", kind="run_start"):
        with self._connect() as connection:
            row = connection.execute("SELECT data_json FROM agent_view_events "
                "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=? AND run=? "
                "AND (?='' OR event_key=?) AND kind=? ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id, run_id,
                 event_key, event_key, kind)).fetchone()
        return json.loads(row["data_json"]) if row else None

    def agent_view_usage(self, *, owner, character_pack_id, channel, agent_id):
        """Aggregate actual request receipts, independent of display pagination."""
        with self._connect() as connection:
            row = connection.execute("""
                SELECT COUNT(*) AS requests,
                    COUNT(json_extract(data_json,'$.usage.input_tokens')) AS input_reported,
                    COUNT(json_extract(data_json,'$.usage.output_tokens')) AS output_reported,
                    COUNT(json_extract(data_json,'$.usage.cached_tokens')) AS cache_reported,
                    SUM(json_extract(data_json,'$.usage.input_tokens')) AS input_tokens,
                    SUM(json_extract(data_json,'$.usage.output_tokens')) AS output_tokens,
                    SUM(json_extract(data_json,'$.usage.cached_tokens')) AS cached_tokens,
                    SUM(CASE WHEN json_extract(data_json,'$.usage.cached_tokens') IS NOT NULL
                        THEN json_extract(data_json,'$.usage.input_tokens') END) AS cache_input_tokens
                FROM agent_view_events WHERE profile=? AND session=? AND character=? AND channel=? AND agent=?
                    AND kind='model_end'
            """, (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id)).fetchone()
        result = dict(row)
        result["cache_ratio"] = result["cached_tokens"] / result["cache_input_tokens"] if result["cache_input_tokens"] else None
        return result

    def agent_view_control_run(self, control_id, *, owner, character_pack_id, channel, agent_id):
        with self._connect() as connection:
            row = connection.execute("SELECT run FROM agent_view_events WHERE profile=? AND session=? "
                "AND character=? AND channel=? AND agent=? AND kind='run_start' "
                "AND json_extract(data_json,'$.control_id')=? ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id, control_id)).fetchone()
        return row["run"] if row else ""

    def agent_view_events(self, *, owner, character_pack_id, channel, agent_id, after=0, limit=100, before=None, latest=False,
                          through=None, dialogue_only=False):
        limit = max(1, min(200, int(limit)))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT sequence,run,kind,data_json,created_at,length(content) AS content_length "
                "FROM agent_view_events WHERE profile=? AND session=? AND character=? AND channel=? "
                "AND agent=? AND sequence>? AND (? IS NULL OR sequence<?) "
                "AND (? IS NULL OR sequence<=?) "
                + ("AND kind IN ('input','final') " if dialogue_only else "") + "ORDER BY sequence "
                + ("DESC" if latest or before is not None else "ASC") + " LIMIT ?",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id, after,
                 before, before, through, through, limit + 1)).fetchall()
            input_runs = {row["run"] for row in rows[:limit] if row["kind"] == "input"}
            original_inputs = {}
            if agent_id and input_runs:
                placeholders = ",".join("?" for _ in input_runs)
                originals = connection.execute(
                    "SELECT job_id,json_extract(payload_json,'$.message_id') AS message_id FROM host_jobs "
                    "WHERE profile_user_id=? AND session_id=? AND character_pack_id=? AND channel=? "
                    "AND capability_source='subagent' AND json_extract(payload_json,'$.child_session_id')=? "
                    f"AND job_id IN ({placeholders})",
                    (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id,
                     *input_runs)).fetchall()
                original_inputs = {row["job_id"]: row["message_id"] for row in originals}
        more = len(rows) > limit
        rows = rows[:limit]
        if latest or before is not None:
            rows = list(reversed(rows))
        events = []
        for row in rows:
            data = {key: value for key, value in json.loads(row["data_json"]).items() if key != "control_id"}
            if row["kind"] == "input":
                # Role inputs each reference their own inbox item. Agent inputs may
                # append to a host-started job; first visible does not mean initial.
                data["initial_input"] = not agent_id or bool(
                    data.get("message_id") and data["message_id"] == original_inputs.get(row["run"]))
            events.append({"sequence": row["sequence"], "run_id": row["run"], "type": row["kind"],
                           "data": data, "at": row["created_at"], "content_length": row["content_length"]})
        return {"ok": True, "events": events, "cursor": events[-1]["sequence"] if events else after,
                "has_more": more, "previous_cursor": events[0]["sequence"] if events else None}

    def agent_view_content(self, sequence, *, owner, character_pack_id, channel, agent_id, offset=0, limit=8000):
        offset, limit = max(0, int(offset)), max(1, min(16000, int(limit)))
        with self._connect() as connection:
            row = connection.execute(
                "SELECT substr(content,?,?) AS text,length(content) AS total FROM agent_view_events "
                "WHERE sequence=? AND profile=? AND session=? AND character=? AND channel=? AND agent=?",
                (offset + 1, limit, sequence, owner.profile_user_id, owner.session_id,
                 character_pack_id, channel, agent_id)).fetchone()
        if row is None:
            return {"ok": False, "reason": "agent_view_content_unavailable"}
        return {"ok": True, "text": row["text"], "offset": offset, "total": row["total"],
                "next_offset": offset + limit if offset + limit < row["total"] else None}
