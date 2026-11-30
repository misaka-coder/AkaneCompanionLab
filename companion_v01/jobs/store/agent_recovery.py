"""Agent model recovery on the original job/checkpoint, never a second queue."""
from __future__ import annotations

import json
import math
import re
from typing import Any

from companion_v01.jobs.contracts import HostJobOwner, _json_artifacts, _json_value, _sha256_text


RECOVERY_KEY = "agent_model_recovery"
MANUAL_REASONS = frozenset({
    "host_restart", "route_unavailable", "route_changed", "project_unavailable",
    "project_changed", "anchors_unavailable", "recovery_unsupported",
    "episode_exhausted", "partial_not_resumable", "manual_required",
    "route_identity_unverifiable", "model_route_changed", "clock_discontinuity",
    "retry_after_exceeds_episode", "user_paused",
    "goal_authority_changed",
    "execution_unknown",
})
_STAGES = {"staged", "waiting_service", "manual_required", "cleared"}
_COUNTERS = {"actual_requests", "transport_failures", "timeout_failures",
             "timeout_followup_requests", "format_repairs", "compatibility_adjustments"}
_FAILURE_KINDS = {"timeout", "connection", "http_status", "json_decode", "unknown",
                  "request_observer_rejected", "native_tools_unsupported", "budget_exhausted", "cancelled"}
_ERROR_CODES = {"insufficient_quota", "billing_hard_limit_reached", "quota_exceeded", "credit_balance_too_low",
                "rate_limit_exceeded", "rate_limit_error", "overloaded_error", "server_error", "internal_error",
                "invalid_request_error", "invalid_argument", "model_not_found", "context_length_exceeded",
                "permission_denied", "authentication_error"}
_HANDOFF_REASONS = {"budget_exhausted", "timeout_allowance_exhausted", "wait_exceeds_budget",
                    "partial_not_resumable", "cancelled", "no_failure_fact", "quota_or_billing",
                    "non_retryable_failure", "temporary_failure"}
_REFERENCE = re.compile(r"[A-Za-z0-9_.:\-]{0,200}\Z")


def _number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _integer(value: Any) -> bool:
    return type(value) is int and value >= 0


def _reference(value: Any) -> bool:
    return isinstance(value, str) and bool(_REFERENCE.fullmatch(value)) and not value.lower().startswith(("sk-", "bearer:"))


def _fields(value: Any, allowed: set[str]) -> bool:
    return isinstance(value, dict) and not (value.keys() - allowed)


def _safe_budget(value: Any) -> bool:
    if not _fields(value, _COUNTERS | {"window_s", "max_requests", "include_first", "elapsed_s", "remaining_s"}):
        return False
    return all(type(item) is bool if key == "include_first" else
               _integer(item) if key in _COUNTERS | {"max_requests"} else _number(item)
               for key, item in value.items())


def _add_recovery_counts(totals: dict, budget: dict) -> dict:
    return {key: int(totals.get(key, 0)) + int(budget.get(key, 0)) for key in sorted(_COUNTERS)}


def _safe_goal_ref(value: Any) -> bool:
    if value == {}:
        return True
    keys = {"goal_id", "revision", "generation", "actor", "coordinates"}
    if not _fields(value, keys) or set(value) != keys:
        return False
    if (not _reference(value["goal_id"]) or not value["goal_id"]
            or not _integer(value["revision"]) or value["revision"] < 1
            or not _reference(value["generation"]) or not _reference(value["actor"])):
        return False
    coordinates = value["coordinates"]
    names = {"profile_user_id", "session_id", "character_pack_id"}
    return (_fields(coordinates, names) and set(coordinates) == names
            and all(_reference(item) for item in coordinates.values())
            and bool(coordinates["profile_user_id"]) and bool(coordinates["session_id"]))


def _safe_business(value: Any) -> bool:
    try:
        return _safe_business_fields(value)
    except (TypeError, ValueError, OverflowError):
        return False


def _safe_business_fields(value: Any) -> bool:
    """Reject unknown fields rather than persisting arbitrary provider/runtime data."""
    if not _fields(value, {"anchors", "route_ref", "project_ref", "goal_ref", "episode", "handoff", "next_attempt_at", "retry_after_at", "recovery_totals"}):
        return False
    totals = value.get("recovery_totals", {})
    if not _fields(totals, _COUNTERS) or any(not _integer(item) for item in totals.values()):
        return False
    if not _safe_goal_ref(value.get("goal_ref", {})):
        return False
    for key in ("next_attempt_at", "retry_after_at"):
        if key in value and not _number(value[key]):
            return False
    for key in ("route_ref", "project_ref"):
        if key in value and not _reference(value[key]):
            return False
    anchors = value.get("anchors", {})
    if not _fields(anchors, {"input_source_id", "turn_id"}) or any(not _reference(v) for v in anchors.values()):
        return False
    episode = value.get("episode", {})
    if not _fields(episode, _COUNTERS | {"started_at", "probe_index"}):
        return False
    if any(not (_number(v) if k == "started_at" else _integer(v)) for k, v in episode.items()):
        return False
    handoff = value.get("handoff")
    if not _fields(handoff, {"version", "action", "eligible_for_defer", "reason", "logical_request_id", "failure", "budget", "partial"}):
        return False
    local_gate = handoff.get("version") == 2
    if (type(handoff.get("version")) is not int or handoff["version"] not in {1, 2}
            or handoff.get("action") not in {"retry", "finish"}
            or type(handoff.get("eligible_for_defer")) is not bool
            or handoff.get("reason") not in (_HANDOFF_REASONS if not local_gate else {"service_cooldown"})
            or not _reference(handoff.get("logical_request_id", ""))):
        return False
    partial = handoff.get("partial")
    if (not _fields(partial, {"presented", "resumable"}) or set(partial) != {"presented", "resumable"}
            or any(type(v) is not bool for v in partial.values())):
        return False
    budget = handoff.get("budget")
    if not _safe_budget(budget):
        return False
    failure = handoff.get("failure")
    if local_gate:
        from ...model_runtime.cooldown import valid_cooldown_snapshot
        return (valid_cooldown_snapshot(failure) and handoff.get("action") == "finish"
                and handoff.get("eligible_for_defer") is True
                and partial == {"presented": False, "resumable": False}
                and _json_value(value) is not None)
    if failure is not None:
        numeric = {"retry_after_s", "received_at", "response_elapsed_s", "first_output_elapsed_s",
                   "last_progress_elapsed_s", "elapsed_s"}
        if not _fields(failure, numeric | {"kind", "status_code", "error_code", "timeout_phase", "compatibility"}):
            return False
        if failure.get("kind") not in _FAILURE_KINDS:
            return False
        if any(v is not None and not _number(v) for k, v in failure.items() if k in numeric):
            return False
        status = failure.get("status_code")
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            return False
        if failure.get("error_code") not in _ERROR_CODES | {None}:
            return False
        if failure.get("timeout_phase") not in {None, "connect", "read", "write", "pool", "total", "first_output",
                                               "progress", "first_response", "protocol_idle", "stream_idle"}:
            return False
        if failure.get("compatibility") not in {None, "stream_unsupported"}:
            return False
    return _json_value(value) is not None


def _checkpoint(row: Any) -> dict | None:
    try:
        value = json.loads(row["checkpoint_json"] or "null")
    except (ValueError, TypeError):
        return None
    return {} if value is None else value if isinstance(value, dict) else None


def _can_defer(recovery: dict) -> bool:
    from companion_v01.model_runtime.failures import ModelFailure
    from companion_v01.model_runtime.retry import is_transient_failure
    handoff = recovery["handoff"]
    failure = handoff.get("failure") or {}
    if handoff.get("version") == 2:
        from companion_v01.model_runtime.cooldown import valid_cooldown_snapshot
        return (valid_cooldown_snapshot(failure) and handoff["eligible_for_defer"] is True
                and handoff["action"] == "finish" and handoff["reason"] == "service_cooldown"
                and handoff["partial"] == {"presented": False, "resumable": False})
    return (handoff["eligible_for_defer"] and handoff["action"] == "finish"
            and handoff["reason"] in {"budget_exhausted", "timeout_allowance_exhausted", "wait_exceeds_budget"}
            and failure.get("kind") in {"connection", "timeout", "http_status"}
            and is_transient_failure(ModelFailure(**failure))
            and not handoff["partial"]["presented"] and not handoff["partial"]["resumable"])


def _due(recovery: dict, *bounds: float) -> float:
    failure = recovery["handoff"].get("failure") or {}
    server_due = (failure.get("received_at") or 0) + (failure.get("retry_after_s") or 0)
    return max(*bounds, recovery.get("next_attempt_at", 0), recovery.get("retry_after_at", 0),
               failure.get("next_attempt_at", 0), server_due)


def _recovery(checkpoint: dict | None) -> dict | None:
    try:
        return _recovery_fields(checkpoint)
    except (TypeError, ValueError, OverflowError):
        return None


def _recovery_fields(checkpoint: dict | None) -> dict | None:
    value = checkpoint.get(RECOVERY_KEY) if checkpoint is not None else None
    if not isinstance(value, dict):
        return None
    own_keys = {"kind", "version", "revision", "stage", "manual_reason", "last_continue_request", "last_accounted_logical_request_id", "last_probe_counted_attempt"}
    if (value.get("kind") != RECOVERY_KEY or type(value.get("version")) is not int or value["version"] != 1
            or not _integer(value.get("revision")) or value["revision"] < 1 or value.get("stage") not in _STAGES
            or value.get("manual_reason", "") not in MANUAL_REASONS | {""}):
        return None
    request = value.get("last_continue_request")
    if (not _reference(value.get("last_accounted_logical_request_id", ""))
            or not _integer(value.get("last_probe_counted_attempt", 0))):
        return None
    if request is not None:
        if (not _fields(request, {"request_id", "expected_attempts", "expected_revision", "revision", "status"})
                or not _reference(request.get("request_id")) or not request["request_id"]
                or any(not _integer(request.get(k)) for k in ("expected_attempts", "expected_revision", "revision"))
                or request.get("status") != "queued"):
            return None
    return value if _safe_business({k: v for k, v in value.items() if k not in own_keys}) else None


def validated_agent_recovery(job) -> dict | None:
    """Validate the exact immutable Job snapshot without a second state read."""
    checkpoint = job.checkpoint if isinstance(job.checkpoint, dict) else {}
    return _recovery(checkpoint)


class AgentRecoveryMixin:
    def handoff_agent_recovery_input(self, job_id, *, owner: HostJobOwner, source_id: str,
                                     expected_attempts: int, expected_revision: int):
        """Repair an already accepted human input stranded in a manual wait.

        The original caller snapshot is required; this never invents new input,
        replays the failed task, or restores an automatic goal grant.
        """
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id=? AND profile_user_id=? AND session_id=?",
                (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            checkpoint = _checkpoint(row) if row is not None else None
            if checkpoint is None:
                return self._agent_rejected()
            previous = checkpoint.get("recovery_input_handoff") or {}
            if previous.get("source_id") == source_id:
                return {"ok": True, "duplicate": True, "job_id": previous["job_id"], "status": "accepted"}
            recovery = _recovery(checkpoint)
            if row["attempts"] != expected_attempts or recovery is None or recovery["revision"] != expected_revision:
                return self._agent_rejected()
            item = next((item for item in checkpoint.get("inputs", [])
                         if item["source_id"] == source_id and not item.get("consumed")), None)
            result = self._handoff_agent_recovery_input(connection, row, checkpoint, item) if item else None
            return result or self._agent_rejected("agent_recovery_input_unavailable", "rejected")

    def _handoff_agent_recovery_input(self, connection, row, checkpoint, item):
        """One admission transaction: retire a drained failed run, preserve its mailbox."""
        recovery = _recovery(checkpoint)
        message = item.get("message") or {}
        snapshot = item.get("next_run") or {}
        if (row["capability_source"] != "subagent" or row["status"] != "paused" or row["control_state"] != "paused" or row["claim_token"]
                or row["lease_until"] or row["cancel_requested"] or row["scope_revoked_reason"]
                or row["subagent_deleted_at"] or row["subagent_deleting"] or checkpoint.get("closed_to_input")
                or recovery is None or recovery["stage"] != "manual_required"
                or recovery.get("manual_reason") == "user_paused"
                or message.get("sender_kind") != "human" or not message.get("message_id")
                or not (snapshot.get("payload", {}).get("execution_context") or {}).get("actor_stable_id")
                or not self._agent_is_head(connection, row)):
            return None
        latest = connection.execute(
            "SELECT checkpoint_json FROM host_jobs WHERE capability_source IN ('subagent','subagent_session') "
            "AND profile_user_id=? AND session_id=? AND character_pack_id=? AND channel=? "
            "AND json_extract(payload_json,'$.child_session_id')=json_extract(?,'$.child_session_id') "
            "ORDER BY sequence DESC LIMIT 1", (row["profile_user_id"], row["session_id"],
                row["character_pack_id"], row["channel"], row["payload_json"])).fetchone()
        latest_checkpoint = _checkpoint(latest)
        binding = latest_checkpoint.get("next_project_binding", latest_checkpoint.get("project_binding"))
        self._defer_subagent_input(connection, row, binding, item)
        successor = item["deferred_job_id"]
        next_row = connection.execute("SELECT checkpoint_json FROM host_jobs WHERE job_id=?", (successor,)).fetchone()
        next_checkpoint = _checkpoint(next_row)
        for pending in checkpoint.get("inputs", []):
            if not pending.get("consumed"):
                next_checkpoint["inputs"].append(dict(pending))
                pending.update(consumed=True, deferred_job_id=successor)
        now = float(self._clock())
        # A fresh human request starts immediately without inheriting the retired
        # run's local cooldown/backoff or stale Retry-After.
        connection.execute("UPDATE host_jobs SET checkpoint_json=?,available_at=? WHERE job_id=?",
            (_json_value(next_checkpoint), now, successor))
        checkpoint["closed_to_input"] = True
        checkpoint["recovery_input_handoff"] = {"source_id": item["source_id"], "job_id": successor}
        self._agent_save(connection, row, checkpoint, {**recovery, "stage": "cleared"}, now)
        connection.execute("UPDATE host_jobs SET status='failed',control_state='stopped',finished_at=?,updated_at=?, "
            "last_error=?,completion_mode='silent',completion_status='silent' WHERE job_id=?",
            (now, now, recovery.get("manual_reason") or recovery["handoff"]["reason"], row["job_id"]))
        return {"ok": True, "duplicate": False, "status": "accepted", "job_id": successor,
                "job_status": "queued", "control_state": "running", "reason": "agent_recovery_input_handoff"}

    def _agent_is_head(self, connection, row) -> bool:
        if row["capability_source"] != "subagent":
            return True
        head = self._subagent_head(connection, row)
        return head is not None and head["job_id"] == row["job_id"]

    def _agent_claim_allowed(self, connection, row) -> bool:
        if row["capability_source"] != "subagent":
            return True
        checkpoint = _checkpoint(row)
        if checkpoint is None:
            return False
        if RECOVERY_KEY in checkpoint:
            recovery = _recovery(checkpoint)
            if recovery is None or recovery["stage"] not in {"waiting_service", "cleared"}:
                return False
            if recovery["stage"] == "waiting_service" and not _can_defer(recovery):
                return False
        return (not row["subagent_deleted_at"] and not row["subagent_deleting"]
                and not row["cancel_requested"] and not row["scope_revoked_reason"]
                and row["control_state"] == "running" and self._agent_is_head(connection, row))

    def _agent_live(self, connection, row, token, attempts, now, *, allow_paused=False) -> bool:
        return (row is not None and row["capability_source"] == "subagent"
                and _integer(attempts) and row["attempts"] == attempts and bool(token)
                and row["status"] == "running" and row["claim_token"] == token
                and row["lease_until"] > now and row["control_state"] in ({"running", "paused"} if allow_paused else {"running"})
                and not row["cancel_requested"] and not row["scope_revoked_reason"]
                and not row["subagent_deleted_at"] and not row["subagent_deleting"]
                and self._agent_is_head(connection, row))

    @staticmethod
    def _agent_save(connection, row, checkpoint, recovery, now):
        previous = _recovery(checkpoint)
        revision = int(previous["revision"]) + 1 if previous else 1
        checkpoint_version = int(row["checkpoint_version"] or 0) + 1
        recovery = {**recovery, "revision": revision}
        checkpoint = {**checkpoint, RECOVERY_KEY: recovery}
        encoded = _json_value(checkpoint)
        connection.execute(
            "UPDATE host_jobs SET checkpoint_json = ?, checkpoint_version = ?, checkpoint_fingerprint = ?, "
            "checkpoint_updated_at = ?, updated_at = ? WHERE job_id = ? AND checkpoint_version = ?",
            (encoded, checkpoint_version, _sha256_text(encoded), now, now, row["job_id"], row["checkpoint_version"]))
        return revision

    def _agent_receipt(self, connection, job_id, *, status, reason):
        row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ?", (job_id,)).fetchone()
        recovery = _recovery(_checkpoint(row))
        return {"ok": True, "status": status, "reason": reason, "job_id": job_id,
                "revision": recovery["revision"] if recovery else 0, "execution_epoch": row["attempts"],
                "job": self._row_to_job(row)}

    @staticmethod
    def _agent_rejected(reason="agent_recovery_stale", status="stale"):
        return {"ok": False, "status": status, "reason": reason}

    def read_agent_recovery(self, job_id, *, owner: HostJobOwner):
        if not isinstance(owner, HostJobOwner):
            return self._agent_rejected("host_job_owner_required", "invalid")
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ? AND profile_user_id = ? AND session_id = ?",
                                     (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None or row["capability_source"] != "subagent":
                return self._agent_rejected("host_job_not_found", "unknown")
            checkpoint = _checkpoint(row)
            recovery = _recovery(checkpoint)
            if checkpoint is not None and RECOVERY_KEY not in checkpoint:
                return {**self._agent_receipt(connection, job_id, status=row["status"], reason="agent_recovery_absent"),
                        "recovery": {}}
            if recovery is None:
                return self._agent_rejected("agent_recovery_unsupported", "unsupported")
            return {**self._agent_receipt(connection, job_id, status=row["status"], reason="agent_recovery_read"),
                    "recovery": recovery}

    def stage_agent_recovery(self, job_id, *, claim_token, expected_attempts: int, checkpoint: dict):
        if not _safe_business(checkpoint):
            return self._agent_rejected("agent_recovery_checkpoint_invalid", "invalid")
        # Detach nested caller data before entering the durable transaction.
        checkpoint = json.loads(_json_value(checkpoint))
        if not _can_defer(checkpoint):
            return self._agent_rejected("agent_recovery_not_eligible", "rejected")
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not self._agent_live(connection, row, claim_token, expected_attempts, now):
                return self._agent_rejected()
            original = _checkpoint(row)
            if original is None or (RECOVERY_KEY in original and _recovery(original) is None):
                return self._agent_rejected("agent_recovery_unsupported", "unsupported")
            previous = _recovery(original)
            if previous and previous["stage"] == "staged":
                return self._agent_rejected("agent_recovery_already_staged", "conflict")
            recovery = {**checkpoint, "kind": RECOVERY_KEY, "version": 1, "stage": "staged"}
            totals = dict((previous or {}).get("recovery_totals") or {})
            logical_id = checkpoint["handoff"].get("logical_request_id", "")
            if previous is None or previous.get("last_accounted_logical_request_id") != logical_id:
                totals = _add_recovery_counts(totals, checkpoint["handoff"]["budget"])
            recovery.update(recovery_totals=totals, last_accounted_logical_request_id=logical_id,
                            last_probe_counted_attempt=int((previous or {}).get("last_probe_counted_attempt", 0)))
            if previous and "last_continue_request" in previous:
                recovery["last_continue_request"] = previous["last_continue_request"]
            self._agent_save(connection, row, original, recovery, now)
            return self._agent_receipt(connection, job_id, status="staged", reason="agent_recovery_staged")

    def release_agent_recovery(self, job_id, *, claim_token, expected_attempts: int,
                               expected_revision: int, available_at: float, manual_reason: str = "", artifacts: tuple = ()):
        artifacts_json = _json_artifacts(artifacts)
        if artifacts_json is None:
            return self._agent_rejected("host_job_artifacts_not_json_safe", "invalid")
        if (not _number(available_at) or not isinstance(manual_reason, str) or manual_reason not in MANUAL_REASONS | {""}
                or not _integer(expected_revision)):
            return self._agent_rejected("agent_recovery_release_invalid", "invalid")
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not self._agent_live(connection, row, claim_token, expected_attempts, now,
                                    allow_paused=manual_reason == "user_paused"):
                return self._agent_rejected()
            checkpoint = _checkpoint(row)
            recovery = _recovery(checkpoint)
            if (recovery is None or recovery["revision"] != expected_revision
                    or recovery["stage"] != "staged"):
                return self._agent_rejected()
            due = _due(recovery, now, available_at)
            status = "paused" if manual_reason else "queued"
            merged_artifacts, seen = [], set()
            for item in [*json.loads(row["artifacts_json"] or "[]"), *json.loads(artifacts_json)]:
                key = "handle:" + str(item["handle"]) if item.get("handle") else "value:" + _json_value(item)
                if key not in seen:
                    seen.add(key)
                    merged_artifacts.append(item)
            self._agent_save(connection, row, checkpoint,
                             {**recovery, "stage": "manual_required" if manual_reason else "waiting_service",
                              "manual_reason": manual_reason, "next_attempt_at": due}, now)
            connection.execute("UPDATE host_jobs SET status = ?, control_state = ?, available_at = ?, "
                               "lease_until = 0, claim_token = '', claimed_by = '', artifacts_json = ?, updated_at = ? WHERE job_id = ?",
                               (status, "paused" if manual_reason else "running", due, _json_artifacts(merged_artifacts), now, job_id))
            return self._agent_receipt(connection, job_id, status=status, reason="agent_recovery_released")

    def mark_agent_recovery_manual(self, job_id, *, owner: HostJobOwner, expected_attempts: int,
                                   expected_revision: int, reason: str):
        if (not isinstance(owner, HostJobOwner) or not isinstance(reason, str) or reason not in MANUAL_REASONS
                or not _integer(expected_attempts) or not _integer(expected_revision)):
            return self._agent_rejected("agent_recovery_manual_invalid", "invalid")
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ? AND profile_user_id = ? AND session_id = ?",
                                     (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if (row is None or row["capability_source"] != "subagent" or row["status"] not in {"queued", "paused"}
                    or row["attempts"] != expected_attempts
                    or row["claim_token"] or row["cancel_requested"] or row["scope_revoked_reason"]
                    or row["subagent_deleted_at"] or row["subagent_deleting"] or not self._agent_is_head(connection, row)):
                return self._agent_rejected()
            checkpoint = _checkpoint(row)
            recovery = _recovery(checkpoint)
            if recovery is None or recovery["stage"] not in {"waiting_service", "manual_required"}:
                return self._agent_rejected("agent_recovery_unsupported", "unsupported")
            if recovery["revision"] != expected_revision:
                return self._agent_rejected()
            self._agent_save(connection, row, checkpoint, {**recovery, "stage": "manual_required", "manual_reason": reason}, now)
            connection.execute("UPDATE host_jobs SET status = 'paused', control_state = 'paused' WHERE job_id = ?", (job_id,))
            return self._agent_receipt(connection, job_id, status="paused", reason="agent_recovery_manual_required")

    def continue_agent_recovery(self, job_id, *, owner: HostJobOwner, expected_attempts: int,
                               expected_revision: int, request_id: str):
        if (not isinstance(owner, HostJobOwner) or not _reference(request_id) or not request_id or not _integer(expected_attempts)
                or not _integer(expected_revision)):
            return self._agent_rejected("agent_recovery_continue_invalid", "invalid")
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ? AND profile_user_id = ? AND session_id = ?",
                                     (job_id, owner.profile_user_id, owner.session_id)).fetchone()
            if row is None or row["capability_source"] != "subagent":
                return self._agent_rejected("host_job_not_found", "unknown")
            checkpoint = _checkpoint(row)
            recovery = _recovery(checkpoint)
            if recovery is None:
                return self._agent_rejected("agent_recovery_unsupported", "unsupported")
            previous = recovery.get("last_continue_request", {})
            if previous.get("request_id") == request_id:
                if (previous["expected_attempts"] != expected_attempts or previous["expected_revision"] != expected_revision):
                    return self._agent_rejected("agent_recovery_request_collision", "conflict")
                # Replay the original receipt, not a new transition or current claim.
                return {"ok": True, "status": previous["status"], "reason": "agent_recovery_continued",
                        "job_id": job_id, "revision": previous["revision"], "execution_epoch": expected_attempts}
            if (row["status"] != "paused" or row["control_state"] != "paused" or row["claim_token"]
                    or row["cancel_requested"] or row["scope_revoked_reason"] or row["subagent_deleted_at"]
                    or row["subagent_deleting"] or row["attempts"] != expected_attempts
                    or recovery["revision"] != expected_revision or recovery["stage"] not in {"manual_required", "waiting_service"}
                    or not self._agent_is_head(connection, row)):
                return self._agent_rejected()
            if not _can_defer(recovery):
                return self._agent_rejected("agent_recovery_not_eligible", "rejected")
            revision = recovery["revision"] + 1
            recovery = {**recovery, "stage": "waiting_service", "manual_reason": "",
                        "last_continue_request": {"request_id": request_id, "expected_attempts": expected_attempts,
                            "expected_revision": expected_revision, "revision": revision, "status": "queued"}}
            self._agent_save(connection, row, checkpoint, recovery, now)
            # Manual continue never shortens a persisted Retry-After/next probe.
            due = _due(recovery, now, row["available_at"])
            connection.execute("UPDATE host_jobs SET status = 'queued', control_state = 'running', available_at = ? WHERE job_id = ?",
                               (due, job_id))
            return {"ok": True, "status": "queued", "reason": "agent_recovery_continued", "job_id": job_id,
                    "revision": revision, "execution_epoch": expected_attempts}

    def clear_agent_recovery(self, job_id, *, claim_token, expected_attempts: int, expected_revision: int,
                             budget_snapshot: dict | None = None):
        if budget_snapshot is not None and not _safe_budget(budget_snapshot):
            return self._agent_rejected("agent_recovery_budget_invalid", "invalid")
        now = float(self._clock())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM host_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if (not self._agent_live(connection, row, claim_token, expected_attempts, now)
                    or not _integer(expected_revision)):
                return self._agent_rejected()
            checkpoint = _checkpoint(row)
            recovery = _recovery(checkpoint)
            if recovery is None:
                return self._agent_rejected("agent_recovery_unsupported", "unsupported")
            if recovery["revision"] != expected_revision or recovery["stage"] == "cleared":
                return self._agent_rejected()
            if budget_snapshot is not None and recovery.get("last_probe_counted_attempt") != row["attempts"]:
                recovery = {**recovery, "last_probe_counted_attempt": row["attempts"],
                            "recovery_totals": _add_recovery_counts(recovery.get("recovery_totals") or {}, budget_snapshot)}
            self._agent_save(connection, row, checkpoint, {**recovery, "stage": "cleared", "manual_reason": ""}, now)
            return self._agent_receipt(connection, job_id, status="cleared", reason="agent_recovery_cleared")

    def _invalidate_agent_recovery(self, connection, row, *, now):
        """Control changes invalidate a staged release, including pause/resume ABA."""
        checkpoint = _checkpoint(row)
        recovery = _recovery(checkpoint)
        if row["capability_source"] == "subagent" and recovery is not None:
            self._agent_save(connection, row, checkpoint, recovery, now)

    @staticmethod
    def _transition_agent_recovery(connection, row, *, now, stage, manual_reason=""):
        checkpoint = _checkpoint(row)
        recovery = _recovery(checkpoint)
        if row["capability_source"] == "subagent" and recovery is not None:
            AgentRecoveryMixin._agent_save(connection, row, checkpoint,
                {**recovery, "stage": stage, "manual_reason": manual_reason}, now)

    @staticmethod
    def _agent_control_matches(row, *, expected_attempts=None, expected_recovery_revision=None):
        if expected_attempts is not None and (not _integer(expected_attempts) or row["attempts"] != expected_attempts):
            return False
        if expected_recovery_revision is not None:
            if not _integer(expected_recovery_revision):
                return False
            # Unsupported recovery records remain explicitly stoppable;
            # compare their saved revision without authorizing execution.
            checkpoint = _checkpoint(row)
            recovery = checkpoint.get(RECOVERY_KEY) if checkpoint is not None else None
            revision = recovery.get("revision", 0) if isinstance(recovery, dict) else 0
            if not _integer(revision) or revision != expected_recovery_revision:
                return False
        return True

    @staticmethod
    def _agent_cooperative_resume_allowed(row, *, running_pause, expected_attempts, expected_recovery_revision, now):
        recovery = _recovery(_checkpoint(row))
        return (running_pause and expected_attempts is not None and expected_recovery_revision is not None
                and recovery is not None and recovery["stage"] in {"waiting_service", "cleared"}
                and row["status"] == "running" and row["control_state"] == "paused"
                and bool(row["claim_token"]) and row["lease_until"] > now and not row["cancel_requested"]
                and not row["scope_revoked_reason"] and not row["subagent_deleted_at"] and not row["subagent_deleting"]
                and row["recovery_state"] != "unknown")

    @staticmethod
    def _agent_recovery_requires_continue(row):
        checkpoint = _checkpoint(row)
        if row["capability_source"] != "subagent" or checkpoint is not None and RECOVERY_KEY not in checkpoint:
            return False
        recovery = _recovery(checkpoint)
        return (recovery is None or recovery["stage"] != "cleared" or row["recovery_state"] == "unknown"
                or row["status"] == "running" and row["control_state"] == "paused")
