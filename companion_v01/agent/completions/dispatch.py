"""Project durable background job completions into timeline or Agent turns."""

from ...conversation.job_completions import host_job_completion_request

import asyncio
import logging
from typing import Any

from companion_v01.jobs.contracts import HostJob
from ...conversation.intents import HostTurnResult


def _delivery_context(job, delivery):
    """The host, rather than the current UI selection, supplies source identity."""
    return {**dict(delivery.get("context") or {}),
            "_agent_id": str(job.payload.get("child_session_id") or ""), "_agent_run_id": job.job_id,
            # Preserve already-completed legacy display identities on first
            # execution. Only a newly claimed recovery gets a versioned key.
            "_agent_run_epoch": f"v2:{job.attempts}" if job.attempts > 1 else job.recovery_epoch,
            "_agent_execution_epoch": job.attempts}


def publish_subagent_progress(engine: Any, *, agent_id, run_id, owner, event):
    """Record observations; direct dialogues also deliver actual process text.

    Called on the child worker, using the same channel port as its final reply.
    A send failure remains an observation and never changes task settlement.
    """
    if event.get("type") in {"speech_chunk", "speech_unit_text", "voice_segment", "voice_unit_end"}:
        # Display deltas already use the request observer's coalesced feed;
        # voice units are consumed by the shared generation/channel path.
        # None is deliverable by this public process port. Do not read a full
        # Job or rewrite its checkpoint for every token before ignoring it.
        return {"ok": True, "status": "ignored", "reason": "agent_progress_incremental_only"}
    runtime = engine.host_subagent_jobs
    job = runtime.store.get(run_id, owner=owner)
    event_epoch = event.get("execution_epoch", 1)
    if job is not None and event_epoch != max(1, job.attempts):
        # A displaced worker must not append/send under the successor's epoch.
        return {"ok": False, "reason": "agent_progress_execution_epoch_mismatch"}
    recorded = runtime.record_progress(agent_id=agent_id, run_id=run_id, owner=owner, event=event)
    if not recorded.get("ok") or recorded.get("duplicate"):
        return recorded
    file_event = event.get("type") in {"file_ready", "generated_file_ready"} and event.get("send_to_user")
    text_event = event.get("type") in {
        "progress", "assistant_stage_decision", "qq_visible_action_receipt", "turn_stopped", "final",
    }
    if not text_event and not file_event:
        return recorded
    job = runtime.store.get(run_id, owner=owner)
    if job is not None and event_epoch != max(1, job.attempts):
        return {"ok": False, "reason": "agent_progress_execution_epoch_mismatch"}
    delivery = job.payload.get("reply_delivery") if job is not None else None
    if not delivery:
        return recorded
    sender = engine.agent_reply_senders.get(delivery["channel"])
    result = {"ok": False, "reason": "agent_reply_channel_unavailable"}
    if sender is not None:
        try:
            from companion_v01.jobs.results import _artifact_references
            from companion_v01.tools.contracts import ToolExecutionResult
            files = _artifact_references(ToolExecutionResult(tool_type="delivery", stream_events=[event])) if file_event else []
            stream_event = {**event, "type": "speech_segment"} if event.get("type") == "progress" else event
            prior_delivery = dict(job.checkpoint.get("agent_reply_delivery") or {})
            result = sender(
                delivery_context=_delivery_context(job, delivery), text="", deliveries=files,
                stream_event=stream_event, status="running",
                prior_delivery=prior_delivery,
            )
            saved = runtime.store.record_subagent_reply_delivery(run_id, owner=owner, delivery={
                **prior_delivery,
                **{key: result[key] for key in ("stream", "text_receipts", "file_receipts") if key in result},
            })
            if not saved.get("ok"):
                result = {**result, "ok": False, "reason": saved["reason"]}
        except Exception as exc:
            result = {"ok": False, "reason": f"agent_progress_{type(exc).__name__}"}
    runtime.record_progress(agent_id=agent_id, run_id=run_id, owner=owner,
        event={"type": "progress_delivery", "progress_id": str(event.get("progress_id") or ""),
               "ok": bool(result.get("ok")), "reason": str(result.get("reason") or "")})
    return {**recorded, "delivery_ok": bool(result.get("ok"))}


async def _dispatch_host_job_completion(engine: Any, router: Any, job: HostJob) -> HostTurnResult:
    from ...tools.results.continuation import job_followup
    from companion_v01.jobs.completions.delivery import job_delivery_events

    store = getattr(engine, "job_store", None)
    current = store.get(job.job_id, owner=job.owner) if store is not None else job
    if current is None or current.completion_event_id != job.completion_event_id:
        return HostTurnResult(False, "failed", "host_job_completion_identity_mismatch")
    job = current
    if job.cancel_requested:
        return HostTurnResult(True, "suppressed", "completion_cancelled")
    if job.model_consumed_by:
        return HostTurnResult(True, "consumed", "completion_already_in_model_input")
    from companion_v01.jobs.agent_sessions import restore_session
    session = restore_session(job)
    if session is not None:
        if session.activity_kind:
            # Preserve the late fact in its historical namespace, without
            # restarting the retired activity Agent or pretending a model read it.
            return await asyncio.to_thread(_record_host_job_completion, engine, job, record_current_turn=True)
        if job_followup(job).requires_model:
            return await asyncio.to_thread(_resume_agent_job, engine, job, session)
        recorded = await asyncio.to_thread(_record_host_job_completion, engine, job)
        if not recorded.ok:
            return recorded
        # The same follow-up decision governs both identities. Explicit
        # artifact actions may still deliver without creating a model turn.
        deliveries = [{"handle": event["generated_file"]["generated_handle"],
                       "delivery_mode": event.get("delivery_mode", "file")}
                      for event in job_delivery_events(job) if event.get("send_to_user")]
        delivery = engine.agent_messages.bound_delivery(job) if deliveries else None
        return await _send_agent_output(engine, job, delivery=delivery, text="", deliveries=deliveries)
    direct = await _deliver_direct_agent_reply(engine, job)
    if direct is not None:
        return direct
    if not job_followup(job).requires_model:
        recorded = await asyncio.to_thread(_record_host_job_completion, engine, job)
        if not recorded.ok or not job_delivery_events(job):
            return recorded
    return await router.submit(host_job_completion_request(job))


_RESUME_BODY_LIMIT = 20000


def _resume_body(job: HostJob) -> str:
    """Bound a late completion to what an agent message can actually carry.

    The message body cap is 24000 characters. An unbounded resume was rejected
    as ``agent_message_body_invalid`` and then stayed pending forever, so a long
    output is trimmed here and pointed back at its own durable receipt instead.
    """

    body = str(job.result_summary or job.last_error or "后台任务已完成。")
    if len(body) <= _RESUME_BODY_LIMIT:
        return body
    notice = (
        f"\n\n[结果过长已截断，仅保留前 {_RESUME_BODY_LIMIT} 字符；"
        f"完整输出请用 read_task_output 读取 {job.job_id}]"
    )
    return body[:_RESUME_BODY_LIMIT] + notice


def _resume_agent_job(engine, job, session):
    """A late completion is an input to its original persistent Agent."""
    from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
    metadata = job.payload.get("request_context") or {}
    result = engine.agent_messages.send(AgentMessageRequest(message_id=job.completion_event_id,
        sender="host", sender_id="host.jobs", recipient="subagent", recipient_agent_id=session.agent_id,
        body=_resume_body(job),
        scope=AgentMessageScope(**session.parent_coordinates, channel=job.channel,
            actor_stable_id=metadata.get("actor_stable_id", ""),
            actor_profile_user_id=metadata.get("actor_profile_user_id", ""),
            authorization_profile_user_id=metadata.get("authorization_profile_user_id", ""),
            conversation_ref=session.conversation_ref),
        input_record={"_host_completion_job_ids": [job.job_id]}))
    return HostTurnResult(bool(result.get("ok")), "accepted" if result.get("ok") else "failed",
        str(result.get("reason") or ""))


async def _deliver_direct_agent_reply(engine: Any, job: HostJob) -> HostTurnResult | None:
    """Send a child's answer to the recipient that asked it, without a model turn.

    A direct conversation (for example a human in QQ) owns its reply. The main
    model did not ask for that answer and must not be woken just to relay it.
    """

    if job.capability_source != "subagent":
        return None
    text = _direct_reply_text(job)
    deliveries = list((job.result or {}).get("deliveries") or [])
    payload = job.payload if isinstance(job.payload, dict) else {}
    delivery = payload.get("reply_delivery") if isinstance(payload.get("reply_delivery"), dict) else None
    return await _send_agent_output(engine, job, delivery=delivery, text=text, deliveries=deliveries)


async def _send_agent_output(engine, job, *, delivery, text, deliveries):
    """Deliver explicit output through the original human port, with receipts."""
    if not delivery and (text or deliveries):
        # An unbound human destination is observable; never auto-forward a
        # final into the parent's model input as an implicit Agent reply.
        return HostTurnResult(False, "failed", "agent_human_destination_unavailable")
    previous = job.delivery_receipt
    prior_delivery = {**dict((job.checkpoint or {}).get("agent_reply_delivery") or {}),
                      **dict(previous.get("agent_reply") or {})}
    if previous.get("stage") == "delivery" and previous.get("status") == "completed":
        # A failed display projection does not invalidate an ACK. Recover only
        # via the channel's explicit no-send port, even on this terminal path.
        channel = str((delivery or {}).get("channel") or job.channel or "").strip().lower()
        senders = getattr(engine, "agent_reply_senders", None)
        sender = senders.get(channel) if senders is not None else None
        repair = getattr(sender, "repair_material_projection", None)
        if repair is not None and delivery:
            try:
                await asyncio.to_thread(repair, delivery_context=_delivery_context(job, delivery), prior_delivery=prior_delivery)
            except Exception as exc:
                logging.getLogger(__name__).warning("Agent material display repair failed: %s", type(exc).__name__)
        return HostTurnResult(True, "completed", "", str(previous.get("delivery_status") or "sent"))
    if not text and not deliveries and not (delivery and prior_delivery):
        result = {"ok": True, "status": "not_requested"}
    else:
        channel = str(delivery.get("channel") or job.channel or "").strip().lower()
        senders = getattr(engine, "agent_reply_senders", None)
        sender = senders.get(channel) if senders is not None else None
        if sender is None:
            return HostTurnResult(False, "failed", f"agent_reply_channel_unavailable:{channel}")
        try:
            result = await asyncio.to_thread(sender, delivery_context=_delivery_context(job, delivery),
                                             text=text, deliveries=deliveries, status=job.status,
                                             prior_delivery=prior_delivery)
        except Exception as exc:
            result = {"ok": False, "status": "failed", "reason": f"agent_reply_{type(exc).__name__}"}
    result = dict(result or {})
    ok = bool(result.get("ok"))
    delivery_status = str(result.get("status") or ("sent" if ok else "failed"))
    store = getattr(engine, "job_store", None)
    if store is not None:
        saved = store.record_delivery_receipt(
            job.job_id,
            owner=job.owner,
            completion_event_id=job.completion_event_id,
            receipt={
                "stage": "delivery",
                "status": "completed" if ok else "failed",
                "model_status": "not_requested",
                "delivery_status": delivery_status,
                "reason": "" if ok else str(result.get("reason") or "agent_reply_delivery_failed"),
                # A channel exception is a failed attempt, not evidence that
                # the previously delivered text and files disappeared.
                "agent_reply": {
                    **prior_delivery,
                    **{key: result[key] for key in ("stream", "text_receipts", "file_receipts") if key in result},
                },
            },
        )
        if not saved.get("ok"):
            return HostTurnResult(False, "failed", "host_job_delivery_receipt_not_saved")
    return HostTurnResult(ok, "completed" if ok else "failed",
                          "" if ok else str(result.get("reason") or "agent_reply_delivery_failed"),
                          delivery_status)


def _direct_reply_text(job: HostJob) -> str:
    text = str(job.result.get("reply_text") or job.result_summary or "").strip()
    if job.status != "succeeded":
        detail = str(job.last_error or "").strip()
        text = "\n".join(filter(None, (text, f"本次运行未完成：{detail}" if detail else "本次运行未完成。")))
    return text


def _record_host_job_completion(engine: Any, job: HostJob, *, record_current_turn: bool = False) -> HostTurnResult:
    """Persist an opted-in terminal fact without creating a model/delivery turn."""
    # Retired activity Agents cannot consume a current-turn result anymore;
    # preserve that real fact in their historical timeline instead.
    if job.memory_mode != "timeline" and not record_current_turn:
        return HostTurnResult(True, "silent", "")
    request = host_job_completion_request(job)
    from companion_v01.jobs.agent_sessions import restore_session
    session = restore_session(job)
    coordinates = session.memory_coordinates if session else {
        "profile_user_id": job.owner.profile_user_id,
        "session_id": job.owner.session_id,
        "character_pack_id": job.character_pack_id,
    }
    result = engine.record_plugin_timeline_event(
        {
            "source_id": job.completion_event_id,
            "event": {"event_type": request.event_type, "source": request.source, "fields": dict(request.data)},
            "timestamp": int(job.finished_at),
            "user_id": coordinates["session_id"],
            "real_user_id": coordinates["profile_user_id"],
            "character_pack_id": coordinates["character_pack_id"],
        }
    )
    if not isinstance(result, dict) or result.get("ok") is not True:
        return HostTurnResult(
            False,
            "failed",
            str(
                result.get("reason", "timeline_record_failed") if isinstance(result, dict) else "timeline_record_failed"
            ),
        )
    return HostTurnResult(True, "recorded", "")
