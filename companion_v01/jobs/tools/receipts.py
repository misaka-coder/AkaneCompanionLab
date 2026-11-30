"""Original accepted, rejected and registered-failure tool receipts."""
from __future__ import annotations

from typing import Any

from capcore import CapabilityResult

from companion_v01.jobs.contracts import HostJob
from companion_v01.tools.contracts import ToolExecutionResult


def _program_capability_result(
    context: Any,
    *,
    is_error: bool,
    status: str,
    reason: str = "",
    content: dict[str, Any],
) -> CapabilityResult | None:
    if getattr(context, "result_consumer", "model") != "program":
        return None
    if is_error:
        return CapabilityResult(
            is_error=True,
            status=status,
            reason=reason,
            content=content,
        )
    return CapabilityResult(
        is_error=False,
        status=status,
        reason=reason,
        content=content,
        value=content,
    )


def _job_accepted_result(
    capability_id: str,
    *,
    job_id: str,
    duplicate: bool,
    job_status: str,
    control_state: str = "",
    followup_default: str = "none",
    task_ref: str = "",
    context: Any = None,
) -> ToolExecutionResult:
    status = str(job_status or "queued").strip().lower()
    control = str(control_state or ("paused" if status == "paused" else "running")).strip().lower()
    reference = task_ref or job_id
    payload = {
        "status": "accepted",
        "task_ref": reference,
        "job_id": job_id,
        "job_status": status,
        "control_state": control,
        "duplicate": bool(duplicate),
    }
    return ToolExecutionResult(
        tool_type=capability_id,
        capability_result=_program_capability_result(
            context,
            is_error=False,
            status="accepted",
            content=payload,
        ),
        stream_events=[{
            "type": "background_job_accepted",
            "tool_type": capability_id,
            "status": "accepted",
            "job_id": job_id,
            "task_ref": reference,
            "job_status": status,
            "control_state": control,
            "duplicate": bool(duplicate),
        }],
        followup_context=(f"task_ref={task_ref}" if task_ref else f"job_id={job_id}") + f"; status={status}" + ("; duplicate=true" if duplicate else ""),
        state_updates={
            "capability_execution": {
                "tool_type": capability_id,
                "status": "accepted",
                "job_id": job_id,
                "task_ref": reference,
                "job_status": status,
                "control_state": control,
                "followup_default": followup_default,
            }
        },
    )


def _job_failure_result(capability_id: str, reason: str, *, context: Any = None) -> ToolExecutionResult:
    safe_reason = str(reason or "host_job_unavailable")[:160]
    payload = {"status": "failed", "reason": safe_reason, "executed": False}
    return ToolExecutionResult(
        tool_type=capability_id,
        capability_result=_program_capability_result(
            context,
            is_error=True,
            status="failed",
            reason=safe_reason,
            content=payload,
        ),
        stream_events=[{
            "type": "background_job_rejected",
            "tool_type": capability_id,
            "status": "failed",
            "reason": safe_reason,
        }],
        followup_context=(
            f"<tool_use_error>后台任务未登记，尚未开始：{safe_reason}。</tool_use_error>"
        ),
        state_updates={
            "capability_execution": {
                "tool_type": capability_id,
                "status": "failed",
                "reason": safe_reason,
            }
        },
    )


def _registered_failure_result(
    capability_id: str, *, job_id: str, job: HostJob | None, reason: str, context: Any = None,
) -> ToolExecutionResult:
    """Keep registration identity and observable state after admission failed."""
    status = job.status if job is not None else "unknown"
    control = job.control_state if job is not None else "unknown"
    safe_reason = str(reason or "host_job_schedule_failed")[:160]
    fields = {"job_id": job_id, "job_status": status, "control_state": control,
              "reason": safe_reason}
    payload = {"status": "failed", **fields}
    return ToolExecutionResult(
        tool_type=capability_id,
        capability_result=_program_capability_result(
            context,
            is_error=True,
            status="failed",
            reason=safe_reason,
            content=payload,
        ),
        stream_events=[{"type": "background_job_rejected", "tool_type": capability_id,
                        "status": "failed", **fields}],
        followup_context=(
            f"<tool_use_error>调度未确认：{safe_reason}；job_id={job_id}；status={status}。"
            "先查询该任务，不要重复启动。</tool_use_error>"
        ),
        state_updates={"capability_execution": {"tool_type": capability_id, "status": "failed", **fields}},
    )
