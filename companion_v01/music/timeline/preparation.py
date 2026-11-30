"""Prepare timeline vocals/transcripts through installed plugins and existing admission."""

from __future__ import annotations

import time
import json
from pathlib import Path
from uuid import uuid4

from companion_v01.tools.contracts import ToolExecutionContext


def prepare_timeline_vocals(caller, materials, *, profile_user_id, session_id, source_id):
    """Call the installed capability through normal admission and execution.

    The timeline itself owns background work. This synchronous sub-operation
    does not submit another Job or deliver/play the registered files.
    """
    return _prepare_media(
        caller, materials,
        profile_user_id=profile_user_id,
        session_id=session_id,
        source_id=source_id,
        capability_id="akane.audio-separation.run.v1",
        reason_prefix="separation",
        artifact_name="vocals",
        client_mode="desktop_pet",
        arguments={},
    )


def prepare_timeline_transcript(caller, materials, *, profile_user_id, session_id, source_id, options):
    prepared = _prepare_media(
        caller, materials,
        profile_user_id=profile_user_id,
        session_id=session_id,
        source_id=source_id,
        capability_id="akane.file-transcription.run.v1",
        reason_prefix="transcription",
        artifact_name="text",
        client_mode="desktop_pet",
        source_argument="source_ids",
        arguments={**options, "output_format": "json", "merge_outputs": True, "with_timestamps": True},
    )
    if prepared.get("status") != "ready":
        return {"status": "failed", "error": prepared.get("reason", "transcription_failed")}
    try:
        path = Path(prepared["absolute_path"])
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError
        payload = json.loads(path.read_text(encoding="utf-8"))
        transcripts = payload["transcripts"]
        if (
            not isinstance(transcripts, list)
            or len(transcripts) != 1
            or not isinstance(transcripts[0], dict)
            or not transcripts[0].get("segments")
        ):
            raise ValueError
        return {**transcripts[0], "status": "ready"}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"status": "failed", "error": "transcription_artifact_invalid"}


def _prepare_media(
    caller, materials,
    *,
    profile_user_id,
    session_id,
    source_id,
    capability_id,
    reason_prefix,
    artifact_name,
    client_mode,
    arguments,
    source_argument="source_id",
):
    if not profile_user_id or not session_id or not source_id:
        return {"status": "unavailable", "reason": f"{reason_prefix}_source_scope_missing"}
    try:
        invocation_id = f"media-preparation-{uuid4().hex}"
        context = ToolExecutionContext(
            profile_user_id,
            session_id,
            int(time.time()),
            {},
            client_mode=client_mode,
            invocation_id=invocation_id,
        )
        execution = caller.call(capability_id, {
            source_argument: [source_id] if source_argument == "source_ids" else source_id,
            "output_format": "wav", "send_to_user": False, **arguments,
        }, context=context)
        if execution.reason == "program_capability_unavailable":
            return {"status": "unavailable", "reason": f"{reason_prefix}_plugin_unavailable"}
        if getattr(execution, "policy_failure", None) is not None:
            return {"status": execution.status, "reason": execution.reason, "policy_failure": execution.policy_failure}
        if getattr(execution, "resource_limit", None) is not None:
            return {"status": "resource_exhausted", "reason": execution.reason, "resource_limit": execution.resource_limit}
        result = execution.result
        if execution.status != "succeeded" or result is None:
            return {"status": "failed", "reason": f"{reason_prefix}_execution_unconfirmed"}
        if result.state_updates.get("adapter_capability_status") != "ok":
            return {"status": "unavailable", "reason": f"{reason_prefix}_not_admitted_or_failed"}
        # The v1 contract orders the vocals artifact first, instrumental second.
        event = next((e for e in result.stream_events if e.get("type") == "generated_file_ready"), {})
        handle = event.get("generated_file", {}).get("generated_handle", "")
        if not handle:
            return {"status": "failed", "reason": f"{reason_prefix}_{artifact_name}_missing"}
        resource = materials.resolve_input_resource(
            profile_user_id=profile_user_id,
            session_id=session_id,
            target=handle,
            timestamp=None,
        )
        if not resource or not resource.get("absolute_path"):
            return {"status": "failed", "reason": f"{reason_prefix}_{artifact_name}_unavailable"}
        return {"status": "ready", "absolute_path": resource["absolute_path"], "handle": handle}
    except Exception:
        return {"status": "failed", "reason": f"{reason_prefix}_binding_failed"}
