"""Projection and execution checks for completed Jobs across durable channels.

Execution and ownership stay in HostJobStore. The session inbox freezes a
bounded envelope at claim time; this module neither schedules jobs nor sends
artifacts. Processing receipts stay in the existing Job store; turn controls
stay in the coordinator. Plugin-authored notices are not batchable here.
"""

from __future__ import annotations

from ...conversation.job_completions import load_completion_jobs, completion_batch_key
from companion_v01.jobs.completions.delivery import job_delivery_events, record_completion_processing

import copy
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any

from companion_v01.conversation.inbox.contracts import SessionInboxItem
from companion_v01.conversation.queues.contracts import SessionWorkError
from companion_v01.tools.results.continuation import job_followup


@dataclass
class CompletionTurn:
    payload: dict
    prepared_frame: dict | None
    jobs: tuple
    model_job_ids: frozenset
    store: Any

    def _current(self, job):
        current = self.store.get(job.job_id, owner=job.owner)
        if current is None or current.completion_event_id != job.completion_event_id:
            raise SessionWorkError("host_job_completion_identity_mismatch")
        return current

    def model_scope_revoked(self):
        return any(current.scope_revoked_reason or current.cancel_requested
            for job in self.jobs if job.job_id in self.model_job_ids
            for current in (self._current(job),))

    def direct_jobs(self):
        return [self._current(job) for job in self.jobs if job.job_id not in self.model_job_ids]

    def direct_events(self, *, job_ids=None):
        return [event for job in self.jobs if job.job_id not in self.model_job_ids
                and (job_ids is None or job.job_id in job_ids)
                for event in job_delivery_events(self._current(job))]

    def allows_file_target(self, target, *, job_ids=None):
        generated_id = str(target.get("generated_id") or "")
        owners = [job for job in self.jobs if job.job_id not in self.model_job_ids
                  and (job_ids is None or job.job_id in job_ids)
                  and any(event["generated_file"].get("generated_id") == generated_id
                          for event in job_delivery_events(job))]
        return not owners or any(
            event["generated_file"].get("generated_id") == generated_id
            for job in owners for event in job_delivery_events(self._current(job)))

    @contextmanager
    def processing(self, coordinator, token, *, model_only=False):
        with coordinator.execution_scope(token, cancelled=self.model_scope_revoked) if self.jobs else nullcontext():
            # This is the actual processing receipt, separate from queue admission
            # and the mutable grant. A later withdrawal cannot erase participation.
            jobs = [job for job in self.jobs if not model_only or job.job_id in self.model_job_ids]
            record_completion_processing(self.store, jobs, self.model_job_ids)
            yield


def prepare_completion_turn(engine, items):
    """Project prompt and delivery together after acquiring the session turn.

    Queue admission is not execution authority. In particular, a revoked Job
    must not remain in an earlier prompt when another Job still needs a model.
    """
    jobs = load_completion_jobs(engine, items)
    model_items = [item for item, job in zip(items, jobs)
                   if job_followup(job).requires_model and not job.model_consumed_by]
    payload = completion_turn_payload(model_items or items)
    managed = [job for job in jobs if job.payload.get("managed_invocation")
               and job_followup(job).requires_model and not job.model_consumed_by]
    if managed:
        from companion_v01.jobs.results import completion_result
        from .presentation import bound_completion_result
        messages = []
        for job in jobs:
            if not job_followup(job).requires_model or job.model_consumed_by:
                continue
            result = completion_result(job, store=engine.job_store)
            if len(result.followup_context.encode("utf-8")) > 128 * 1024 and not (
                result.followup_envelope and result.followup_envelope.producer_bounded):
                result = bound_completion_result(job, result, engine=engine)
            messages.append(result.followup_context)
        payload.update(message="\n\n".join(messages), memory_message="\n\n".join(messages))
    if model_items:
        # Every model-required channel completion needs the same source-owned
        # request evidence, not only invocations from the managed tool adapter.
        payload["_host_completion_job_ids"] = [job.job_id for job in jobs
            if job_followup(job).requires_model and not job.model_consumed_by]
        # Managed results replace message above. Keep this instruction outside
        # that verified evidence, and use history rather than copying another
        # unaudited version of the original answer into the result stimulus.
        origins = list(dict.fromkeys(job.turn_id for job in jobs
            if job_followup(job).requires_model and not job.model_consumed_by and job.turn_id))
        payload["extra_context"] = "\n\n".join(filter(None, (
            str(payload.get("extra_context") or "").strip(),
            "【后台完成续接】处理本次任务结果，并对照原回合答复，只补充新增事实、更正、失败或剩余交付。"
            "发送状态以实际回执为准。无需重复先前结论；无新增需告知内容时，QQ 角色可按既有格式输出空 speech 静默。"
            + ("\n关联原回合：" + "、".join(origins) if origins else ""),
        )))
    prepared = None if not jobs or model_items else {
        "status": "ok", "speech": "", "speech_segments": [], "tool_events": [],
        "_deliberate_silence": True, "client_mode": jobs[0].channel}
    return CompletionTurn(payload, prepared, tuple(jobs),
        frozenset(job.job_id for job in jobs if job_followup(job).requires_model and not job.model_consumed_by),
        getattr(engine, "job_store", None))


def completion_turn_payload(items: list[SessionInboxItem]) -> dict[str, Any]:
    if not items:
        raise ValueError("completion_items_required")
    payload = copy.deepcopy(items[0].payload.get("turn_payload") or {})
    if len(items) == 1:
        if completion_batch_key(items[0]):
            payload["message"] = str(payload.get("message") or "") + (
                "\n本通知只说明所列任务的终态；其他任务的当前状态未知，不要推断它们仍在运行或整项请求已全部完成。"
            )
        return payload
    key = completion_batch_key(items[0])
    if not key or any(completion_batch_key(item) != key for item in items[1:]):
        raise ValueError("incompatible_completion_batch")
    batch_id = items[0].batch_id
    if not batch_id or any(item.batch_id != batch_id for item in items):
        raise ValueError("completion_batch_not_frozen")
    fields = {"job_count": str(len(items))}
    messages = [
        f"以下 {len(items)} 个后台任务已有终态，现集中处理。",
        "逐项保留成功、失败和取消结果；不要重新执行已完成任务。",
        "需要交付的产物走正常发送能力；支持多个目标时集中提交，并统一说明真实结果。",
        "产物可用不等于已发送。未列出的任务状态未知，不要推断仍在运行或整项请求已全部完成。",
    ]
    for index, item in enumerate(items):
        original = item.payload["turn_payload"]
        event = original["plugin_external_event"]
        prefix = f"job_{index:03d}_"
        fields[prefix + "event_id"] = item.source_event_id
        fields[prefix + "event_type"] = event["event_type"]
        for name, value in event["data"].items():
            if len(prefix + name) > 64:
                raise ValueError("completion_field_name_too_long")
            fields[prefix + name] = value
        messages.append(str(original.get("message") or ""))
    payload["message"] = "\n\n".join(messages)
    payload["memory_message"] = payload["message"]
    payload["memory_idempotency_key"] = f"host-completions:{batch_id}"
    payload["source_message_id"] = f"host-completions:{batch_id}"
    payload["plugin_external_event"] = {"event_type": "jobs.completed", "source": "host.jobs", "data": fields}
    delivery = payload.get("qq_delivery_context")
    if isinstance(delivery, dict):
        delivery.update(
            clean_message=payload["message"],
            raw_message=payload["message"],
            source_message_id=payload["source_message_id"],
        )
    return payload
