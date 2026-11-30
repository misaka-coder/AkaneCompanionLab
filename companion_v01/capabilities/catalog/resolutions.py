"""Describe existing voice selection and fallbacks without running providers."""

from __future__ import annotations

from typing import Any, Mapping
from companion_v01.voice.tts.selection import select_tts_provider


def _build_voice_provider_resolutions(
    entries: list[dict[str, Any]],
    *,
    character_voice: Mapping[str, Any] | None = None,
    tts_service: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    by_id = {str(entry.get("id") or ""): entry for entry in entries}
    character_voice = character_voice if isinstance(character_voice, Mapping) else {}
    selection = select_tts_provider(character_voice, allow_unknown=tts_service is not None)
    requested_tts = selection.provider_id
    selected_entry = by_id.get(requested_tts)
    ready = not selection.reason and _is_provider_ready(selected_entry)
    unavailable_reason = "requested_provider_not_ready"
    if tts_service is not None:
        service_ready = tts_service.get("status") == "available"
        if tts_service.get("selected_provider") != "akane.tts":
            # Third-party voice support is decided by that service's contract,
            # not by the legacy Edge/GPT configuration catalogue.
            ready = not selection.reason and service_ready
        else:
            ready = ready and service_ready
        if not service_ready:
            unavailable_reason = str(tts_service.get("reason") or "service_unavailable")
    tts_resolution = {
        "capabilityId": "voice.tts.character",
        "strategy": "selected_provider",
        "status": "disabled" if selection.reason == "text_only_requested" else "ready" if ready else "unavailable",
        "reason": selection.reason or ("" if ready else unavailable_reason),
        "requestSource": "character_pack" if character_voice else "default",
        "requestedProviderId": requested_tts,
        "requestedProviderName": _provider_name(selected_entry, requested_tts),
        "activeProviderId": requested_tts if ready else "",
        "activeProviderName": _provider_name(selected_entry, requested_tts) if ready else "",
        "fallbackProviderId": "",
        "voiceProfileId": selection.voice_profile_id,
        "candidates": [_candidate_summary(requested_tts, selected_entry)] if requested_tts else [],
        **({"serviceProviderId": tts_service.get("selected_provider") or "",
            "serviceStatus": tts_service.get("status") or "unavailable"} if tts_service is not None else {}),
    }
    local_executor_asr_id = "provider.asr.local_media_executor"
    requested_asr = local_executor_asr_id if _is_provider_ready(by_id.get(local_executor_asr_id)) else ""
    configured_asr_id = "provider.asr.openai_compat.local"
    configured_asr_entry = by_id.get(configured_asr_id)
    configured_asr_status = str((configured_asr_entry or {}).get("status") or "").strip()
    if not requested_asr:
        requested_asr = (
            configured_asr_id
            if isinstance(configured_asr_entry, Mapping)
            and configured_asr_entry.get("enabled") is not False
            and configured_asr_status in {"configured", "ready", "available", "ok"}
            else "provider.asr.faster_whisper"
        )
    asr_resolution = _resolve_first_ready_provider(
        capability_id="voice.input.asr",
        requested_provider_id=requested_asr,
        candidates=[
            requested_asr,
            local_executor_asr_id,
            "provider.asr.faster_whisper",
            "provider.asr.text_input",
        ],
        entries_by_id=by_id,
        request_source="default",
        accepted_statuses={"configured", "ready", "available", "ok"},
    )
    return {
        "voice.tts.character": tts_resolution,
        "voice.input.asr": asr_resolution,
    }


def _resolve_first_ready_provider(
    *,
    capability_id: str,
    requested_provider_id: str,
    candidates: list[str],
    entries_by_id: Mapping[str, Mapping[str, Any]],
    request_source: str,
    accepted_statuses: set[str] | None = None,
) -> dict[str, Any]:
    unique_candidates = []
    for candidate in candidates:
        candidate_id = str(candidate or "").strip()
        if candidate_id and candidate_id not in unique_candidates:
            unique_candidates.append(candidate_id)

    active_provider_id = ""
    for candidate_id in unique_candidates:
        if _is_provider_ready(entries_by_id.get(candidate_id), accepted_statuses=accepted_statuses):
            active_provider_id = candidate_id
            break

    requested_entry = entries_by_id.get(requested_provider_id)
    active_entry = entries_by_id.get(active_provider_id)
    status = (
        "ready"
        if active_provider_id and active_provider_id == requested_provider_id
        else "degraded"
    )
    if not active_provider_id:
        status = "unavailable"
    reason = _resolution_reason(
        requested_provider_id=requested_provider_id,
        active_provider_id=active_provider_id,
        requested_entry=requested_entry,
    )
    return {
        "capabilityId": capability_id,
        "strategy": "first_ready",
        "status": status,
        "reason": reason if status != "ready" else "",
        "requestSource": request_source,
        "requestedProviderId": requested_provider_id,
        "requestedProviderName": _provider_name(requested_entry, requested_provider_id),
        "activeProviderId": active_provider_id,
        "activeProviderName": _provider_name(active_entry, active_provider_id),
        "fallbackProviderId": active_provider_id if active_provider_id != requested_provider_id else "",
        "voiceProfileId": "",
        "candidates": [
            _candidate_summary(candidate_id, entries_by_id.get(candidate_id)) for candidate_id in unique_candidates
        ],
    }


def _is_provider_ready(entry: Mapping[str, Any] | None, *, accepted_statuses: set[str] | None = None) -> bool:
    if not isinstance(entry, Mapping):
        return False
    status = str(entry.get("status") or "").strip()
    statuses = accepted_statuses or {"ready", "available", "ok"}
    return entry.get("enabled") is not False and status in statuses


def _resolution_reason(
    *,
    requested_provider_id: str,
    active_provider_id: str,
    requested_entry: Mapping[str, Any] | None,
) -> str:
    if not active_provider_id:
        return "no_ready_provider"
    if requested_provider_id == active_provider_id:
        return ""
    if not isinstance(requested_entry, Mapping):
        return "requested_provider_unknown"
    status = str(requested_entry.get("status") or "").strip()
    reason = str(requested_entry.get("reason") or "").strip()
    if status == "missing_config":
        return "requested_provider_missing_config"
    if status == "missing_executor":
        return "requested_provider_missing_executor"
    if status == "missing_model":
        return "requested_provider_missing_model"
    if status == "unreachable":
        return "requested_provider_unreachable"
    if status == "disabled":
        return "requested_provider_disabled"
    if status == "configured":
        return "requested_provider_pending_health_check"
    if reason:
        return reason[:120]
    return "requested_provider_not_ready"


def _provider_name(entry: Mapping[str, Any] | None, provider_id: str) -> str:
    if isinstance(entry, Mapping):
        return str(entry.get("name") or entry.get("id") or provider_id or "").strip()
    return str(provider_id or "").strip()


def _candidate_summary(provider_id: str, entry: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        "providerId": provider_id,
        "name": _provider_name(entry, provider_id),
        "status": str((entry or {}).get("status") or "unavailable"),
        "ready": _is_provider_ready(entry),
    }
