"""Associate HostJob completion inputs with conversation identity and batches."""
from __future__ import annotations
import copy
import hashlib
import json
import math
from typing import Any, Mapping
from companion_v01.jobs.contracts import HostJob, HostJobOwner
from .intents import HostJobTurnIntent
from companion_v01.conversation.inbox.contracts import SessionInboxItem
from companion_v01.conversation.queues.contracts import SessionWorkError


def load_completion_jobs(engine, items):
    store = getattr(engine, "job_store", None)
    if store is None or not items:
        return []
    if not all(completion_batch_key(item) for item in items):
        # Old Shell jobs without origin IDs are never guessed into a batch,
        # but their genuine singleton envelope still shares the query receipt.
        event = items[0].payload.get("turn_payload", {}).get("plugin_external_event", {})
        if len(items) != 1 or event.get("source") != "host.jobs":
            return []
    jobs = []
    for item in items:
        fields = item.payload["turn_payload"]["plugin_external_event"]["data"]
        job = store.get(fields["job_id"], owner=HostJobOwner(item.profile_user_id, item.session_id))
        if job is None or job.completion_event_id != item.source_event_id or job.turn_id != fields.get("origin_turn_id", ""):
            raise SessionWorkError("host_job_completion_identity_mismatch")
        jobs.append(job)
    return jobs


def completion_metadata(request: HostJobTurnIntent, resolved: Mapping[str, str]) -> dict[str, Any]:
    if not isinstance(request, HostJobTurnIntent):
        return {}
    if request.source != "host.jobs" or request.event_type not in {
        "job.succeeded",
        "job.failed",
        "job.cancelled",
    }:
        return {}
    fields = request.data
    job_id = fields.get("job_id", "")
    origin = fields.get("origin_turn_id", "")
    if not job_id or not origin or request.idempotency_key != f"job-completed:{job_id}":
        return {}
    return {"origin_turn_id": origin, "context": dict(resolved)}


def completion_timestamp(request: HostJobTurnIntent, fallback: int) -> int:
    if request.source == "host.jobs":
        try:
            value = float(request.data.get("finished_at", ""))
            if math.isfinite(value) and value > 0:
                return int(value)
        except (TypeError, ValueError, OverflowError):
            pass
    return fallback


def completion_input_fingerprint(request: HostJobTurnIntent, resolved: Mapping[str, str]) -> str:
    """Idempotency covers immutable facts/authority, not transient instructions.

    The inbox retains the first admitted payload. A retry cannot replace its model,
    presentation, or context snapshot by changing these non-identity fields.
    """
    if not completion_metadata(request, resolved):
        return ""
    identity = {
        "context": dict(resolved),
        "event_type": request.event_type,
        "source": request.source,
        "data": request.data,
        "memory_mode": request.memory_mode,
        "presentation_mode": request.presentation_mode,
        "presentation_prefix": request.presentation_prefix,
        "presentation_suffix": request.presentation_suffix,
        "strip_addresses": request.strip_leading_addresses,
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def completion_batch_key(item: SessionInboxItem) -> str:
    metadata = item.payload.get("host_completion")
    payload = item.payload.get("turn_payload")
    if item.kind != "turn" or not isinstance(metadata, dict) or not metadata or not isinstance(payload, dict):
        return ""
    if payload.get("turn_kind") != "plugin_event":
        return ""
    event = payload.get("plugin_external_event")
    if (
        not isinstance(event, dict)
        or event.get("source") != "host.jobs"
        or event.get("event_type")
        not in {
            "job.succeeded",
            "job.failed",
            "job.cancelled",
        }
    ):
        return ""
    fields = event.get("data")
    if not isinstance(fields, dict) or not fields.get("origin_turn_id"):
        return ""
    if metadata.get("origin_turn_id") != fields["origin_turn_id"]:
        return ""
    if item.source_event_id != f"job-completed:{fields.get('job_id', '')}":
        return ""
    # Compare the *whole* remaining execution/presentation context. New routing
    # or authorization fields automatically become fences, not silent omissions.
    context = copy.deepcopy(payload)
    for key in (
        "message",
        "memory_message",
        "timestamp",
        "source_message_id",
        "memory_idempotency_key",
        "plugin_external_event",
    ):
        context.pop(key, None)
    delivery = context.get("qq_delivery_context")
    if isinstance(delivery, dict):
        for key in ("clean_message", "raw_message", "source_message_id"):
            delivery.pop(key, None)
    material = [item.source, item.session_key, item.profile_user_id, item.session_id, metadata, context]
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def host_job_completion_request(job: HostJob) -> HostJobTurnIntent:
    """Project one durable Job terminal fact into the normal Agent turn path."""

    status = str(job.status or "failed").strip().lower()
    succeeded = status == "succeeded"
    summary = str(job.result_summary or "").strip()[:4_000 if job.capability_source == "subagent" else 3_000]
    error = str(job.last_error or "").strip()[:500]
    handles = [
        str(item.get("handle") or "").strip()
        for item in job.artifacts
        if isinstance(item, dict) and str(item.get("handle") or "").strip()
    ]
    handle_text = ", ".join(handles)[:2_000]
    delivery_requests = ", ".join(
        f"{item['handle']}={item['delivery_mode']}"
        for item in job.artifacts
        if isinstance(item, dict)
        and item.get("handle")
        and item.get("send_to_user") is True
        and item.get("delivery_mode") in ("file", "voice", "both")
    )[:2_000]
    fields: list[tuple[str, str]] = [
        ("job_id", job.job_id),
        ("capability_id", job.capability_id),
        ("status", status),
        ("finished_at", str(job.finished_at)),
    ]
    if job.turn_id:
        fields.append(("origin_turn_id", job.turn_id))
    agent_id = str(job.payload.get("child_session_id") or "") if job.capability_source == "subagent" else ""
    if agent_id:
        fields.append(("agent_id", agent_id))
    if job.tool_call_id:
        fields.append(("tool_call_id", job.tool_call_id))
    task_directory = str(job.payload.get("working_directory") or "").strip()
    if task_directory:
        fields.append(("task_working_directory", task_directory))
    if summary:
        fields.append(("result_summary", summary))
    if handle_text:
        fields.append(("artifact_handles", handle_text))
        fields.append(("artifact_delivery_status", "available_not_delivered"))
        if delivery_requests:
            fields.append(("artifact_delivery_requests", delivery_requests))
        hashes = ", ".join(
            f"{item['handle']}={item['sha256']}"
            for item in job.artifacts
            if isinstance(item, dict) and item.get("handle") and item.get("sha256")
        )[:2_000]
        if hashes:
            fields.append(("artifact_sha256", hashes))
    if error:
        fields.append(("error", error))
    lines = [
        f"后台任务 {job.capability_id} 已{'完成' if succeeded else '结束'}。",
        f"job_id: {job.job_id}",
        f"status: {status}",
    ]
    if agent_id:
        lines.append(f"agent_id: {agent_id}")
    if summary:
        lines.append(f"结果摘要：{summary}")
    if task_directory:
        lines.append(f"该任务的执行目录：{task_directory}（不是切换当前会话的工作目录）。")
    if handle_text:
        lines.append(f"可用产物：{handle_text}")
        lines.append("这些产物已登记但尚未由本完成事件确认发送；需要交付时使用当前渠道的正常发送能力。")
        if delivery_requests:
            lines.append(
                f"原任务请求的交付形式：{delivery_requests}。这是发送意图，不是已发送状态；通过正常渠道发送能力完成交付。"
            )
    if error:
        lines.append(f"失败原因：{error}")
    return HostJobTurnIntent(
        message="\n".join(lines),
        data={key: value for key, value in fields},
        source="host.jobs",
        event_type=f"job.{status}",
        conversation_ref=job.delivery_target,
        trace_id=job.completion_event_id,
        idempotency_key=job.completion_event_id,
        memory_mode=job.memory_mode,
    )
