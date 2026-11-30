"""Prepare task artifact events and persist actual channel delivery receipts."""
from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Mapping

from companion_v01.conversation.job_completions import load_completion_jobs
from companion_v01.conversation.queues.contracts import SessionWorkError
from companion_v01.plugins.results.artifact_events import plugin_artifact_events
from companion_v01.tools.results.continuation import job_followup


def job_delivery_events(job):
    if job_followup(job).reason == "scope_revoked":
        return []
    return _job_artifact_events(job)


def _job_artifact_events(job):
    stored = job.result.get("tool_result")
    if isinstance(stored, dict):
        return copy.deepcopy([event for event in stored.get("stream_events") or []
            if isinstance(event.get("generated_file"), dict)])
    result = job.result.get("capability_result") or {}
    return plugin_artifact_events(SimpleNamespace(content=result.get("content"), is_error=result.get("is_error", True)),
        capability_id=job.capability_id, client_mode=job.channel)


def _model_participated(job):
    if job.delivery_receipt.get("stage") == "delivery":
        return job.delivery_receipt.get("model_status") != "not_requested"
    return job_followup(job).requires_model


def record_completion_delivery(engine, items, *, ok, model_status, delivery_status, reason="", files=None,
                               files_for_direct_jobs=False, job_ids=None, retain_file_results=False,
                               files_in_progress=False):
    for job in load_completion_jobs(engine, items):
        if job_ids is not None and job.job_id not in job_ids:
            continue
        participated = _model_participated(job)
        receipt = {"stage": "delivery", "status": "completed" if ok else "failed",
                   "model_status": model_status if participated else "not_requested",
                   "delivery_status": delivery_status, "reason": reason}
        if isinstance(files, Mapping) and (not files_for_direct_jobs or not participated):
            job_files = files
            if not participated:
                ids = {event["generated_file"]["generated_id"] for event in _job_artifact_events(job)}
                results = [result for result in files.get("results", []) if result.get("generated_id") in ids]
                if results:
                    all_ok = all(result.get("ok") for result in results)
                    any_ok = any(result.get("ok") or (result.get("voice_result") or {}).get("ok")
                                 or (result.get("file_result") or {}).get("ok") for result in results)
                    # Desktop ACK confirms a queued presentation, not physical file delivery.
                    completed_status = "queued" if all(result.get("status") == "queued" for result in results) else "sent"
                    if retain_file_results:
                        successful_statuses = {str(result.get("status") or "unknown") for result in results}
                        completed_status = next(iter(successful_statuses)) if len(successful_statuses) == 1 else "completed"
                    statuses = {str(result.get("status") or "failed") for result in results}
                    failed_status = next(iter(statuses)) if len(statuses) == 1 else "failed"
                    job_files = {"ok": all_ok, "status": completed_status if all_ok else "partial" if any_ok else failed_status,
                                 "count": len(results)}
                    receipt.update(status="completed" if all_ok else "failed", delivery_status=job_files["status"],
                        reason="" if all_ok else "host_completion_file_delivery_incomplete")
                elif job.scope_revoked_reason:
                    job_files = {"ok": True, "status": "not_requested", "count": 0}
                    receipt.update(status="completed", delivery_status="not_requested", reason="host_completion_scope_revoked")
            receipt["files"] = {key: job_files[key] for key in ("ok", "status", "count") if key in job_files}
            if retain_file_results and not participated:
                # Desktop direct delivery needs per-artifact evidence on re-entry.
                # Keep only scoped public receipt fields, never transport internals.
                receipt["files"]["results"] = [
                    {key: result[key] for key in ("generated_id", "ok", "status", "reason") if key in result}
                    for result in results]
                if files_in_progress:
                    receipt.update(status="processing", delivery_status="processing", reason="")
        saved = engine.job_store.record_delivery_receipt(job.job_id, owner=job.owner,
            completion_event_id=job.completion_event_id, receipt=receipt)
        if not saved.get("ok"):
            raise SessionWorkError("host_job_delivery_receipt_not_saved")
        # A completed channel/model turn does not prove this Job was in its
        # successful request. This idle model path delegates consumption to
        # TurnCompletionWork.commit, including its legacy offered/queried mode.


def record_completion_error(engine, items, exc):
    """Unexpected failures retain uncertainty; never claim an unobserved send."""
    for job in load_completion_jobs(engine, items):
        if job.delivery_receipt.get("stage") == "delivery" and job.delivery_receipt.get("status") in {"completed", "failed"}:
            continue
        receipt = {"stage": "delivery", "status": "failed", "model_status": "unknown" if _model_participated(job) else "not_requested",
                   "delivery_status": "unknown", "reason": str(getattr(exc, "reason", "") or type(exc).__name__)}
        if "results" in job.delivery_receipt.get("files", {}):
            receipt["files"] = job.delivery_receipt["files"]
        saved = engine.job_store.record_delivery_receipt(job.job_id, owner=job.owner,
            completion_event_id=job.completion_event_id, receipt=receipt)
        if not saved.get("ok"):
            raise SessionWorkError("host_job_delivery_receipt_not_saved")


def record_completion_processing(store, jobs, model_job_ids):
    """Record processing after the channel has acquired the real turn scope."""
    for job in jobs:
        saved = store.record_delivery_receipt(job.job_id, owner=job.owner,
            completion_event_id=job.completion_event_id,
            receipt={"stage": "delivery", "status": "processing",
                     "model_status": "running" if job.job_id in model_job_ids else "not_requested",
                     "delivery_status": "not_sent", "reason": ""})
        if not saved.get("ok"):
            raise SessionWorkError("host_job_delivery_receipt_not_saved")
