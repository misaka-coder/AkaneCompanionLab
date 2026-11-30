"""Persist working-session ownership on ordinary tool and process jobs.

The job owner remains the real parent conversation. Only the completion and
control destination changes; no model object or private prompt is persisted.
"""
from dataclasses import asdict

from companion_v01.agent.contracts import AgentSessionScope


def session_payload(context, *, goal_service=None):
    scope = context.agent_session
    payload = {"agent_session": asdict(scope)} if scope is not None else {}
    # This is a captured relation, not an execution grant or proof that a Job
    # advances a goal. Only the host service and this Agent's own coordinates
    # supply it; request_context/model arguments cannot declare a relationship.
    if goal_service is not None:
        try:
            goal = goal_service.get_current(**context.memory_coordinates)
        except Exception:
            payload["goal_ref"] = {"relation": "current_goal_at_admission", "state": "unavailable"}
        else:
            if goal and goal["status"] not in {"complete", "cancelled"}:
                payload["goal_ref"] = {"relation": "current_goal_at_admission", "state": "captured",
                    "goal_id": goal["goal_id"], "revision": goal["revision"], "status": goal["status"]}
    return payload


def restore_session(job):
    value = job.payload.get("agent_session")
    if value is None:
        return None
    # Only these retired activity settings occur in pre-upgrade Jobs. Unknown
    # fields still fail normally; activity_kind keeps late results in history.
    scope = AgentSessionScope(**{key: item for key, item in value.items() if key not in {
        "activity_read_only", "activity_duration_seconds", "activity_timing_key", "initiative_decision_id"}})
    if scope.parent_coordinates != {
        "profile_user_id": job.owner.profile_user_id,
        "session_id": job.owner.session_id,
        "character_pack_id": job.character_pack_id,
    }:
        raise ValueError("agent_job_scope_mismatch")
    return scope


def control_coordinates(context):
    scope = context.agent_session
    return (scope.agent_id, scope.agent_id) if scope else (context.profile_user_id, context.session_id)


def invocation_key(agent_id, invocation_id):
    """Shared Jobs owner, distinct effect identity for each persistent Agent."""
    return f"{agent_id}:{invocation_id}" if agent_id else invocation_id
