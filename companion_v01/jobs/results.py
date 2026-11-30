"""Original durable results, artifact references and terminal result restoration."""
from __future__ import annotations

import copy
import json
from dataclasses import asdict
from typing import Any, Mapping

from capcore import CapabilityResult
from akane_plugin.results import Result as PluginResult

from companion_v01.plugins.results.projection import sanitize_capability_result
from companion_v01.tools.contracts import ToolExecutionResult, ToolFollowupEnvelope
from companion_v01.tools.results.continuation import FollowupDecision


def _artifact_references(result: ToolExecutionResult) -> list[dict[str, Any]]:
    references: list[dict[str, Any]] = []
    seen: set[str] = set()
    updates = result.state_updates if isinstance(result.state_updates, dict) else {}
    execution = updates.get("capability_execution", {})
    for resource in execution.get("generated_resources", []) if isinstance(execution, Mapping) else []:
        if isinstance(resource, Mapping) and resource.get("handle"):
            handle = str(resource["handle"])
            if handle not in seen:
                seen.add(handle)
                references.append({"handle": handle, "source": "generated_resources",
                                   "sha256": str(resource.get("sha256") or "")})
    for key, value in updates.items():
        if not str(key).endswith("_handles") or not isinstance(value, (list, tuple)):
            continue
        for raw in value:
            handle = str(raw or "").strip()
            if handle and handle not in seen:
                seen.add(handle)
                references.append({"handle": handle, "source": str(key)})
    for event in result.stream_events:
        if not isinstance(event, Mapping):
            continue
        generated = event.get("generated_file") or event.get("file")
        if not isinstance(generated, Mapping):
            continue
        handle = str(
            generated.get("generated_handle")
            or generated.get("attachment_handle")
            or generated.get("handle")
            or generated.get("generated_id")
            or ""
        ).strip()
        if handle and handle not in seen:
            seen.add(handle)
            references.append({"handle": handle, "source": str(event.get("type") or "generated_file_ready"),
                               "sha256": str(generated.get("sha256") or "")})
        elif handle and generated.get("sha256"):
            for reference in references:
                if reference["handle"] == handle:
                    reference["sha256"] = str(generated["sha256"])
        mode = event.get("delivery_mode")
        if handle and isinstance(mode, str) and mode in {"file", "voice", "both"}:
            for reference in references:
                if reference["handle"] == handle:
                    reference["delivery_mode"] = mode
                    reference["send_to_user"] = event.get("send_to_user") is True
    return references


def stored_tool_result(result):
    fields = {
        "raw_turns": result.raw_turns,
        "stream_events": result.stream_events,
        "state_updates": result.state_updates,
        "trace_receipt": result.trace_receipt,
        "model_image_inputs": result.model_image_inputs,
        "execution_timing": result.execution_timing,
    }
    data = {"tool_result": {key: value for key, value in fields.items() if value}}
    if result.followup is not None:
        data["followup"] = result.followup.as_dict()
    if result.followup_envelope is not None:
        envelope = asdict(result.followup_envelope)
        envelope.pop("content")  # The complete body lives in result_summary.
        data["model_presentation"] = envelope
    if isinstance(result.capability_result, CapabilityResult):
        data["capability_result"] = sanitize_capability_result(result.capability_result).as_dict()
    # Fail visibly if an adapter broke the public result contract; never lose
    # business state silently or stringify arbitrary execution objects.
    json.dumps(data, ensure_ascii=False, allow_nan=False)
    return data


def completion_result(job, *, identity=True, store=None):
    fields = copy.deepcopy(job.result.get("tool_result") or {})
    result = ToolExecutionResult(tool_type=job.capability_id,
        followup_context=job.result_summary or job.last_error or "(no output)", **fields)
    metadata = job.result.get("model_presentation")
    if isinstance(metadata, dict):
        result.followup_envelope = ToolFollowupEnvelope(content=result.followup_context,
            producer_bounded=bool(metadata.get("producer_bounded")), complete=bool(metadata.get("complete", True)),
            continuation=metadata.get("continuation"), diagnostics=metadata.get("diagnostics"))
    followup = job.result.get("followup")
    if isinstance(followup, dict):
        result.followup = FollowupDecision(**followup)
    capability = job.result.get("capability_result")
    if isinstance(capability, dict):
        result_type = PluginResult if "followup" in capability else CapabilityResult
        result.capability_result = result_type(**capability)
    if job.capability_source == "subagent":
        references = [str(item.get("handle") or "") +
            (f" sha256={item['sha256']}" if item.get("sha256") else "") for item in job.artifacts if item.get("handle")]
        if references:
            result.followup_context += "\nartifacts (available_not_delivered): " + "; ".join(references)
    if identity:
        header = f"job_id={job.job_id}; tool={job.capability_id}; status={job.status}"
        if job.capability_source == "subagent":
            header += "; agent_id=" + str(job.payload.get("child_session_id") or "")
        if job.last_error and job.last_error not in result.followup_context:
            header += f"; reason={job.last_error}"
        result.followup_context = header + "\n" + result.followup_context
        if result.followup_envelope is not None:
            result.followup_envelope = result.followup_envelope.with_content(result.followup_context)
    if identity and store is not None:
        from companion_v01.tools.protocol.references import present_job_identity
        result = present_job_identity(result, job=job, store=store)
    return result
