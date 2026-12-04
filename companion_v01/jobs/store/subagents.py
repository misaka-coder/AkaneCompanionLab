"""Store subagent records and inputs in the existing task database."""
from __future__ import annotations

import json
import hashlib
import uuid
from typing import Any

from companion_v01.collaboration.lifecycle import close_subagent_memberships_in_tx
from companion_v01.jobs.contracts import HostJobOwner, _json_value_load


# Share the exact predicate with the partial index so SQLite can use it.
# Keep invalid JSON a candidate: it must not abort schema creation or disappear
# from the owning scope's normal json_each error path. Do not filter job status.
SUBAGENT_QUESTION_CANDIDATE_SQL = (
    "capability_source = 'subagent' AND subagent_deleted_at = 0 AND subagent_deleting = 0 "
    "AND (CASE WHEN checkpoint_json IS NULL THEN 0 WHEN json_valid(checkpoint_json) "
    "THEN json_type(checkpoint_json,'$.agent_questions') IS NOT NULL ELSE 1 END) = 1"
)

_PENDING_SUBAGENT_QUESTIONS_SQL = (
    "SELECT host_jobs.*, q.value AS question_json FROM host_jobs, "
    "json_each(checkpoint_json, '$.agent_questions') AS q "
    f"WHERE {SUBAGENT_QUESTION_CANDIDATE_SQL} AND profile_user_id = ? AND session_id = ? "
    "AND character_pack_id = ? AND channel = ? "
    "AND json_extract(q.value, '$.status') = 'pending' ORDER BY sequence, CAST(q.key AS INTEGER)"
)


def _report_settled(row: Any) -> bool:
    """A report is settled for the recipient that actually asked for it.

    The main model consuming the report is one settlement; a direct answer that
    the real requester received through the channel is another. Requiring the
    main model to re-read a report it never asked for would force an extra turn
    just to unlock deletion.
    """

    if row["model_consumed_by"]:
        return True
    if row["completion_status"] == "silent":
        return True
    try:
        receipt = json.loads(str(row["delivery_receipt_json"] or "{}"))
    except (TypeError, ValueError):
        return False
    if not isinstance(receipt, dict):
        return False
    return (str(receipt.get("stage") or "") == "delivery"
            and str(receipt.get("status") or "") == "completed"
            and str(receipt.get("delivery_status") or "") in {"sent", "delivered", "recorded", "not_requested"})


def _project_binding(payload: dict[str, Any], checkpoint: Any) -> dict[str, str]:
    checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
    binding = checkpoint.get("next_project_binding", checkpoint.get("project_binding", {}))
    return {
        "working_directory": str(binding.get("working_directory", payload.get("working_directory", ""))),
        "project_id": str(binding.get("project_id") or ""),
    }


class SubagentRecordsMixin:
    def mark_subagent_input_recorded(self, job_id: str, *, owner: HostJobOwner) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE host_jobs SET checkpoint_json = json_set(COALESCE(NULLIF(checkpoint_json, 'null'), '{}'), "
                "'$.initial_input_recorded', json('true')) WHERE capability_source = 'subagent' AND job_id = ? "
                "AND profile_user_id = ? AND session_id = ?",
                (job_id, owner.profile_user_id, owner.session_id))

    def subagent_history(self, agent_id: str, *, owner: HostJobOwner, cursor: int = 0, limit: int = 20):
        where = ("capability_source = 'subagent' AND profile_user_id = ? AND session_id = ? "
                 "AND json_extract(payload_json, '$.child_session_id') = ?")
        parameters = (owner.profile_user_id, owner.session_id, agent_id)
        with self._connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM host_jobs WHERE " + where, parameters).fetchone()[0]
            rows = connection.execute("SELECT * FROM host_jobs WHERE " + where +
                " AND (? = 0 OR sequence < ?) ORDER BY sequence DESC LIMIT ?",
                (*parameters, cursor, cursor, limit + 1)).fetchall()
        runs = [self._row_to_job(row) for row in rows[:limit]]
        return {"runs": runs, "total": total,
                "next_cursor": runs[-1].sequence if len(rows) > limit else None}

    def register_subagent_question(self, agent_id: str, *, owner: HostJobOwner,
                                   message: dict[str, Any], run_id: str = "") -> dict[str, Any]:
        """Keep an outgoing question on the same run that needs its answer."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM host_jobs WHERE capability_source = 'subagent' AND profile_user_id = ? "
                "AND session_id = ? AND json_extract(payload_json, '$.child_session_id') = ? "
                "AND (? = '' OR job_id = ?) ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, agent_id, run_id, run_id)).fetchone()
            if row is None or row["subagent_deleted_at"] or row["subagent_deleting"]:
                return {"ok": False, "reason": "subagent_not_found"}
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            questions = checkpoint.setdefault("agent_questions", [])
            previous = next((q for q in questions if q["message_id"] == message["message_id"]), None)
            if previous is not None:
                if previous["request"] != message:
                    return {"ok": False, "reason": "subagent_input_idempotency_collision"}
                if previous["status"] == "rejected":
                    previous.update(status="pending", reason="")
                    connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                        (json.dumps(checkpoint, ensure_ascii=False), row["job_id"]))
                return {"ok": True, "duplicate": True, "job_id": row["job_id"]}
            questions.append({"message_id": message["message_id"], "request": dict(message), "status": "pending"})
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), row["job_id"]))
        return {"ok": True, "duplicate": False, "job_id": row["job_id"]}

    def subagent_question_record(self, message_id: str, *, owner: HostJobOwner,
                                 agent_id: str = "") -> dict[str, Any] | None:
        clauses = ["capability_source = 'subagent'", "profile_user_id = ?", "session_id = ?",
                   "EXISTS (SELECT 1 FROM json_each(checkpoint_json, '$.agent_questions') AS q "
                   "WHERE json_extract(q.value, '$.message_id') = ?)"]
        parameters = [owner.profile_user_id, owner.session_id, message_id]
        if agent_id:
            clauses.append("json_extract(payload_json, '$.child_session_id') = ?")
            parameters.append(agent_id)
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM host_jobs WHERE " + " AND ".join(clauses)
                                     + " ORDER BY sequence DESC LIMIT 1", parameters).fetchone()
        if row is None or row["subagent_deleted_at"] or row["subagent_deleting"]:
            return None
        job = self._row_to_job(row)
        question = next(q for q in job.checkpoint["agent_questions"] if q["message_id"] == message_id)
        return {"job": job, "question": question}

    def pending_subagent_questions(self, *, owner: HostJobOwner, character_pack_id: str,
                                  channel: str) -> list[dict[str, Any]]:
        """Pending questions can enter the parent's next safe request boundary."""
        with self._connect() as connection:
            rows = connection.execute(
                _PENDING_SUBAGENT_QUESTIONS_SQL,
                (owner.profile_user_id, owner.session_id, character_pack_id, channel)).fetchall()
        return [{"job": self._row_to_job(row), "question": json.loads(row["question_json"])} for row in rows]

    def agent_message_replies(self, message_id, *, owner, character_pack_id, channel):
        """Only explicit sent messages count as replies, never a run's final."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload_json, checkpoint_json FROM host_jobs WHERE capability_source = 'subagent' "
                "AND profile_user_id = ? AND session_id = ? AND character_pack_id = ? AND channel = ? "
                "AND subagent_deleted_at = 0 ORDER BY sequence",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel)).fetchall()
        replies = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            inputs = [payload, *(item.get("message") or {} for item in checkpoint.get("inputs", []))]
            facts = [item.get("input_record", {}).get("_agent_event", {}).get("data", {}) for item in inputs]
            facts.extend(item["request"] for item in checkpoint.get("agent_questions", []) if item["status"] != "rejected")
            for fact in facts:
                if fact.get("reply_to") == message_id and fact.get("message_id"):
                    replies[fact["message_id"]] = fact
        return list(replies.values())

    def settle_subagent_question(self, message_id: str, *, owner: HostJobOwner, agent_id: str,
                                 text: str = "", status: str = "answered", reason: str = "",
                                 artifacts=()) -> dict[str, Any]:
        """Record a reply without admitting another child run or moving its output target."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM host_jobs WHERE capability_source = 'subagent' AND profile_user_id = ? "
                "AND session_id = ? AND json_extract(payload_json, '$.child_session_id') = ? "
                "AND EXISTS (SELECT 1 FROM json_each(checkpoint_json, '$.agent_questions') AS q "
                "WHERE json_extract(q.value, '$.message_id') = ?) ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, agent_id, message_id)).fetchone()
            if row is None or row["subagent_deleted_at"] or row["subagent_deleting"]:
                return {"ok": False, "reason": "agent_message_not_found"}
            checkpoint = json.loads(row["checkpoint_json"])
            question = next(q for q in checkpoint["agent_questions"] if q["message_id"] == message_id)
            if question["status"] != "pending":
                same = (question["status"], question.get("text", ""), question.get("reason", ""),
                        question.get("artifacts", [])) == (status, text, reason, list(artifacts))
                return {"ok": same, "duplicate": same, "reason": "" if same else "agent_message_reply_already_settled"}
            question.update(status=status, text=text, reason=reason, artifacts=list(artifacts))
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), row["job_id"]))
        return {"ok": True, "status": "recorded", "job_id": row["job_id"], "message_id": message_id}

    def subagent_input_receipt(self, agent_id: str, source_id: str, *, owner: HostJobOwner):
        with self._connect() as connection:
            row = connection.execute("SELECT host_jobs.job_id, input.value FROM host_jobs, "
                "json_each(host_jobs.checkpoint_json, '$.inputs') AS input "
                "WHERE capability_source = 'subagent' AND profile_user_id = ? AND session_id = ? "
                "AND json_extract(payload_json, '$.child_session_id') = ? "
                "AND json_extract(input.value, '$.source_id') = ? ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, agent_id, source_id)).fetchone()
        return {"job_id": row["job_id"], **json.loads(row["value"])} if row is not None else None

    def subagent_delete_ids(self, agent_id: str, *, owner: HostJobOwner, source_ids=None):
        with self._connect() as connection:
            if source_ids is not None:
                connection.execute("UPDATE host_jobs SET subagent_delete_ids_json = ? WHERE capability_source IN ('subagent', 'subagent_session') "
                    "AND profile_user_id = ? AND session_id = ? AND json_extract(payload_json, '$.child_session_id') = ? "
                    "AND subagent_deleting = 1", (json.dumps(source_ids), owner.profile_user_id, owner.session_id, agent_id))
                return source_ids
            row = connection.execute("SELECT subagent_delete_ids_json FROM host_jobs WHERE capability_source IN ('subagent', 'subagent_session') "
                "AND profile_user_id = ? AND session_id = ? AND json_extract(payload_json, '$.child_session_id') = ? "
                "ORDER BY sequence DESC LIMIT 1", (owner.profile_user_id, owner.session_id, agent_id)).fetchone()
        return json.loads(row[0]) if row else []

    def registration_snapshot_id(self, agent_id: str, *, owner: HostJobOwner) -> str:
        """Durable bootstrap requirement, independent of the current run head."""
        with self._read_connect() as connection:
            row = connection.execute("SELECT json_extract(payload_json, '$.dispatch_snapshot_id') FROM host_jobs "
                "WHERE profile_user_id=? AND session_id=? AND capability_source='subagent_session' "
                "AND capability_id='register_subagent' AND json_extract(payload_json, '$.child_session_id')=?",
                (owner.profile_user_id, owner.session_id, agent_id)).fetchone()
        return str(row[0] or '') if row else ''

    def subagent_record(self, agent_id: str, *, owner: HostJobOwner, character_pack_id: str = "",
                        channel: str = "") -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM host_jobs WHERE capability_source IN ('subagent', 'subagent_session') "
                "AND profile_user_id = ? AND session_id = ? AND character_pack_id = ? AND channel = ? "
                "AND json_extract(payload_json, '$.child_session_id') = ? ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id)).fetchone()
        if row is None:
            return None
        job = self._row_to_job(row)
        preference = self.agent_view_preferences(owner=owner, character_pack_id=character_pack_id,
                                                 channel=channel).get(agent_id, {})
        if preference.get("label"):
            from dataclasses import replace
            job = replace(job, payload={**job.payload, "label": preference["label"]})
        return {"job": job, "deleted": bool(row["subagent_deleted_at"]), "deleting": bool(row["subagent_deleting"]),
                "archived": bool(preference.get("archived", False))}

    def subagent_run_head(self, job_id: str):
        """The first unsettled run of this child; later actors wait in the same ledger."""
        with self._connect() as connection:
            target = connection.execute("SELECT * FROM host_jobs WHERE job_id = ?", (job_id,)).fetchone()
            row = self._subagent_head(connection, target) if target is not None else None
        return self._row_to_job(row) if row is not None else None

    @staticmethod
    def _subagent_head(connection, target):
        return connection.execute(
            "SELECT * FROM host_jobs AS run WHERE run.capability_source = 'subagent' "
            "AND run.profile_user_id = ? AND run.session_id = ? AND run.character_pack_id = ? "
            "AND run.channel = ? AND json_extract(run.payload_json, '$.child_session_id') "
            "= json_extract(?, '$.child_session_id') "
            "AND run.status IN ('queued', 'running', 'paused') AND run.subagent_deleted_at = 0 "
            "ORDER BY COALESCE(CASE WHEN json_valid(run.checkpoint_json) "
            "THEN json_extract(run.checkpoint_json, '$.input_queue_sequence') END, run.sequence), "
            "run.sequence LIMIT 1", (target["profile_user_id"], target["session_id"],
                target["character_pack_id"], target["channel"], target["payload_json"])).fetchone()

    def list_subagents(self, *, owner: HostJobOwner, character_pack_id: str = "", channel: str = "",
                       cursor: int = 0, limit: int = 20, include_project_binding: bool = False,
                       include_archived: bool = False) -> dict[str, Any]:
        limit = max(1, min(50, int(limit)))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM host_jobs WHERE sequence IN (SELECT MAX(sequence) FROM host_jobs "
                "WHERE capability_source IN ('subagent', 'subagent_session') AND profile_user_id = ? AND session_id = ? "
                "AND character_pack_id = ? AND channel = ? GROUP BY json_extract(payload_json, '$.child_session_id')) "
                "AND subagent_deleted_at = 0 AND (? = 0 OR sequence < ?) "
                "AND COALESCE(json_extract(payload_json,'$.origin'),'') <> 'activity' "
                "AND COALESCE(json_extract(payload_json,'$.execution_context.activity_kind'),'') = '' "
                "AND (? OR NOT EXISTS (SELECT 1 FROM agent_view_preferences AS pref "
                "WHERE pref.profile=host_jobs.profile_user_id AND pref.session=host_jobs.session_id "
                "AND pref.character=host_jobs.character_pack_id AND pref.channel=host_jobs.channel "
                "AND pref.agent=json_extract(host_jobs.payload_json,'$.child_session_id') AND pref.archived=1)) "
                "ORDER BY sequence DESC LIMIT ?",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, cursor, cursor,
                 include_archived, limit + 1)).fetchall()
        preferences = self.agent_view_preferences(owner=owner, character_pack_id=character_pack_id, channel=channel)
        agents, used_bytes, last_sequence = [], 0, 0
        for row in rows[:limit]:
            job = self._row_to_job(row)
            item = {"agent_id": job.payload.get("child_session_id"),
                "job_id": job.job_id, "label": preferences.get(job.payload.get("child_session_id"), {}).get("label") or job.payload.get("label", ""),
                "status": "idle" if job.capability_source == "subagent_session" else job.status,
                "control_state": "" if job.capability_source == "subagent_session" else job.control_state,
                "model": job.payload.get("model", ""),
                "archived": bool(preferences.get(job.payload.get("child_session_id"), {}).get("archived", False)),
                "summary": job.result_summary[:300]}
            if include_project_binding:
                # Desktop-only opt-in: use the already loaded head, never its full checkpoint.
                item["project_binding"] = {
                    **_project_binding(job.payload, job.checkpoint),
                    "running_directory": str(job.payload.get("working_directory") or "")
                        if item["status"] in {"queued", "running", "paused"} else None,
                }
            if row["subagent_deleting"]:
                item["status"] = "deleting"
            size = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 2
            if agents and used_bytes + size > 60000:
                break
            agents.append(item)
            used_bytes += size
            last_sequence = job.sequence
        return {"ok": True, "agents": agents,
                "next_cursor": last_sequence if len(rows) > len(agents) else None}

    def has_running_subagent(self, *, owner: HostJobOwner, character_pack_id: str, channel: str,
                             exclude_agent_id: str = "") -> bool:
        """Check current session heads, without paging or decoding public Job rows."""
        with self._connect() as connection:
            row = connection.execute("""
                SELECT 1 FROM host_jobs AS candidate INDEXED BY idx_host_jobs_ready
                WHERE candidate.status IN ('queued', 'running') AND candidate.capability_source = 'subagent'
                  AND candidate.profile_user_id = ? AND candidate.session_id = ?
                  AND candidate.character_pack_id = ? AND candidate.channel = ?
                  AND candidate.subagent_deleted_at = 0 AND candidate.subagent_deleting = 0
                  AND COALESCE(json_extract(candidate.payload_json, '$.origin'), '') <> 'activity'
                  AND COALESCE(json_extract(candidate.payload_json, '$.execution_context.activity_kind'), '') = ''
                  AND (? = '' OR TRIM(COALESCE(json_extract(candidate.payload_json, '$.child_session_id'), '')) <> ?)
                  AND NOT EXISTS (
                    SELECT 1 FROM host_jobs AS newer
                    WHERE newer.capability_source IN ('subagent', 'subagent_session')
                      AND newer.profile_user_id = candidate.profile_user_id AND newer.session_id = candidate.session_id
                      AND newer.character_pack_id = candidate.character_pack_id AND newer.channel = candidate.channel
                      AND json_extract(newer.payload_json, '$.child_session_id')
                        IS json_extract(candidate.payload_json, '$.child_session_id')
                      AND newer.sequence > candidate.sequence
                  )
                LIMIT 1
                """, (owner.profile_user_id, owner.session_id, character_pack_id, channel,
                      exclude_agent_id, exclude_agent_id)).fetchone()
        return row is not None

    def append_subagent_input(self, job_id: str, *, owner: HostJobOwner, source_id: str, task: str,
                              message: dict[str, Any] | None = None,
                              next_run: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ? AND profile_user_id = ? AND session_id = ? "
                "AND capability_source = 'subagent'", (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None or row["subagent_deleted_at"] or row["subagent_deleting"]:
                return {"ok": False, "reason": "subagent_not_found"}
            if row["status"] not in {"queued", "paused", "running"}:
                return {"ok": False, "reason": "subagent_execution_finished"}
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            inputs = checkpoint.setdefault("inputs", [])
            duplicate = next((item for item in inputs if item["source_id"] == source_id), None)
            if duplicate and duplicate["task"] != task:
                return {"ok": False, "reason": "subagent_input_idempotency_collision"}
            if duplicate and dict(duplicate.get("message") or {}) != dict(message or {}):
                return {"ok": False, "reason": "subagent_input_idempotency_collision"}
            if not duplicate and checkpoint.get("closed_to_input"):
                return {"ok": False, "reason": "subagent_execution_finishing"}
            if not duplicate:
                sequence = connection.execute("SELECT COALESCE(MAX(sequence), 0) FROM host_jobs").fetchone()[0]
                entry = {"source_id": source_id, "task": task, "consumed": False,
                         "admitted_after_sequence": sequence}
                if message:
                    entry["message"] = dict(message)
                if next_run is not None:
                    entry["next_run"] = next_run
                inputs.append(entry)
                handoff = self._handoff_agent_recovery_input(connection, row, checkpoint, entry)
                if handoff is not None:
                    return handoff
                connection.execute("UPDATE host_jobs SET checkpoint_json = ?, updated_at = ? WHERE job_id = ?",
                    (json.dumps(checkpoint, ensure_ascii=False), self._clock(), job_id))
            return {"ok": True, "duplicate": bool(duplicate)}

    def append_subagent_progress(self, job_id: str, *, owner: HostJobOwner,
                                 event: dict[str, Any], limit: int = 40) -> dict[str, Any]:
        """Append one bounded public process fact to the child's own record."""

        clean = {str(key): value for key, value in dict(event or {}).items()
                 if isinstance(key, str) and isinstance(value, (str, int, float, bool)) and len(str(value)) <= 2000}
        if not clean or not str(job_id or "").strip():
            return {"ok": False, "reason": "subagent_progress_event_invalid"}
        clean["timestamp"] = int(float(self._clock()))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT checkpoint_json FROM host_jobs WHERE job_id = ? AND profile_user_id = ? "
                "AND session_id = ? AND capability_source = 'subagent'",
                (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None:
                return {"ok": False, "reason": "subagent_not_found"}
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            progress = checkpoint.setdefault("progress", [])
            if clean.get("progress_id") and any(item.get("progress_id") == clean["progress_id"]
                    and item.get("type") == clean.get("type") for item in progress):
                return {"ok": True, "status": "recorded", "duplicate": True}
            progress.append(clean)
            del progress[:-max(1, int(limit))]
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), job_id))
        return {"ok": True, "status": "recorded"}

    def subagent_progress(self, job_id: str, *, owner: HostJobOwner) -> list[dict[str, Any]]:
        job = self.get(job_id, owner=owner)
        if job is None or job.capability_source != "subagent":
            return []
        checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
        return [dict(item) for item in list(checkpoint.get("progress") or []) if isinstance(item, dict)]

    def record_subagent_reply_delivery(self, job_id: str, *, owner: HostJobOwner,
                                      delivery: dict[str, Any]) -> dict[str, Any]:
        """Keep transport state outside the bounded public progress trace."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT checkpoint_json FROM host_jobs WHERE job_id = ? AND profile_user_id = ? "
                "AND session_id = ? AND capability_source = 'subagent'",
                (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None:
                return {"ok": False, "reason": "subagent_not_found"}
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            checkpoint["agent_reply_delivery"] = dict(delivery)
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), job_id))
        return {"ok": True}

    def rebind_subagent_project(self, agent_id: str, *, owner: HostJobOwner,
                                working_directory: str, project_id: str = "", defer_if_busy: bool = False) -> dict[str, Any]:
        """Record the child's project for its next run; never touch the parent's."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT job_id, status, checkpoint_json, subagent_deleted_at, subagent_deleting FROM host_jobs "
                "WHERE capability_source IN ('subagent', 'subagent_session') AND profile_user_id = ? AND session_id = ? "
                "AND json_extract(payload_json, '$.child_session_id') = ? ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, agent_id)).fetchone()
            if row is None or row["subagent_deleted_at"] or row["subagent_deleting"]:
                return {"ok": False, "reason": "subagent_not_found"}
            live = connection.execute(
                "SELECT 1 FROM host_jobs WHERE capability_source = 'subagent' AND profile_user_id = ? "
                "AND session_id = ? AND json_extract(payload_json, '$.child_session_id') = ? "
                "AND status IN ('queued', 'running', 'paused') LIMIT 1",
                (owner.profile_user_id, owner.session_id, agent_id)).fetchone()
            if live is not None and not defer_if_busy:
                return {"ok": False, "reason": "subagent_project_busy"}
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            key = "next_project_binding" if live is not None else "project_binding"
            checkpoint[key] = {"working_directory": str(working_directory or ""),
                                             "project_id": str(project_id or ""),
                                             "updated_at": float(self._clock())}
            if live is None:
                checkpoint.pop("next_project_binding", None)
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), row["job_id"]))
        return {"ok": True, "status": "deferred" if live is not None else "bound",
                "working_directory": str(working_directory or "")}

    def subagent_project_instructions(self, job_id: str, *, owner: HostJobOwner, snapshot=None):
        """Persist the exact project rules for this run, including recovery."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT checkpoint_json FROM host_jobs WHERE job_id=? AND profile_user_id=? "
                "AND session_id=? AND capability_source='subagent'",
                (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None:
                raise ValueError("subagent_not_found")
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            if "project_instructions" not in checkpoint and snapshot is not None:
                checkpoint["project_instructions"] = snapshot
                connection.execute("UPDATE host_jobs SET checkpoint_json=? WHERE job_id=?",
                                   (json.dumps(checkpoint, ensure_ascii=False), job_id))
            return checkpoint.get("project_instructions")

    def subagent_message_record(self, message_id: str, *, owner: HostJobOwner,
                                agent_id: str = "") -> dict[str, Any] | None:
        """Resolve one admitted message to its durable child record."""

        normalized = str(message_id or "").strip()
        if not normalized:
            return None
        clauses = ["capability_source = 'subagent'", "profile_user_id = ?", "session_id = ?"]
        parameters: list[Any] = [owner.profile_user_id, owner.session_id]
        if agent_id:
            clauses.append("json_extract(payload_json, '$.child_session_id') = ?")
            parameters.append(str(agent_id))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM host_jobs WHERE " + " AND ".join(clauses)
                + " AND (json_extract(payload_json, '$.message_id') = ? OR EXISTS "
                "(SELECT 1 FROM json_each(checkpoint_json, '$.inputs') AS input WHERE "
                "json_extract(input.value, '$.message.message_id') = ? OR json_extract(input.value, '$.source_id') = ?)) "
                "ORDER BY sequence DESC LIMIT 1",
                (*parameters, normalized, normalized, normalized)).fetchall()
        for row in rows:
            job = self._row_to_job(row)
            payload = job.payload
            checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
            message = checkpoint.get("inputs") or []
            if str(payload.get("message_id") or "") == normalized:
                return {"job": job, "message": {"source_id": normalized, "task": str(payload.get("task") or ""),
                                                "consumed": bool(checkpoint.get("initial_input_recorded")),
                                                "message": {
                                                    "message_id": normalized,
                                                    "sender_kind": str(payload.get("sender_kind") or ""),
                                                    "sender_id": str(payload.get("sender_id") or ""),
                                                    "reply_to": str(payload.get("reply_to") or ""),
                                                    "artifacts": list(payload.get("artifacts") or ()),
                                                    "reply_delivery": dict(payload.get("reply_delivery") or {}),
                                                    "origin": str(payload.get("origin") or "delegation"),
                                                    "input_record": dict(payload.get("input_record") or {}),
                                                }}}
            for item in message:
                if str(item.get("source_id") or "") == normalized or str(
                        (item.get("message") or {}).get("message_id") or "") == normalized:
                    return {"job": job, "message": dict(item)}
        return None

    def subagent_session_record(self, agent_id: str, *, owner: HostJobOwner) -> dict[str, Any] | None:
        """Latest run plus public history for one child of this conversation."""

        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM host_jobs WHERE capability_source IN ('subagent', 'subagent_session') AND profile_user_id = ? "
                "AND session_id = ? AND json_extract(payload_json, '$.child_session_id') = ? "
                "ORDER BY sequence DESC LIMIT 50",
                (owner.profile_user_id, owner.session_id, agent_id)).fetchall()
        if not rows:
            return None
        jobs = [self._row_to_job(row) for row in rows]
        return {"job": jobs[0], "runs": jobs, "deleted": bool(rows[0]["subagent_deleted_at"]),
                "deleting": bool(rows[0]["subagent_deleting"])}

    def rebind_subagent_project_state(self, agent_id: str, *, owner: HostJobOwner,
                                     character_pack_id: str | None = None,
                                     channel: str | None = None) -> dict[str, str]:
        """Read only the latest binding, constrained to the caller's supplied scope."""
        clauses = ["capability_source IN ('subagent', 'subagent_session')",
                   "profile_user_id = ?", "session_id = ?",
                   "json_extract(payload_json, '$.child_session_id') = ?"]
        parameters = [owner.profile_user_id, owner.session_id, agent_id]
        if character_pack_id is not None:
            clauses.append("character_pack_id = ?")
            parameters.append(character_pack_id)
        if channel is not None:
            clauses.append("channel = ?")
            parameters.append(channel)
        with self._connect() as connection:
            row = connection.execute("SELECT payload_json, checkpoint_json FROM host_jobs WHERE "
                + " AND ".join(clauses) + " ORDER BY sequence DESC LIMIT 1", parameters).fetchone()
        if row is None:
            return {}
        payload = json.loads(str(row["payload_json"] or "{}"))
        return _project_binding(payload, _json_value_load(row["checkpoint_json"]))

    def subagent_reply_to(self, message_id: str, *, owner: HostJobOwner) -> dict[str, Any] | None:
        """Find the child run whose answer answers one admitted message."""

        normalized = str(message_id or "").strip()
        if not normalized:
            return None
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM host_jobs WHERE capability_source = 'subagent' AND profile_user_id = ? "
                "AND session_id = ? AND json_extract(payload_json, '$.reply_to') = ? "
                "ORDER BY sequence DESC LIMIT 1",
                (owner.profile_user_id, owner.session_id, normalized)).fetchall()
        if not rows:
            return None
        job = self._row_to_job(rows[0])
        return {"job": job}



    def seal_subagent_inputs(self, job_id: str, *, owner: HostJobOwner, defer_pending: bool = False,
                             execution_epoch: int = 0) -> bool:
        """Atomically close admission after every accepted input was persisted."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ? AND profile_user_id = ? "
                "AND session_id = ? AND capability_source = 'subagent'", (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None:
                return True
            if defer_pending and execution_epoch and not self._agent_live(
                    connection, row, row["claim_token"], execution_epoch, float(self._clock())):
                return False
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            pending = [item for item in checkpoint.get("inputs", []) if not item.get("consumed")]
            if pending and not defer_pending:
                return False
            binding = None
            if pending:
                latest = connection.execute(
                    "SELECT checkpoint_json FROM host_jobs WHERE capability_source IN ('subagent', 'subagent_session') "
                    "AND profile_user_id = ? AND session_id = ? "
                    "AND json_extract(payload_json, '$.child_session_id') = json_extract(?, '$.child_session_id') "
                    "ORDER BY sequence DESC LIMIT 1", (owner.profile_user_id, owner.session_id, row["payload_json"])).fetchone()
                latest_checkpoint = json.loads(latest["checkpoint_json"] or "null") or {}
                binding = latest_checkpoint.get("next_project_binding", latest_checkpoint.get("project_binding"))
            for item in pending:
                self._defer_subagent_input(connection, row, binding, item)
            checkpoint["closed_to_input"] = True
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), job_id))
            return True

    def _defer_subagent_input(self, connection, row, binding, item):
        """Move one unconsumed input into an ordinary run in the seal transaction."""
        snapshot = item.get("next_run") or {}
        payload = {**json.loads(row["payload_json"]), **snapshot.get("payload", {})}
        payload.update(task=item["task"], **dict(item.get("message") or {}))
        if binding is not None:
            payload["working_directory"] = binding["working_directory"]
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        job_id = "job_" + uuid.uuid4().hex
        receipt = {key: value for key, value in item.items() if key != "next_run"}
        receipt["consumed"] = True
        next_checkpoint = {"inputs": [receipt],
                           "input_queue_sequence": item.get("admitted_after_sequence", row["sequence"])}
        if binding is not None:
            next_checkpoint["project_binding"] = binding
        now = float(self._clock())
        connection.execute(
            "INSERT INTO host_jobs (job_id, profile_user_id, session_id, character_pack_id, channel, "
            "delivery_target, capability_source, capability_id, turn_id, tool_call_id, idempotency_key, "
            "argument_fingerprint, payload_json, completion_mode, memory_mode, status, available_at, "
            "created_at, updated_at, completion_event_id, checkpoint_json) "
            "VALUES (?, ?, ?, ?, ?, ?, 'subagent', 'spawn_subagent', ?, ?, ?, ?, ?, ?, 'current_turn', "
            "'queued', ?, ?, ?, ?, ?)",
            (job_id, row["profile_user_id"], row["session_id"], row["character_pack_id"], row["channel"],
             snapshot.get("delivery_target", row["delivery_target"]), snapshot.get("turn_id", ""),
             snapshot.get("tool_call_id", ""), "deferred:" + row["job_id"] + ":" + item["source_id"],
             "sha256:" + hashlib.sha256(encoded.encode()).hexdigest(), encoded,
             snapshot.get("completion_mode", row["completion_mode"]), now, now, now,
             "job-completed:" + job_id, json.dumps(next_checkpoint, ensure_ascii=False)))
        item.update(consumed=True, deferred_job_id=job_id)

    def subagent_inputs(self, job_id: str, *, owner: HostJobOwner) -> list[dict[str, Any]]:
        job = self.get(job_id, owner=owner)
        if job is None or job.capability_source != "subagent":
            return []
        return [item for item in (job.checkpoint or {}).get("inputs", []) if not item.get("consumed")]

    def pending_subagent_inputs(self, job_id: str, *, owner: HostJobOwner) -> list[dict[str, Any]]:
        # An earlier privileged run must never consume a later actor's queued inputs.
        return [{"job_id": job_id, **item} for item in self.subagent_inputs(job_id, owner=owner)]

    def close_subagent_inputs(self, job_id: str, *, owner: HostJobOwner) -> None:
        with self._connect() as connection:
            connection.execute("UPDATE host_jobs SET checkpoint_json = json_set(COALESCE(NULLIF(checkpoint_json, 'null'), '{}'), "
                "'$.closed_to_input', json('true')) WHERE job_id = ? AND profile_user_id = ? AND session_id = ? "
                "AND capability_source = 'subagent'", (job_id, owner.profile_user_id, owner.session_id))

    def acknowledge_subagent_inputs(self, job_id: str, *, owner: HostJobOwner, source_ids: list[str]) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT checkpoint_json FROM host_jobs WHERE job_id = ? AND profile_user_id = ? "
                "AND session_id = ? AND capability_source = 'subagent'", (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None:
                return
            checkpoint = json.loads(row["checkpoint_json"] or "null") or {}
            for item in checkpoint.get("inputs", []):
                if item["source_id"] in source_ids:
                    item["consumed"] = True
            connection.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                               (json.dumps(checkpoint, ensure_ascii=False), job_id))

    def begin_subagent_deletion(self, agent_id: str, *, owner: HostJobOwner,
                               character_pack_id: str = "", channel: str = "") -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("SELECT * FROM host_jobs WHERE capability_source IN ('subagent', 'subagent_session') "
                "AND profile_user_id = ? AND session_id = ? AND character_pack_id = ? AND channel = ? "
                "AND json_extract(payload_json, '$.child_session_id') = ? ORDER BY sequence ASC",
                (owner.profile_user_id, owner.session_id, character_pack_id, channel, agent_id)).fetchall()
            if not rows:
                return {"ok": False, "reason": "subagent_not_found"}
            if all(row["subagent_deleted_at"] for row in rows):
                return {"ok": True, "status": "deleted"}
            if any(row["status"] in {"queued", "running", "paused"} for row in rows):
                return {"ok": False, "reason": "subagent_stop_before_delete"}
            if any(not _report_settled(row) for row in rows):
                return {"ok": False, "reason": "subagent_report_not_consumed"}
            connection.executemany("UPDATE host_jobs SET subagent_deleting = 1 WHERE job_id = ?",
                                   [(row["job_id"],) for row in rows])
            if channel == "desktop_pet":
                close_subagent_memberships_in_tx(
                    connection,
                    profile_user_id=owner.profile_user_id,
                    session_id=owner.session_id,
                    character_pack_id=character_pack_id,
                    agent_id=agent_id,
                    now_ms=int(float(self._clock()) * 1000),
                )
        return {"ok": True, "status": "deleting"}

    def finish_subagent_deletion(self, agent_id: str, *, owner: HostJobOwner) -> None:
        with self._connect() as connection:
            connection.execute("UPDATE host_jobs SET subagent_deleted_at = ?, subagent_deleting = 0, subagent_delete_ids_json = '[]' "
                "WHERE capability_source IN ('subagent', 'subagent_session') AND profile_user_id = ? AND session_id = ? "
                "AND json_extract(payload_json, '$.child_session_id') = ? AND subagent_deleting = 1",
                (max(0.001, float(self._clock())), owner.profile_user_id, owner.session_id, agent_id))
