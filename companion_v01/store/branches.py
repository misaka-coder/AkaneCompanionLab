"""Durable branch intent, immutable prefix and retry receipt in the host store."""
from __future__ import annotations

import json
import time


def initialize_branch_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS conversation_branches (
        branch_id TEXT PRIMARY KEY, profile TEXT NOT NULL, session TEXT NOT NULL,
        character TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        source_agent_id TEXT NOT NULL, event_id TEXT NOT NULL, agent_id TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'preparing', snapshot_json TEXT NOT NULL,
        data_json TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL,
        UNIQUE(profile,session,character,request_id))""")


def _decode(row):
    if row is None:
        return None
    data = dict(row)
    data['snapshot'] = json.loads(data.pop('snapshot_json'))
    data['data'] = json.loads(data.pop('data_json'))
    return data


class BranchStoreMixin:
    def get_conversation_branch(self, *, profile_user_id, session_id, character_pack_id, request_id):
        with self._connect() as conn:
            return _decode(conn.execute("SELECT * FROM conversation_branches WHERE profile=? AND session=? AND character=? AND request_id=?",
                (profile_user_id, session_id, character_pack_id, request_id)).fetchone())

    def reserve_conversation_branch(self, *, profile_user_id, session_id, character_pack_id,
                                    request_id, branch_id, fingerprint, source_agent_id, event_id, snapshot):
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute("INSERT OR IGNORE INTO conversation_branches (branch_id,profile,session,character,request_id,fingerprint,source_agent_id,event_id,snapshot_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (branch_id, profile_user_id, session_id, character_pack_id, request_id, fingerprint,
                 source_agent_id, event_id, json.dumps(snapshot, ensure_ascii=False), int(time.time())))
            row = _decode(conn.execute('SELECT * FROM conversation_branches WHERE profile=? AND session=? AND character=? AND request_id=?',
                (profile_user_id, session_id, character_pack_id, request_id)).fetchone())
            if row['fingerprint'] != fingerprint:
                raise ValueError('branch_request_id_conflict')
            return row

    def update_conversation_branch(self, branch_id, *, profile_user_id, session_id, character_pack_id,
                                   agent_id, status, data):
        with self._connect() as conn:
            changed = conn.execute('UPDATE conversation_branches SET agent_id=?,status=?,data_json=? WHERE branch_id=? AND profile=? AND session=? AND character=?',
                (agent_id, status, json.dumps(data, ensure_ascii=False), branch_id, profile_user_id, session_id, character_pack_id)).rowcount
            if changed != 1:
                raise ValueError('branch_not_found')

    def list_conversation_branches(self, *, profile_user_id, session_id, character_pack_id):
        with self._connect() as conn:
            rows = conn.execute('SELECT branch_id,source_agent_id,event_id,agent_id,status,data_json,created_at FROM conversation_branches WHERE profile=? AND session=? AND character=? ORDER BY created_at,branch_id',
                (profile_user_id, session_id, character_pack_id)).fetchall()
        result = []
        for row in rows:
            data = dict(row)
            data['data'] = json.loads(data.pop('data_json'))
            result.append(data)
        return result

    def legacy_fork_directories(self, *, profile_user_id, session_id, character_pack_id, agent_ids):
        """Only a ready, directory-only node fork is evidence of an inherited root."""
        if not agent_ids:
            return {}
        if len(agent_ids) > 50:
            raise ValueError('branch_metadata_batch_too_large')
        with self._connect() as conn:
            rows = conn.execute("""SELECT agent_id, json_extract(snapshot_json,'$.directory') AS directory
                FROM conversation_branches WHERE profile=? AND session=? AND character=? AND status='ready'
                AND agent_id IN (""" + ','.join('?' for _ in agent_ids) + """)
                AND json_extract(data_json,'$.mode')='fork_after'
                AND json_extract(snapshot_json,'$.mode')='fork_after'
                AND json_type(snapshot_json,'$.project_id') IS NULL""",
                (profile_user_id, session_id, character_pack_id, *agent_ids)).fetchall()
        return {row['agent_id']: row['directory'] for row in rows if isinstance(row['directory'], str)}
