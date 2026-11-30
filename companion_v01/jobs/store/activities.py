"""Account/notification metadata and historical activity records in the shared Job database."""
from __future__ import annotations

import json

from ..contracts import HostJobOwner


class RoleActivityRecordsMixin:
    def _ensure_activity_schema(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS role_activities (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_user_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    character_pack_id TEXT NOT NULL, kind TEXT NOT NULL,
                    agent_id TEXT NOT NULL, account_uid TEXT NOT NULL,
                    conversation_ref TEXT NOT NULL, settings_json TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0,
                    next_browse_at REAL NOT NULL DEFAULT 0, next_notifications_at REAL NOT NULL DEFAULT 0,
                    request_key TEXT NOT NULL DEFAULT '', job_id TEXT NOT NULL DEFAULT '',
                    lease_until REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    cursors_json TEXT NOT NULL DEFAULT '{}',
                    UNIQUE(profile_user_id,character_pack_id,kind));
                CREATE TABLE IF NOT EXISTS role_activity_notifications (
                    activity_id INTEGER NOT NULL, kind TEXT NOT NULL, source_id TEXT NOT NULL,
                    job_id TEXT NOT NULL DEFAULT '', unread INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(activity_id,kind,source_id));
            """)
            notification_columns = {item["name"] for item in db.execute("PRAGMA table_info(role_activity_notifications)")}
            if "decision_id" not in notification_columns:
                db.execute("ALTER TABLE role_activity_notifications ADD COLUMN decision_id TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def _activity_value(row):
        if row is None:
            return None
        value = dict(row)
        value.update(activity_id=f"activity{value['sequence']}",
                     settings=json.loads(value.pop("settings_json")), cursors=json.loads(value.pop("cursors_json")))
        # The former hard timeout is now a reminder; adapt saved settings only.
        if "max_duration_minutes" in value["settings"]:
            old_duration = value["settings"].pop("max_duration_minutes")
            value["settings"].setdefault("wrap_up_after_minutes", old_duration)
        value["enabled"], value["paused"] = bool(value["enabled"]), bool(value["paused"])
        return value

    def role_activity(self, *, owner, character_pack_id, kind="bilibili"):
        with self._connect() as db:
            return self._activity_value(db.execute("SELECT * FROM role_activities WHERE profile_user_id=? "
                "AND session_id=? AND character_pack_id=? AND kind=?",
                (owner.profile_user_id, owner.session_id, character_pack_id, kind)).fetchone())

    def role_activity_for_agent(self, agent_id, *, owner):
        with self._connect() as db:
            return self._activity_value(db.execute("SELECT * FROM role_activities WHERE agent_id=? "
                "AND profile_user_id=? AND session_id=?", (agent_id, owner.profile_user_id, owner.session_id)).fetchone())

    def register_role_activity(self, *, owner, character_pack_id, kind, agent_id, account_uid,
                               conversation_ref, settings):
        with self._connect() as db:
            db.execute("INSERT INTO role_activities(profile_user_id,session_id,character_pack_id,kind,agent_id,"
                "account_uid,conversation_ref,settings_json) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (owner.profile_user_id, owner.session_id, character_pack_id, kind, agent_id, account_uid,
                 conversation_ref, json.dumps(settings, ensure_ascii=False)))
        return self.role_activity(owner=owner, character_pack_id=character_pack_id, kind=kind)

    def configure_activity_execution(self, row, *, settings):
        values = {key: row["settings"][key] for key in ("read_only", "wrap_up_after_minutes")}
        values.update(settings)
        with self._connect() as db:
            db.execute("UPDATE role_activities SET settings_json=? WHERE sequence=?",
                       (json.dumps(values), row["sequence"]))


    def withdraw_role_activity(self, row):
        """Fence a reserved or running generation before signalling its Jobs."""
        with self._connect() as db:
            db.execute("UPDATE role_activities SET request_key='',lease_until=0 WHERE sequence=? AND request_key=?",
                       (row["sequence"], row["request_key"]))


    def active_role_activity_jobs(self, row, *, include_pending=False):
        with self._connect() as db:
            rows = db.execute("SELECT * FROM host_jobs WHERE profile_user_id=? AND session_id=? "
                "AND (status IN ('queued','running','paused') OR (? AND completion_status='pending')) AND "
                "(json_extract(payload_json,'$.child_session_id')=? OR json_extract(payload_json,'$.agent_session.agent_id')=?)",
                (row["profile_user_id"], row["session_id"], include_pending, row["agent_id"], row["agent_id"])).fetchall()
        return [self._row_to_job(item) for item in rows]

    def capture_activity_notifications(self, row, *, kind, source_ids, unread_ids, next_cursor):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            known = {item[0] for item in db.execute("SELECT source_id FROM role_activity_notifications "
                "WHERE activity_id=? AND kind=?", (row["sequence"], kind))}
            unread = set(unread_ids)
            db.executemany("INSERT INTO role_activity_notifications(activity_id,kind,source_id,unread) VALUES (?,?,?,?) "
                "ON CONFLICT(activity_id,kind,source_id) DO UPDATE SET unread=excluded.unread",
                [(row["sequence"], kind, source_id, source_id in unread) for source_id in source_ids])
            # Return to the head after reaching known material; otherwise retain
            # the platform cursor so older unseen pages are not silently lost.
            cursors = json.loads(db.execute("SELECT cursors_json FROM role_activities WHERE sequence=?",
                                           (row["sequence"],)).fetchone()[0])
            cursors[kind] = next_cursor if any(item not in known for item in source_ids) else {}
            db.execute("UPDATE role_activities SET cursors_json=? WHERE sequence=?",
                       (json.dumps(cursors), row["sequence"]))


    def claim_conversation_notifications(self, row, *, decision_id, limit=50):
        """Persist handoff to the real wake; only failed/unconsumed sources retry."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            pending = db.execute("SELECT n.kind,n.source_id FROM role_activity_notifications n "
                "LEFT JOIN host_jobs j ON j.job_id=n.job_id "
                "LEFT JOIN initiative_decisions d ON d.decision_id=n.decision_id "
                "WHERE n.activity_id=? AND n.unread=1 AND "
                "(n.job_id='' OR j.job_id IS NULL OR j.status IN ('failed','cancelled')) AND "
                "(n.decision_id='' OR n.decision_id=? OR d.outcome IN ('failed','superseded','lost')) "
                "ORDER BY n.rowid LIMIT ?", (row["sequence"], decision_id, limit)).fetchall()
            db.executemany("UPDATE role_activity_notifications SET decision_id=? "
                "WHERE activity_id=? AND kind=? AND source_id=?",
                [(decision_id, row["sequence"], item["kind"], item["source_id"]) for item in pending])
        return [dict(item) for item in pending]
