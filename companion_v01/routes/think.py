from __future__ import annotations

from contextlib import nullcontext
from ..conversation.intents import HostTurnIntent, HostTurnResult, HostTurnError, apply_turn_intent, normalize_turn_intent

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from anyio import CancelScope

import config
from companion_v01.channels.protocol import ClientMode, default_capabilities_for_mode
from companion_v01.channels.desktop.contracts import (
    DESKTOP_PET_CONTRACT_VERSION,
    build_desktop_pet_error_payload,
)
from companion_v01.conversation.queues.durable import DurableSessionWorkQueue
from companion_v01.conversation.queues.contracts import RetryableSessionWorkError, SessionWorkError
from ..conversation.job_completions import completion_batch_key, completion_input_fingerprint, completion_metadata, completion_timestamp
from ..agent.completions.continuation import prepare_completion_turn
from companion_v01.jobs.completions.delivery import record_completion_delivery, record_completion_error
from companion_v01.jobs.observations import observation_scope
from companion_v01.jobs.contracts import HostJobOwner
from ..agent.controls.cancellation import cancellation_requested, cancellation_scope
from companion_v01.conversation.inbox.contracts import SessionInboxItem
from akane_plugin import DIRECT_CONVERSATION_EVENT, PluginInvocationContext
from ..plugins.results.text import apply_plugin_text_presentation_policy
from ..agent.controls.coordinator import TurnCoordinator
from .think_stream import iterate_turn_events
from companion_v01.agent.turns.context import is_transient_user_turn
from companion_v01.channels.desktop.delivery.events import (
    DesktopTurnEventRelay,
    _EVENT_FIELDS as _DESKTOP_TURN_EVENT_FIELDS,
)
from companion_v01.channels.desktop.delivery.mirror import (
    DESKTOP_AGENT_EVENT_PRESENTATION_FIELDS as _DESKTOP_AGENT_EVENT_PRESENTATION_FIELDS,
    DesktopEventMirror,
    desktop_frame_presentation as _desktop_frame_presentation,
    desktop_tool_completion_frame as _desktop_tool_completion_frame,
)
from companion_v01.channels.desktop.turns import process_background_desktop_turn

logger = logging.getLogger("akane.think")


LogEvent = Callable[..., None]
_WORKBENCH_SKIPPED_STREAM_EVENTS = frozenset({
    "stream_start",
    "stream_end",
    "speech_chunk",
    "voice_segment",
    "voice_unit_end",
    "speech_unit_text",
})


def _desktop_agent_event_presentation(
    frame: dict[str, Any],
    request: HostTurnIntent,
) -> dict[str, Any]:
    """Keep the ordinary desktop output contract while excluding internals."""

    frame = apply_plugin_text_presentation_policy(
        dict(frame),
        strip_leading_addresses_from=getattr(request, "strip_leading_addresses", ()),
    )
    presentation = _desktop_frame_presentation(frame)
    presentation_mode = getattr(request, "presentation_mode", "default")
    if presentation_mode != "single_message":
        return presentation
    speech = str(frame.get("speech") or "").strip()
    if not speech:
        segments = frame.get("speech_segments")
        if isinstance(segments, (list, tuple)):
            speech = "\n".join(str(item or "").strip() for item in segments if str(item or "").strip())
    if not speech:
        return presentation
    completed = "\n".join(
        part
        for part in (
            str(getattr(request, "presentation_prefix", "") or "").strip(),
            speech,
            str(getattr(request, "presentation_suffix", "") or "").strip(),
        )
        if part
    )
    presentation["speech"] = completed
    presentation["speech_segments"] = [completed]
    return presentation


def build_think_router(
    *,
    engine: Any,
    public_guard: Any,
    runtime_metrics: Any,
    log_event: LogEvent,
    turn_coordinator: Any = None,
    session_work_queue: Any = None,
    plugin_event_broker_provider: Callable[[], Any] | None = None,
    plugin_agent_event_handler_registrar: Callable[[str, Any], None] | None = None,
    desktop_agent_frame_delivery: Callable[[dict[str, Any]], Any] | None = None,
    desktop_agent_event_delivery: Callable[[dict[str, Any]], Any] | None = None,
    desktop_agent_event_available: Callable[[], bool] | None = None,
    desktop_workbench: Any = None,
    plugin_turn_router: Any = None,
    plugin_conversation_ref_issuer: Callable[..., str] | None = None,
    admin_auth: Any = None,
) -> APIRouter:
    router = APIRouter()
    turn_coordinator = turn_coordinator or TurnCoordinator()

    def _stamp_desktop_origin(request, payload):
        policy = getattr(engine, "owner_private_policy", None)
        payload.pop("_memory_desktop_ref", None)
        payload.pop("_memory_qq_ref", None)
        payload.pop("_workbench_requested_skills", None)
        payload.pop("_workbench_requested_memories", None)
        payload.pop("memory_channel", None)
        if policy is None:
            return
        from companion_v01.host.security.deployment import AdminWriteAuth
        decision = (admin_auth or AdminWriteAuth.local_compatibility()).authorize(request)
        if policy.enabled and not decision.ok:
            raise HTTPException(status_code=decision.status_code, detail=decision.reason)
        character = engine._resolve_payload_character_pack_id(payload)
        policy.stamp_desktop(payload, owner_authenticated=decision.ok, character=character)
        payload["character_pack_id"] = character
        profile, _session, actor = _turn_identity(payload)
        payload.setdefault("actor_stable_id", actor)
        payload.setdefault("actor_profile_user_id", profile)
        payload.setdefault("authorization_profile_user_id", profile)

    def _coordination_identity(payload):
        profile, session, actor = _turn_identity(payload)
        policy = getattr(engine, "owner_private_policy", None)
        if policy is not None:
            character = engine._resolve_payload_character_pack_id(payload)
            profile, session = policy.resolve(payload, character=character).memory_identity
        return profile, session, actor

    def _session_key(payload):
        profile, session, _ = _coordination_identity(payload)
        return f"{profile}\0{session}"

    def _turn_identity(payload: dict[str, Any]) -> tuple[str, str, str]:
        session_id = str(payload.get("user_id") or payload.get("session_id") or "default_session")
        profile_user_id = str(payload.get("real_user_id") or session_id)
        actor_id = str(payload.get("actor_stable_id") or f"desktop:{profile_user_id}").strip()
        return profile_user_id, session_id, actor_id

    def _workbench_scope(payload: dict[str, Any]):
        if desktop_workbench is None:
            return None
        profile_user_id, session_id, _ = _turn_identity(payload)
        candidate = dict(payload)
        candidate["user_id"] = session_id
        candidate["real_user_id"] = profile_user_id
        try:
            return desktop_workbench.scope(candidate)
        except ValueError:
            return None

    def _is_silent_proactive_frame(frame: Any) -> bool:
        if not isinstance(frame, dict):
            return True
        if bool(frame.get("_deliberate_silence")) or bool(frame.get("_private_activity_deferred")):
            return True
        if str(frame.get("speech") or "").strip():
            return False
        if any(str(item or "").strip() for item in (frame.get("speech_segments") or ())):
            return False
        if any(isinstance(unit, dict) and str(unit.get("text") or "").strip() for unit in (frame.get("utterances") or ())):
            return False
        if any(isinstance(ev, dict) and ev.get("send_to_user") for ev in (frame.get("tool_events") or ())):
            return False
        return True

    def _workbench_input_artifacts(wb_scope, payload: dict[str, Any]) -> list[dict[str, str]]:
        raw_ids = payload.get("current_attachment_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return []
        try:
            from companion_v01.channels.desktop.inbound.attachments import resolve_desktop_attachment_refs
            profile, session = desktop_workbench.material_identity(wb_scope, "")
            items, _ = resolve_desktop_attachment_refs(
                engine,
                profile_user_id=profile,
                session_id=session,
                character_pack_id=wb_scope.character,
                attachment_ids=raw_ids,
            )
            return [{"handle": item["attachment_handle"]} for item in items if item.get("attachment_handle")]
        except Exception:
            return []

    def _workbench_record_input(wb_scope, *, run_id: str, payload: dict[str, Any], source_message_id: str) -> None:
        if wb_scope is None or desktop_workbench is None or not run_id or is_transient_user_turn(payload):
            return
        try:
            desktop_workbench.history_boundary(wb_scope, "")
            text = str(payload.get("message") or "")
            speaker = str(payload.get("actor_display_name") or "我")
            artifacts = _workbench_input_artifacts(wb_scope, payload)
            desktop_workbench.record(
                wb_scope,
                "",
                run_id,
                f"input:{source_message_id}",
                "input",
                {"message_id": source_message_id, "speaker": speaker, "text": text[:1000], "artifacts": artifacts},
                text,
            )
        except Exception as exc:
            logger.warning("desktop_workbench_input_sync_failed error_type=%s", type(exc).__name__)

    class _WorkbenchTurnSync:
        """Pure SQLite workbench mirror for live /think and /think_once turns (never pushes to desktop pet)."""

        def __init__(self, wb_scope, *, run_id: str, attempt: int, payload: dict[str, Any]) -> None:
            self.scope = wb_scope
            self.run_id = run_id
            self.attempt = attempt
            self.transient = is_transient_user_turn(payload)
            self.started = False
            self.final_recorded = False
            self._stream_seq = 0
            self._role_deliver = desktop_workbench.role_delivery(wb_scope, run_id, attempt)
            self._observer = desktop_workbench.observer(wb_scope, "", run_id, epoch=attempt)
            try:
                desktop_workbench.history_boundary(wb_scope, "")
            except Exception as exc:
                logger.warning("desktop_workbench_boundary_sync_failed error_type=%s", type(exc).__name__)

        def record_input(self, payload: dict[str, Any], source_message_id: str) -> None:
            _workbench_record_input(self.scope, run_id=self.run_id, payload=payload, source_message_id=source_message_id)

        def start(self) -> None:
            if not self.transient:
                self.ensure_started()

        def ensure_started(self) -> None:
            if self.started:
                return
            self.started = True
            try:
                desktop_workbench.record(
                    self.scope,
                    "",
                    self.run_id,
                    f"start:{self.attempt}",
                    "run_start",
                    {"attempt": self.attempt, "execution_epoch": self.attempt},
                )
            except Exception as exc:
                logger.warning("desktop_workbench_start_sync_failed error_type=%s", type(exc).__name__)

        def observation_sink(self):
            def sink(kind, data, content):
                if self.transient and kind != "model_retry":
                    return
                try:
                    self._observer(kind, data, content)
                except Exception as exc:
                    logger.warning("desktop_workbench_observation_sync_failed error_type=%s", type(exc).__name__)
            return sink

        def on_stream_event(self, event: Any) -> None:
            if not isinstance(event, dict):
                return
            event_type = str(event.get("type") or "")
            if event_type == "final":
                final_payload = event.get("payload")
                if isinstance(final_payload, dict):
                    self.record_final(final_payload)
                return
            if self.transient:
                return
            if event_type not in _DESKTOP_TURN_EVENT_FIELDS or event_type in _WORKBENCH_SKIPPED_STREAM_EVENTS:
                return
            projected = {
                "type": event_type,
                **{key: event[key] for key in _DESKTOP_TURN_EVENT_FIELDS[event_type] if key in event},
            }
            self._stream_seq += 1
            try:
                self._role_deliver({"_desktop_turn_event": {"sequence": self._stream_seq, "events": [projected]}})
            except Exception as exc:
                logger.warning("desktop_workbench_stream_sync_failed error_type=%s", type(exc).__name__)

        def record_final(self, final_payload: Any) -> None:
            if self.final_recorded or not isinstance(final_payload, dict):
                return
            if self.transient and _is_silent_proactive_frame(final_payload):
                return
            self.ensure_started()
            self.final_recorded = True
            try:
                speech = str(final_payload.get("speech") or "")
                desktop_workbench.record(
                    self.scope,
                    "",
                    self.run_id,
                    f"final:{self.attempt}",
                    "final",
                    desktop_workbench.final_data(final_payload),
                    speech,
                )
            except Exception as exc:
                logger.warning("desktop_workbench_final_sync_failed error_type=%s", type(exc).__name__)

        def record_error(self, exc: Exception) -> None:
            if self.transient and not self.started:
                return
            try:
                desktop_workbench.record(
                    self.scope,
                    "",
                    self.run_id,
                    f"failed:{self.attempt}",
                    "run_error",
                    {"reason": str(getattr(exc, "reason", "") or type(exc).__name__)},
                )
            except Exception as record_exc:
                logger.warning("desktop_workbench_error_sync_failed error_type=%s", type(record_exc).__name__)

    def _plugin_context(payload):
        profile, session, _ = _turn_identity(payload)
        character = str(payload.get("character_pack_id") or "").strip()
        reference = payload.get("_memory_desktop_ref") or (plugin_conversation_ref_issuer(profile_user_id=profile,
            session_id=session, character_pack_id=character) if plugin_conversation_ref_issuer else "")
        return PluginInvocationContext(profile, session, "desktop_pet",
            character_pack_id=character, conversation_ref=reference)

    def _inbound_scope(payload):
        return plugin_turn_router.inbound(_plugin_context(payload)) if plugin_turn_router else nullcontext("")

    def _inbound_processing(inbound, token):
        return plugin_turn_router.processing_inbound(inbound, token) if inbound else nullcontext()

    def _finish_inbound(inbound, *, frame=None, model_status="failed", delivery_status="not_sent", reason=""):
        if inbound:
            if isinstance(frame, dict):
                model_status = "stopped" if frame.get("status") == "stopped" else "completed"
                if frame.get("_transient_final_failure"):
                    model_status, reason = "failed", "desktop_session_turn_incomplete"
            plugin_turn_router.finish_inbound(inbound, model_status=model_status,
                delivery_status=delivery_status, reason=reason)

    async def _publish_plugin_direct_event(request: Request | None, payload: dict[str, Any]) -> None:
        """Publish one desktop direct message as a typed host event.

        Publication is the only side effect: declared subscriptions decide what
        the host does with the event (observe, record, or request a turn).
        """

        profile_user_id, session_id, actor_id = _turn_identity(payload)
        try:
            broker = (
                plugin_event_broker_provider()
                if plugin_event_broker_provider is not None
                else getattr(request.app.state, "akane_plugin_event_broker", None)
                if request is not None
                else None
            )
            if broker is None:
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            log_event(
                "desktop_plugin_event_degraded",
                session_id=session_id,
                profile_user_id=profile_user_id,
                broker_status="broker_unavailable",
                handler_failure_count=0,
            )
            return

        occurred_at = _positive_int(payload.get("timestamp"), default=int(time.time()))
        event_key = str(
            payload.get("source_message_id")
            or payload.get("turn_id")
            or payload.get("turnId")
            or f"desktop:{occurred_at}:{uuid.uuid4().hex}"
        ).strip()
        try:
            character = str(payload.get("character_pack_id") or "").strip()
            reference = payload.get("_memory_desktop_ref") or (plugin_conversation_ref_issuer(profile_user_id=profile_user_id,
                session_id=session_id, character_pack_id=character) if plugin_conversation_ref_issuer else "")
            receipt = await broker.emit(DIRECT_CONVERSATION_EVENT, {
                "conversation_kind": "direct",
                "conversation_id": session_id,
                "actor_id": actor_id,
                "actor_display_name": str(payload.get("actor_display_name") or "").strip(),
                "character_pack_id": character,
                "client_mode": str(payload.get("client_mode") or "desktop_pet").strip(),
                "text": str(payload.get("message") or ""),
                "channel": "desktop_pet",
                "timestamp": occurred_at,
                "attachment_ids": list(payload.get("current_attachment_ids") or ()),
            }, context=PluginInvocationContext(profile_user_id, session_id, "desktop_pet",
                character_pack_id=character, conversation_ref=reference),
                event_key=event_key, occurred_at_ms=occurred_at * 1000)
            if receipt.status == "rejected":
                log_event("desktop_plugin_event_degraded", broker_status=receipt.status,
                          reason=receipt.reason, event_key=event_key)
        except asyncio.CancelledError:
            raise
        except Exception:
            log_event("desktop_plugin_event_degraded", broker_status="publication_failed", event_key=event_key)

    def _positive_int(value: Any, *, default: int) -> int:
        try:
            resolved = int(value or 0)
        except (TypeError, ValueError):
            resolved = 0
        return resolved if resolved > 0 else int(default)

    def _desktop_delivery_is_available() -> bool:
        if desktop_agent_frame_delivery is None:
            return False
        try:
            return desktop_agent_event_available is None or bool(desktop_agent_event_available())
        except Exception:
            return False

    async def _deliver_desktop_frame(frame: dict[str, Any], relay: DesktopTurnEventRelay | None = None, *, delivery=None) -> dict[str, Any]:
        if cancellation_requested():
            return {"ok": False, "status": "cancelled", "reason": "turn_scope_revoked"}
        if _desktop_tool_completion_frame(frame).get("_deliberate_silence") and delivery is None:
            if relay is not None:
                await relay.end()
            return {"ok": True, "status": "not_requested"}
        sender = delivery or desktop_agent_frame_delivery
        if sender is None:
            return {"ok": False, "status": "unavailable", "reason": "desktop_client_unavailable"}
        presentation = _desktop_frame_presentation(frame)
        delivered = sender(relay.final_presentation(presentation) if relay else presentation)
        if hasattr(delivered, "__await__"):
            delivered = await delivered
        return delivered if isinstance(delivered, dict) else {
            "ok": False,
            "status": "failed",
            "reason": "desktop_delivery_result_invalid",
        }

    def _completion_file_summary(results):
        all_ok = all(result.get("ok") for result in results)
        any_ok = any(result.get("ok") for result in results)
        statuses = {str(result.get("status") or "unknown") for result in results}
        completed_status = next(iter(statuses)) if len(statuses) == 1 else "completed"
        return {"ok": all_ok, "status": completed_status if all_ok and results else "not_requested" if all_ok
                else "partial" if any_ok else "failed", "count": len(results), "results": results}

    async def _deliver_completion_files(completion, items, *, delivery=None) -> dict[str, Any]:
        results = []
        for job in completion.direct_jobs():
            events = [event for event in completion.direct_events(job_ids={job.job_id}) if event.get("send_to_user")]
            previous = job.delivery_receipt
            saved = {result["generated_id"]: result for result in previous.get("files", {}).get("results", [])}
            job_results = []
            for event in events:
                generated_id = event["generated_file"]["generated_id"]
                prior = saved.get(generated_id)
                if prior is None and previous.get("stage") == "delivery" and previous.get("status") in {"completed", "failed"}:
                    # Legacy aggregate receipts cannot prove which failed item is safe to retry.
                    prior = {"ok": previous["status"] == "completed",
                             "status": previous.get("delivery_status") if previous["status"] == "completed" else "unknown"}
                job_results.append({"generated_id": generated_id, **(prior or {"ok": False, "status": "not_started"})})
            if not events and saved:
                # Revocation can remove all current events after an interrupted
                # send. It cannot erase earlier ACKs or turn a lost ACK into no send.
                job_results = [dict(result) for result in saved.values()]

            def record_files(*, in_progress=False):
                summary = _completion_file_summary(job_results)
                record_completion_delivery(engine, items, ok=summary["ok"], model_status="not_requested",
                    delivery_status=summary["status"], files=summary, job_ids={job.job_id}, retain_file_results=True,
                    files_in_progress=in_progress)

            for event, result in zip(events, job_results):
                if result.get("ok") or result.get("status") not in {"failed", "not_started"}:
                    continue
                target = event["generated_file"]
                # Persist uncertainty before crossing the transport boundary. An interrupted
                # or lost ACK must not become permission to send the same picture again.
                result.update(ok=False, status="unknown")
                record_files(in_progress=True)
                with cancellation_scope(lambda target=target, job_id=job.job_id:
                                        not completion.allows_file_target(target, job_ids={job_id})):
                    try:
                        delivered = await _deliver_desktop_frame({
                            "status": "ok", "speech": "", "speech_segments": [],
                            "_deliberate_silence": True, "tool_events": [event],
                            "client_mode": "desktop_pet"}, delivery=delivery)
                    except Exception as exc:
                        delivered = {"ok": False, "status": "unknown", "reason": type(exc).__name__}
                result.pop("reason", None)
                if delivered.get("reason") == "desktop_delivery_result_invalid":
                    delivered = {**delivered, "status": "unknown"}
                result.update(delivered)
                record_files(in_progress=True)
            if events or previous.get("stage") != "delivery" or previous.get("status") == "processing":
                record_files()
            results.extend(job_results)
        return _completion_file_summary(results)

    async def _reserve_desktop_turn(payload: dict[str, Any]) -> dict[str, Any]:
        policy = getattr(engine, "owner_private_policy", None)
        if policy is not None:
            policy.note_input(payload, source_id=payload.get("source_message_id") or "")
        if not isinstance(session_work_queue, DurableSessionWorkQueue):
            return {"ok": True, "status": "unmanaged"}
        profile_user_id, session_id, _actor_id = _turn_identity(payload)
        source_event_id = str(payload.get("source_message_id") or f"desktop:{uuid.uuid4().hex}").strip()
        payload["source_message_id"] = source_event_id
        persisted = await session_work_queue.enqueue(
            session_key=_session_key(payload),
            profile_user_id=profile_user_id,
            session_id=session_id,
            kind="turn",
            payload={"turn_payload": dict(payload)},
            source="desktop_pet",
            source_event_id=source_event_id,
            schedule=False,
        )
        if not persisted.get("ok"):
            return persisted
        existing = persisted.get("item")
        existing_status = str(getattr(existing, "status", "") or "")
        item_id = str(persisted.get("item_id") or getattr(existing, "item_id", "") or "")
        if persisted.get("status") == "duplicate" and existing_status in {"claimed", "committed"}:
            return {
                "ok": True,
                "status": "duplicate",
                "reason": f"source_event_already_{existing_status}",
                "item_id": item_id,
            }
        if persisted.get("status") == "duplicate" and existing_status == "failed":
            return {"ok": False, "status": "failed", "reason": "source_event_previously_failed"}
        session_key = _session_key(payload)
        claim = await session_work_queue.claim_for_active_turn(session_key, item_id)
        if not claim.get("ok"):
            await session_work_queue.schedule_session(session_key)
            return {
                "ok": True,
                "status": "queued",
                "reason": str(claim.get("reason") or "session_inbox_waiting"),
                "item_id": item_id,
                "session_key": session_key,
            }
        payload["memory_idempotency_key"] = f"session-inbox:{item_id}"
        return {
            "ok": True,
            "status": "claimed",
            "reason": "desktop_turn_claimed",
            "item_id": item_id,
            "claim_token": str(claim.get("claim_token") or ""),
            "session_key": session_key,
            "items": list(claim.get("items") or [claim["item"]]),
        }

    async def _settle_desktop_turn(reservation: dict[str, Any], *, completed: bool, reason: str = "") -> None:
        if reservation.get("status") != "claimed" or not isinstance(
            session_work_queue,
            DurableSessionWorkQueue,
        ):
            return
        item_id = str(reservation.get("item_id") or "")
        claim_token = str(reservation.get("claim_token") or "")
        session_key = str(reservation.get("session_key") or "")
        try:
            if completed:
                result = await session_work_queue.commit_claim(item_id, claim_token=claim_token)
            else:
                result = await session_work_queue.requeue_claim(
                    item_id,
                    claim_token=claim_token,
                    error=str(reason or "desktop_turn_interrupted"),
                )
                if result.get("ok"):
                    await session_work_queue.schedule_session(session_key)
        except Exception as exc:
            log_event(
                "desktop_session_receipt_failed",
                item_id=item_id,
                status="exception",
                reason=exc.__class__.__name__,
            )
            return
        if not result.get("ok"):
            log_event(
                "desktop_session_receipt_failed",
                item_id=item_id,
                status=str(result.get("status") or "failed"),
                reason=str(result.get("reason") or "session_receipt_settlement_failed"),
            )

    async def _submit_plugin_agent_event(
        event_request: HostTurnIntent,
        resolved_reference: dict[str, str],
    ) -> HostTurnResult:
        """Run a plugin event through the ordinary desktop Agent path."""

        try:
            event_request = normalize_turn_intent(event_request)
        except HostTurnError as exc:
            return HostTurnResult(False, "rejected", exc.reason)
        if event_request.requires_queue and not isinstance(session_work_queue, DurableSessionWorkQueue):
            return HostTurnResult(False, "rejected", "agent_turn_queue_unavailable")
        if str(resolved_reference.get("channel") or "") != "desktop_pet":
            return HostTurnResult(False, "rejected", "event_context_unresolved")
        session_id = str(resolved_reference.get("session") or "").strip()
        profile_user_id = str(resolved_reference.get("profile") or "").strip()
        character_pack_id = str(resolved_reference.get("character") or "").strip()
        recipient = str(resolved_reference.get("recipient") or "").strip()
        if (
            str(resolved_reference.get("kind") or "") != "direct"
            or not session_id
            or not profile_user_id
            or not character_pack_id
            or recipient != f"desktop:{session_id}"
        ):
            return HostTurnResult(False, "rejected", "event_context_unresolved")
        message = str(event_request.message or "").strip()
        timestamp = completion_timestamp(event_request, int(time.time()))
        payload: dict[str, Any] = {
            "user_id": session_id,
            "session_id": session_id,
            "real_user_id": profile_user_id,
            "actor_stable_id": "host:plugin_event",
            # The event remains a system stimulus, but its signed desktop
            # conversation owns the same approval policy as a human turn.
            "actor_profile_user_id": profile_user_id,
            "authorization_profile_user_id": profile_user_id,
            "message": message,
            "memory_message": message,
            "timestamp": timestamp,
            "client_mode": ClientMode.DESKTOP_PET.value,
            "_memory_desktop_ref": event_request.conversation_ref,
            "client_capabilities": list(resolved_reference.get("client_capabilities"))
                if isinstance(resolved_reference.get("client_capabilities"), list)
                else list(default_capabilities_for_mode(ClientMode.DESKTOP_PET)),
            "character_pack_id": character_pack_id,
            "turn_kind": "plugin_event",
            "plugin_text_delivery": getattr(event_request, "presentation_mode", "default"),
            "plugin_text_prefix": getattr(event_request, "presentation_prefix", ""),
            "plugin_text_suffix": getattr(event_request, "presentation_suffix", ""),
            "transient_user_message": getattr(event_request, "memory_mode", "current_turn") == "current_turn",
            "plugin_external_event": event_request.event_payload(),
            "memory_idempotency_key": str(getattr(event_request, "idempotency_key", "") or "").strip(),
            "plugin_text_strip_leading_addresses": list(
                getattr(event_request, "strip_leading_addresses", ())
            ),
            "message_addressing": {
                "mode": "current_request",
                "trigger": "plugin_event",
                "addressed_to_assistant": True,
                "explicit_assistant_mention": False,
                "primary_target": {"actor_id": "assistant"},
                "mentions": [],
            },
        }
        payload.update(turn_kind=str(getattr(event_request, "turn_kind", "") or "plugin_event"),
            initiative_rule_id=str(getattr(event_request, "initiative_rule_id", "") or ""),
            initiative_fire=getattr(event_request, "initiative_fire", None))
        if event_request.source == "host.goals" and event_request.event_type == "goal.continue":
            continuation = getattr(engine, "goal_continuation", None)
            envelope = (event_request.data or {}).get("continuation") if isinstance(event_request.data, dict) else None
            if continuation is None or not continuation.restore_authority(payload, envelope):
                return HostTurnResult(False, "stopped", "goal_continuation_expired", "not_sent")
        if isinstance(session_work_queue, DurableSessionWorkQueue):
            source_event_id = str(
                getattr(event_request, "idempotency_key", "") or event_request.trace_id or ""
            ).strip()
            queued = await session_work_queue.enqueue(
                session_key=_session_key(payload),
                profile_user_id=profile_user_id,
                session_id=session_id,
                kind="turn",
                payload={
                    "turn_payload": payload,
                    **({"plugin_turn_request_id": event_request.request_id} if event_request.request_id else {}),
                    "host_completion": completion_metadata(event_request, resolved_reference),
                },
                source="desktop_pet",
                source_event_id=f"plugin-turn:{event_request.request_id}" if event_request.request_id else source_event_id,
                input_fingerprint=completion_input_fingerprint(event_request, resolved_reference),
            )
            if not queued.get("ok"):
                return HostTurnResult(
                    False,
                    "failed",
                    str(queued.get("reason") or "agent_event_queue_failed"),
                    "not_sent",
                )
            queued_item = queued.get("item")
            queued_status = str(getattr(queued_item, "status", "") or "")
            if queued_status == "failed":
                return HostTurnResult(False, "failed", "agent_event_previously_failed", "not_sent")
            delivery_status = "suppressed" if queued_status == "committed" else "queued"
            return HostTurnResult(True, "accepted", "", delivery_status, str(getattr(queued_item, "item_id", "")))
        if not _desktop_delivery_is_available():
            return HostTurnResult(False, "host_unavailable", "desktop_client_unavailable")
        relay = DesktopTurnEventRelay(payload, desktop_agent_event_delivery,
                                     suppress_text=getattr(event_request, "presentation_mode", "default") == "single_message")
        profile_user_id, session_id, _ = _coordination_identity(payload)
        async with relay, turn_coordinator.hold(
            profile_user_id,
            session_id,
            actor_id=payload["actor_stable_id"],
            channel="desktop_pet",
            turn_kind=payload["turn_kind"],
            memory_domain=character_pack_id,
        ) as turn_control_id:
            payload["_turn_control_id"] = turn_control_id
            try:
                frame = await process_background_desktop_turn(engine, payload, relay)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("desktop plugin Agent event failed")
                await relay.end(failed=True)
                return HostTurnResult(False, "failed", "agent_event_turn_failed", "not_sent")
            if not isinstance(frame, dict) or bool(frame.get("_transient_final_failure")):
                await relay.end(failed=True)
                return HostTurnResult(False, "failed", "agent_event_turn_incomplete", "not_sent")
            if frame.get("status") == "stopped" or cancellation_requested():
                await relay.end(stopped=True)
                return HostTurnResult(False, "stopped", "agent_event_turn_stopped", "not_sent")

            presentation = _desktop_agent_event_presentation(frame, event_request)
            try:
                delivered = desktop_agent_frame_delivery(relay.final_presentation(presentation))
                if hasattr(delivered, "__await__"):
                    delivered = await delivered
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("desktop plugin Agent frame delivery failed")
                return HostTurnResult(False, "failed", "agent_event_delivery_failed", "not_sent")
            delivery_result = delivered if isinstance(delivered, dict) else {}
            if delivery_result.get("ok") is not True:
                return HostTurnResult(
                    False,
                    "failed",
                    str(delivery_result.get("reason") or "agent_event_delivery_failed"),
                    str(delivery_result.get("status") or "not_sent"),
                )
            if payload.get("initiative_rule_id"):
                engine._note_initiative_turn_outcome(payload=payload, delivery={"frame": frame,
                    "send_result": delivery_result, "reply_messages": [frame.get("speech", "")],
                    "final_frame_received": True}, profile_user_id=profile_user_id, session_id=session_id,
                    character_pack_id=character_pack_id)
            return HostTurnResult(True, "completed", "", str(delivery_result.get("status") or "queued"))

    if plugin_agent_event_handler_registrar is not None:
        plugin_agent_event_handler_registrar("desktop_pet", _submit_plugin_agent_event)

    def _agent_message_already_recorded(payload, profile_user_id, session_id):
        event = payload.get("plugin_external_event") or {}
        if event.get("event_type") != "agent.message" or event.get("source") != "host.agent_messages":
            return False
        message_id = (event.get("data") or {}).get("message_id", "")
        return bool(message_id and engine.agent_messages.parent_message_recorded(
            message_id, owner=HostJobOwner(profile_user_id, session_id)))

    async def _handle_queued_desktop_work(_key: str, items: list[SessionInboxItem]) -> None:
        if not items:
            raise ValueError("desktop_session_work_items_required")
        item = items[0]
        request_id = str(item.payload.get("plugin_turn_request_id") or "")
        if request_id:
            if plugin_turn_router is None:
                raise HostTurnError("agent_turn_scope_expired")
            plugin_turn_router.require_pending(request_id)
        payload = dict(item.payload.get("turn_payload") or {})
        envelope = payload.get("_goal_continuation")
        if envelope is not None:
            continuation = getattr(engine, "goal_continuation", None)
            if continuation is None or continuation.validate_envelope(envelope) is None:
                return
        profile_user_id, session_id, actor_id = _turn_identity(payload)
        if profile_user_id != item.profile_user_id or session_id != item.session_id:
            raise ValueError("desktop_session_work_identity_mismatch")
        profile_user_id, session_id, actor_id = _coordination_identity(payload)
        # Live collection can settle the input before its queued wake runs.
        # Retire it even when no desktop delivery is currently available.
        if _agent_message_already_recorded(payload, profile_user_id, session_id):
            return
        view_delivery = desktop_workbench.queued_delivery(item, payload) if desktop_workbench else None
        wb_scope = _workbench_scope(payload) if view_delivery else None
        if view_delivery is None and not _desktop_delivery_is_available():
            raise RetryableSessionWorkError(
                "desktop_client_unavailable",
                retry_delay_seconds=5.0,
            )
        payload.setdefault("client_mode", ClientMode.DESKTOP_PET.value)
        payload.setdefault(
            "client_capabilities",
            list(default_capabilities_for_mode(ClientMode.DESKTOP_PET)),
        )
        mirror = None
        if view_delivery is not None:
            mirror = DesktopEventMirror(desktop_agent_event_delivery, available=desktop_agent_event_available)

            def _dual_queued_delivery(envelope):
                result = view_delivery(envelope)
                mirror.enqueue(envelope)
                return result

            active_delivery = _dual_queued_delivery
        else:
            active_delivery = desktop_agent_event_delivery
        relay = DesktopTurnEventRelay(payload, active_delivery,
                                     phase="resuming" if item.attempts > 1 else "queued",
                                     defer_start=bool(completion_batch_key(item)))
        if not completion_batch_key(item) and not request_id:
            payload["memory_idempotency_key"] = f"session-inbox:{item.item_id}"
        try:
            with _inbound_scope(payload) if not payload.get("plugin_external_event") else nullcontext("") as inbound:
                if not payload.get("plugin_external_event"):
                    await _publish_plugin_direct_event(None, payload)
                async with relay, turn_coordinator.hold(
                    profile_user_id,
                    session_id,
                    actor_id=f"desktop:{profile_user_id}" if request_id else actor_id,
                    channel="desktop_pet",
                    turn_kind=str(payload.get("turn_kind") or ""),
                    memory_domain=str(payload.get("character_pack_id") or ""),
                ) as turn_control_id:
                    with session_work_queue.active_turn(items, turn_control_id):
                        # The previous turn may collect it while this handler waits
                        # for ownership; only the check inside the hold closes that race.
                        if _agent_message_already_recorded(payload, profile_user_id, session_id):
                            return
                        if view_delivery and wb_scope is not None:
                            desktop_workbench.history_boundary(wb_scope, "")
                            desktop_workbench.record(wb_scope, "", item.item_id,
                                f"start:{item.attempts}", "run_start", {"attempt": item.attempts, "execution_epoch": item.attempts})
                        if completion_batch_key(item) or request_id:
                            await session_work_queue.begin_processing(items)
                        if completion_batch_key(item):
                            completion = prepare_completion_turn(engine, items)
                            payload, prepared_frame = completion.payload, completion.prepared_frame
                            payload.setdefault("client_mode", ClientMode.DESKTOP_PET.value)
                            payload.setdefault("client_capabilities", list(default_capabilities_for_mode(ClientMode.DESKTOP_PET)))
                        else:
                            completion, prepared_frame = None, None
                        payload["_turn_control_id"] = turn_control_id
                        if request_id:
                            apply_turn_intent(payload, plugin_turn_router.begin(request_id, turn_control_id))
                        receipt_job_ids = completion.model_job_ids if completion else None
                        files = None
                        if completion:
                            # Direct artifacts do not depend on another Job's model followup.
                            # Keep explicit turn stops and each file's own revocation, but do not
                            # apply the required-model Job's scope to independent direct Jobs.
                            with cancellation_scope(lambda: turn_coordinator.stop_requested(turn_control_id)):
                                files = await _deliver_completion_files(completion, items, delivery=active_delivery if view_delivery else None)
                        with completion.processing(turn_coordinator, turn_control_id, model_only=True) if completion else nullcontext():
                            with plugin_turn_router.processing(request_id) if request_id else _inbound_processing(inbound, turn_control_id):
                                if prepared_frame is not None:
                                    frame, model_status = prepared_frame, "not_requested"
                                elif cancellation_requested():
                                    frame, model_status = {"status": "stopped", "speech": ""}, "not_requested"
                                else:
                                    sink = (desktop_workbench.observer(wb_scope, "", item.item_id,
                                            epoch=item.attempts) if view_delivery and wb_scope is not None else None)
                                    with observation_scope(sink):
                                        frame = await process_background_desktop_turn(engine, payload, relay)
                                    model_status = "stopped" if isinstance(frame, dict) and frame.get("status") == "stopped" else "completed"
                            if cancellation_requested():
                                frame = {"status": "stopped", "speech": ""}
                            if prepared_frame is not None:
                                await relay.end()
                                if files and not files["ok"]:
                                    raise SessionWorkError("host_completion_file_delivery_incomplete")
                                return
                            if isinstance(frame, dict) and frame.get("status") == "stopped":
                                await relay.end(stopped=True)
                                record_completion_delivery(engine, items, ok=False, model_status=model_status,
                                    delivery_status="not_sent", reason="host_completion_stopped", job_ids=receipt_job_ids)
                                _finish_inbound(inbound, frame=frame)
                                if request_id:
                                    plugin_turn_router.finish(request_id, model_status="stopped",
                                                              reason=str(frame.get("reason") or ""))
                                return
                            if not isinstance(frame, dict) or bool(frame.get("_transient_final_failure")):
                                if completion_batch_key(item):
                                    raise SessionWorkError("host_completion_turn_incomplete")
                                raise RuntimeError("desktop_session_turn_incomplete")
                            try:
                                model_delivery = await _deliver_desktop_frame(frame, relay, delivery=active_delivery if view_delivery else None)
                                delivery_result = model_delivery
                                if files and (not files["ok"] or model_delivery.get("status") == "not_requested"):
                                    delivery_result = {"ok": files["ok"], "status": files["status"],
                                                       "reason": "" if files["ok"] else "host_completion_file_delivery_incomplete"}
                            except Exception:
                                _finish_inbound(inbound, frame=frame, delivery_status="failed", reason="agent_turn_delivery_failed")
                                if request_id:
                                    plugin_turn_router.finish(request_id, model_status="completed", delivery_status="failed",
                                                              reason="agent_turn_delivery_failed")
                                raise
                            record_completion_delivery(engine, items, ok=model_delivery.get("ok") is True,
                                model_status=model_status, delivery_status=str(model_delivery.get("status") or "failed"),
                                reason="" if model_delivery.get("ok") else "host_completion_frame_delivery_failed",
                                files=files, files_for_direct_jobs=True, job_ids=receipt_job_ids)
                            if delivery_result.get("ok") is not True:
                                _finish_inbound(inbound, frame=frame, delivery_status=str(delivery_result.get("status") or "failed"), reason="agent_turn_delivery_failed")
                                if request_id:
                                    plugin_turn_router.finish(request_id, model_status="completed",
                                        delivery_status=str(delivery_result.get("status") or "failed"), reason="agent_turn_delivery_failed")
                                if completion_batch_key(item):
                                    raise SessionWorkError("host_completion_frame_delivery_failed")
                                raise RuntimeError(str(delivery_result.get("reason") or "desktop_delivery_failed"))
                            if request_id:
                                plugin_turn_router.finish(request_id, model_status="completed",
                                                          delivery_status=str(delivery_result.get("status") or "queued"))
                            _finish_inbound(inbound, frame=frame, delivery_status=str(delivery_result.get("status") or "queued"))
                            if payload.get("initiative_rule_id"):
                                engine._note_initiative_turn_outcome(payload=payload, delivery={"frame": frame,
                                    "send_result": delivery_result, "reply_messages": [frame.get("speech", "")],
                                    "final_frame_received": True}, profile_user_id=profile_user_id, session_id=session_id,
                                    character_pack_id=str(payload.get("character_pack_id") or ""))
                            log_event(
                                "desktop_session_work_completed",
                                session_id=session_id,
                                profile_user_id=profile_user_id,
                                source_event_id=item.source_event_id,
                                delivery_status=str(delivery_result.get("status") or "queued"),
                                batch_count=len(items),
                            )
        finally:
            if mirror is not None:
                await mirror.close()


    def _desktop_session_work_error(
        _key: str,
        items: list[SessionInboxItem],
        exc: BaseException,
    ) -> None:
        item = items[0] if items else None
        continuation = getattr(engine, "goal_continuation", None)
        if continuation is not None:
            continuation.on_queue_error(_key)
        if not isinstance(exc, RetryableSessionWorkError):
            record_completion_error(engine, items, exc)
        request_id = str(item.payload.get("plugin_turn_request_id") or "") if item else ""
        if request_id and plugin_turn_router is not None and not isinstance(exc, RetryableSessionWorkError):
            plugin_turn_router.fail(request_id, exc)
        log_event(
            "desktop_session_work_deferred"
            if isinstance(exc, RetryableSessionWorkError)
            else "desktop_session_work_failed",
            session_id=str(getattr(item, "session_id", "") or ""),
            profile_user_id=str(getattr(item, "profile_user_id", "") or ""),
            source_event_id=str(getattr(item, "source_event_id", "") or ""),
            reason=str(getattr(exc, "reason", "") or exc.__class__.__name__),
        )

    if isinstance(session_work_queue, DurableSessionWorkQueue):
        session_work_queue.register_handler(
            "desktop_pet",
            _handle_queued_desktop_work,
            on_error=_desktop_session_work_error,
            batch_key=completion_batch_key,
        )

    async def _control_payload(request: Request) -> dict[str, Any] | JSONResponse:
        try:
            payload = await request.json()
        except Exception as exc:
            return JSONResponse(
                build_desktop_pet_error_payload(
                    error="invalid_json",
                    message=f"无法读取控制请求：{str(exc)[:160]}",
                    retryable=False,
                ),
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        if not isinstance(payload, dict):
            return JSONResponse(
                build_desktop_pet_error_payload(
                    error="invalid_payload",
                    message="turn control payload must be a JSON object",
                    retryable=False,
                ),
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        _stamp_desktop_origin(request, payload)
        return payload

    @router.post("/think/steer")
    async def steer_turn(request: Request):
        payload = await _control_payload(request)
        if isinstance(payload, JSONResponse):
            return payload
        profile_user_id, session_id, actor_id = _coordination_identity(payload)
        if not isinstance(session_work_queue, DurableSessionWorkQueue):
            return JSONResponse({"ok": False, "status": "rejected", "reason": "agent_turn_queue_unavailable"},
                status_code=503, headers={"Cache-Control": "no-store"})
        if not turn_coordinator.is_busy(
            profile_user_id,
            session_id,
        ):
            result = turn_coordinator.offer_steer(
                profile_user_id=profile_user_id,
                session_id=session_id,
                actor_id=actor_id,
                content=payload.get("message"),
                timestamp=int(payload.get("timestamp") or time.time()),
                actor_display_name=payload.get("actor_display_name"),
                channel="desktop_pet",
                current_attachment_ids=payload.get("current_attachment_ids"),
                memory_domain=str(payload.get("character_pack_id") or ""),
            )
            status_code = 202 if result.get("ok") else (409 if result.get("status") == "finalizing" else 404)
            if result.get("ok"):
                steer_source_id = str(payload.get("source_message_id") or f"steer:{uuid.uuid4().hex}")
                _workbench_record_input(_workbench_scope(payload), run_id=steer_source_id,
                                        payload=payload, source_message_id=steer_source_id)
            return JSONResponse(result, status_code=status_code, headers={"Cache-Control": "no-store"})

        reservation = await _reserve_desktop_turn(payload)
        if not reservation.get("ok"):
            return JSONResponse(reservation, status_code=409, headers={"Cache-Control": "no-store"})
        if reservation.get("status") in {"queued", "duplicate"}:
            if reservation.get("status") == "queued":
                queued_item_id = str(reservation.get("item_id") or "")
                source_message_id = str(payload.get("source_message_id") or queued_item_id)
                _workbench_record_input(_workbench_scope(payload), run_id=queued_item_id,
                                        payload=payload, source_message_id=source_message_id)
            return JSONResponse(reservation, status_code=202, headers={"Cache-Control": "no-store"})
        item_id = str(reservation.get("item_id") or "")
        result = session_work_queue.offer_steer(turn_coordinator, item=reservation["items"][0],
            profile_user_id=profile_user_id,
            session_id=session_id,
            actor_id=actor_id,
            content=payload.get("message"),
            timestamp=int(payload.get("timestamp") or time.time()),
            actor_display_name=payload.get("actor_display_name"),
            channel="desktop_pet",
            source_id=f"steer_{item_id}",
            memory_domain=str(payload.get("character_pack_id") or ""),
            current_attachment_ids=payload.get("current_attachment_ids"),
        )
        if result.get("ok"):
            source_message_id = str(payload.get("source_message_id") or item_id)
            _workbench_record_input(_workbench_scope(payload), run_id=item_id,
                                    payload=payload, source_message_id=source_message_id)
            return JSONResponse(result, status_code=202, headers={"Cache-Control": "no-store"})
        requeued = await session_work_queue.requeue_claim(
            item_id,
            claim_token=str(reservation.get("claim_token") or ""),
            error=str(result.get("reason") or "steer_not_accepted"),
        )
        if not requeued.get("ok"):
            return JSONResponse(requeued, status_code=409, headers={"Cache-Control": "no-store"})
        await session_work_queue.schedule_session(str(reservation.get("session_key") or ""))
        source_message_id = str(payload.get("source_message_id") or item_id)
        _workbench_record_input(_workbench_scope(payload), run_id=item_id,
                                payload=payload, source_message_id=source_message_id)
        return JSONResponse(
            {"ok": True, "status": "queued", "reason": "steer_not_accepted_requeued"},
            status_code=202,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/think/presence")
    async def private_presence(request: Request):
        payload = await _control_payload(request)
        if isinstance(payload, JSONResponse):
            return payload
        policy = getattr(engine, "owner_private_policy", None)
        scope = policy.resolve(payload, character=engine._resolve_payload_character_pack_id(payload)) if policy else None
        result = {"ok": True, "shared": bool(scope and scope.shared), "busy": False,
                  "last_user_at": 0, "last_reply_at": 0}
        if scope and scope.shared:
            profile, session = scope.memory_identity
            result.update(await asyncio.to_thread(policy.activity, scope.character))
            result["busy"] = turn_coordinator.is_busy(profile, session) or bool(
                session_work_queue and session_work_queue.has_work(f"{profile}\0{session}"))
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/think/stop")
    async def stop_turn(request: Request):
        payload = await _control_payload(request)
        if isinstance(payload, JSONResponse):
            return payload
        profile_user_id, session_id, actor_id = _coordination_identity(payload)
        result = turn_coordinator.request_stop(
            profile_user_id=profile_user_id,
            session_id=session_id,
            actor_id=actor_id,
        )
        status_code = 202 if result.get("ok") else (409 if result.get("status") == "finalizing" else 404)
        return JSONResponse(result, status_code=status_code, headers={"Cache-Control": "no-store"})

    async def _admit_desktop_turn(
        request: Request,
        *,
        route_name: str,
        started_at: float | None = None,
    ) -> tuple[dict[str, Any], Any, dict[str, Any]] | JSONResponse:
        try:
            payload = await request.json()
        except Exception as exc:
            if started_at is not None:
                runtime_metrics.observe_request(route_name, duration_ms=(time.perf_counter() - started_at) * 1000, ok=False)
            return JSONResponse(
                build_desktop_pet_error_payload(
                    error="invalid_json",
                    message=f"无法读取 /{route_name} 请求：{str(exc)[:160]}",
                    retryable=False,
                ),
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        if not isinstance(payload, dict):
            if started_at is not None:
                runtime_metrics.observe_request(route_name, duration_ms=(time.perf_counter() - started_at) * 1000, ok=False)
            return JSONResponse(
                build_desktop_pet_error_payload(
                    error="invalid_payload",
                    message=f"/{route_name} payload must be a JSON object",
                    retryable=False,
                ),
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        _stamp_desktop_origin(request, payload)
        guard_decision = public_guard.try_acquire()
        if not guard_decision.allowed:
            runtime_metrics.incr("public_guard_blocked_total", 1)
            runtime_metrics.incr(f"public_guard_blocked_{guard_decision.reason}_total", 1)
            log_event(
                "public_guard_blocked",
                route=route_name,
                reason=guard_decision.reason,
                message=guard_decision.message,
                session_id=str(payload.get("user_id") or ""),
            )
            raise HTTPException(status_code=429, detail=guard_decision.message)

        try:
            reservation = await _reserve_desktop_turn(payload)
        except BaseException:
            # Execution has not taken ownership yet, including when the
            # durable inbox wait is cancelled before a response is created.
            if guard_decision.acquired:
                public_guard.release()
            raise
        if not reservation.get("ok"):
            if guard_decision.acquired:
                public_guard.release()
            if started_at is not None:
                runtime_metrics.observe_request(route_name, duration_ms=(time.perf_counter() - started_at) * 1000, ok=False)
            return JSONResponse(reservation, status_code=409, headers={"Cache-Control": "no-store"})
        if reservation.get("status") in {"queued", "duplicate"}:
            if guard_decision.acquired:
                public_guard.release()
            if reservation.get("status") == "queued":
                queued_item_id = str(reservation.get("item_id") or "")
                source_message_id = str(payload.get("source_message_id") or queued_item_id)
                _workbench_record_input(_workbench_scope(payload), run_id=queued_item_id,
                                        payload=payload, source_message_id=source_message_id)
            if started_at is not None:
                runtime_metrics.observe_request(route_name, duration_ms=(time.perf_counter() - started_at) * 1000, ok=True)
            return JSONResponse(
                {
                    "type": "turn_queued",
                    "contract_version": DESKTOP_PET_CONTRACT_VERSION,
                    "status": str(reservation.get("status") or "queued"),
                    "reason": str(reservation.get("reason") or "session_inbox_waiting"),
                },
                status_code=202,
                headers={"Cache-Control": "no-store", "X-Akane-Contract": DESKTOP_PET_CONTRACT_VERSION},
            )
        return payload, guard_decision, reservation

    @router.post("/think")
    async def think(request: Request):
        admitted = await _admit_desktop_turn(request, route_name="think")
        if isinstance(admitted, JSONResponse):
            return admitted
        payload, guard_decision, reservation = admitted
        wb_scope = _workbench_scope(payload)
        source_message_id = str(payload.get("source_message_id") or f"desktop:{uuid.uuid4().hex}")
        wb_run_id = str(reservation["items"][0].item_id) if reservation.get("items") else source_message_id
        wb_attempt = int(reservation["items"][0].attempts) if reservation.get("items") else 1
        wb_sync = _WorkbenchTurnSync(wb_scope, run_id=wb_run_id, attempt=wb_attempt, payload=payload) if wb_scope is not None else None
        if wb_sync is not None:
            wb_sync.record_input(payload, source_message_id)

        stream_outcome = {"ok": False, "disconnected": False}

        async def _stream_active(inbound, turn_control_id):
            started_at = time.perf_counter()
            partial = {
                "emotion": "",
                "speech": "",
                "event_count": 0,
            }
            turn_events = None
            ok = False
            disconnected = False
            final_frame = None
            with _inbound_processing(inbound, turn_control_id):
                try:
                    # Keep an explicit handle so a client-side abort closes the
                    # engine stream in the same response cleanup path.  Relying on
                    # generator garbage collection can inject GeneratorExit into
                    # the inner stream from a different context, leaving an open
                    # MemCore turn behind for the next desktop-pet message.
                    turn_events = iterate_turn_events(lambda: engine.process_turn_stream(payload))
                    async for event in turn_events:
                        partial["event_count"] = int(partial.get("event_count", 0)) + 1
                        event_type = str(event.get("type") or "")
                        if event_type == "ui":
                            partial["emotion"] = str(event.get("emotion") or partial.get("emotion") or "")
                        elif event_type == "speech_chunk":
                            partial["speech"] = str(partial.get("speech") or "") + str(event.get("text") or "")
                        if str(event.get("type") or "") == "final":
                            final_payload = event.get("payload")
                            if isinstance(final_payload, dict):
                                final_frame = final_payload
                                print_debug(payload, final_payload)
                                log_turn_result(
                                    "think",
                                    payload,
                                    final_payload,
                                    (time.perf_counter() - started_at) * 1000,
                                    log_event=log_event,
                                )
                                partial["emotion"] = str(final_payload.get("emotion") or partial.get("emotion") or "")
                                partial["speech"] = str(final_payload.get("speech") or partial.get("speech") or "")
                        if wb_sync is not None:
                            wb_sync.on_stream_event(event)
                        yield json.dumps(event, ensure_ascii=False) + "\n"
                    ok = True
                    stream_outcome["ok"] = True
                except (GeneratorExit, asyncio.CancelledError):
                    disconnected = True
                    stream_outcome["disconnected"] = True
                    raise
                except Exception as exc:
                    if wb_sync is not None:
                        wb_sync.record_error(exc)
                    yield json.dumps(
                        {
                            "type": "stream_error",
                            "contract_version": DESKTOP_PET_CONTRACT_VERSION,
                            "error": "think_stream_failed",
                            "message": f"stream failed: {exc}",
                            "retryable": True,
                            "partial": partial,
                        },
                        ensure_ascii=False,
                    ) + "\n"
                    log_event("think_stream_error", session_id=str(payload.get("user_id") or ""), message=str(exc), partial=partial)
                finally:
                    if turn_events is not None:
                        with CancelScope(shield=True):
                            await turn_events.aclose()
                    _finish_inbound(inbound, frame=final_frame,
                        delivery_status="disconnected" if disconnected else "streamed" if ok else "failed",
                        reason="client_disconnected" if disconnected else "" if ok and final_frame is not None else "think_stream_incomplete")
                    duration_ms = (time.perf_counter() - started_at) * 1000
                    runtime_metrics.observe_request("think_stream", duration_ms=duration_ms, ok=ok)
                    if not disconnected:
                        yield json.dumps(
                            {
                                "type": "stream_end",
                                "contract_version": DESKTOP_PET_CONTRACT_VERSION,
                                "status": "ok" if ok else "error",
                                "partial": partial,
                            },
                            ensure_ascii=False,
                        ) + "\n"

        async def _stream():
            lease = session_work_queue.keep_claim_alive(reservation["items"]) if reservation.get("items") else nullcontext()
            with _inbound_scope(payload) as inbound:
                try:
                    async with lease:
                        # Receipt precedes plugin publication and session-lock waits.
                        # It confirms delivery without claiming generation has begun.
                        yield json.dumps({
                            "type": "stream_start",
                            "contract_version": DESKTOP_PET_CONTRACT_VERSION,
                            "phase": "received",
                        }, ensure_ascii=False) + "\n"
                        await _publish_plugin_direct_event(request, payload)
                        profile_user_id, session_id, actor_id = _coordination_identity(payload)
                        async with turn_coordinator.hold(
                            profile_user_id, session_id, actor_id=actor_id, channel="desktop_pet",
                            memory_domain=str(payload.get("character_pack_id") or ""),
                        ) as turn_control_id:
                            with session_work_queue.active_turn(reservation["items"], turn_control_id) if reservation.get("items") else nullcontext():
                                payload["_turn_control_id"] = turn_control_id
                                if wb_sync is not None:
                                    wb_sync.start()
                                active_stream = _stream_active(inbound, turn_control_id)
                                try:
                                    with observation_scope(wb_sync.observation_sink() if wb_sync is not None else None):
                                        async for chunk in active_stream:
                                            yield chunk
                                finally:
                                    with CancelScope(shield=True):
                                        await active_stream.aclose()
                except (GeneratorExit, asyncio.CancelledError):
                    stream_outcome["disconnected"] = True
                    raise
                finally:
                    # One cleanup owner, including cancellation while waiting
                    # for the normal session lock or at stream_start.
                    with CancelScope(shield=True):
                        await _settle_desktop_turn(reservation, completed=stream_outcome["ok"],
                            reason="client_disconnected" if stream_outcome["disconnected"] else "think_stream_failed")
                        if guard_decision.acquired:
                            public_guard.release()

        return StreamingResponse(
            _stream(),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-store",
                "X-Akane-Contract": DESKTOP_PET_CONTRACT_VERSION,
                # Tell nginx not to buffer streamed NDJSON chunks; otherwise UI
                # state like BGM / choices may appear only after a refresh.
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/think_once")
    async def think_once(request: Request):
        started_at = time.perf_counter()
        admitted = await _admit_desktop_turn(request, route_name="think_once", started_at=started_at)
        if isinstance(admitted, JSONResponse):
            return admitted
        payload, guard_decision, reservation = admitted
        wb_scope = _workbench_scope(payload)
        source_message_id = str(payload.get("source_message_id") or f"desktop:{uuid.uuid4().hex}")
        wb_run_id = str(reservation["items"][0].item_id) if reservation.get("items") else source_message_id
        wb_attempt = int(reservation["items"][0].attempts) if reservation.get("items") else 1
        wb_sync = _WorkbenchTurnSync(wb_scope, run_id=wb_run_id, attempt=wb_attempt, payload=payload) if wb_scope is not None else None
        if wb_sync is not None:
            wb_sync.record_input(payload, source_message_id)
        with _inbound_scope(payload) as inbound:
            try:
                await _publish_plugin_direct_event(request, payload)
            except asyncio.CancelledError:
                await _settle_desktop_turn(reservation, completed=False, reason="request_cancelled")
                if guard_decision.acquired:
                    public_guard.release()
                raise
            except Exception:
                await _settle_desktop_turn(reservation, completed=False, reason="plugin_event_dispatch_failed")
                if guard_decision.acquired:
                    public_guard.release()
                raise
            profile_user_id, session_id, actor_id = _coordination_identity(payload)
            completed = False
            try:
                async with (
                    session_work_queue.keep_claim_alive(reservation["items"]) if reservation.get("items") else nullcontext(),
                    turn_coordinator.hold(
                        profile_user_id,
                        session_id,
                        actor_id=actor_id,
                        channel="desktop_pet",
                        memory_domain=str(payload.get("character_pack_id") or ""),
                    ) as turn_control_id,
                ):
                    with session_work_queue.active_turn(reservation["items"], turn_control_id) if reservation.get("items") else nullcontext():
                        payload["_turn_control_id"] = turn_control_id
                        if wb_sync is not None:
                            wb_sync.start()
                        with _inbound_processing(inbound, turn_control_id), observation_scope(
                                wb_sync.observation_sink() if wb_sync is not None else None):
                            frame = await asyncio.to_thread(engine.process_turn, payload)
                        if wb_sync is not None:
                            wb_sync.record_final(frame)
                completed = isinstance(frame, dict) and not bool(frame.get("_transient_final_failure"))
            except Exception as exc:
                if wb_sync is not None:
                    wb_sync.record_error(exc)
                duration_ms = (time.perf_counter() - started_at) * 1000
                runtime_metrics.observe_request("think_once", duration_ms=duration_ms, ok=False)
                log_event("think_once_error", session_id=str(payload.get("user_id") or ""), message=str(exc))
                raise
            finally:
                await _settle_desktop_turn(
                    reservation,
                    completed=completed,
                    reason="think_once_incomplete",
                )
                if guard_decision.acquired:
                    public_guard.release()
            print_debug(payload, frame)
            duration_ms = (time.perf_counter() - started_at) * 1000
            runtime_metrics.observe_request("think_once", duration_ms=duration_ms, ok=True)
            log_turn_result("think_once", payload, frame, duration_ms, log_event=log_event)
            try:
                response = JSONResponse(_desktop_tool_completion_frame(frame))
            except Exception:
                _finish_inbound(inbound, frame=frame, delivery_status="failed", reason="desktop_response_encoding_failed")
                raise
            _finish_inbound(inbound, frame=frame, delivery_status="response_ready")
            return response

    return router


def print_debug(payload: dict, frame: dict) -> None:
    # Only emit verbose debug output when at least one debug flag is enabled.
    # Without this gate, every /think and /think_once call dumps large JSON
    # blocks to stdout, making logs unreadable in normal operation.
    router_debug = bool(getattr(config, "ROUTER_DEBUG", False))
    verifier_debug = bool(getattr(config, "VERIFIER_DEBUG", False))
    final_debug = bool(getattr(config, "FINAL_DEBUG", False))
    if not (router_debug or verifier_debug or final_debug):
        return

    debug = frame.get("_debug") or {}
    retrieval_debug = debug.get("retrieval_result") or {}
    memory_snippets = list(retrieval_debug.get("memory_snippets") or [])
    selected_memory_snippets = list(retrieval_debug.get("selected_memory_snippets") or [])

    out: list[str] = []
    out.append("")
    out.append("=" * 18 + " Aihong Companion V0.1 " + "=" * 18)
    out.append(f"session_id: {payload.get('user_id', '')}")
    out.append(f"user_text: {payload.get('message', '')}")
    out.append("")
    out.append("=== 前置检索控制输出 ===")
    out.append(json.dumps(debug.get("router_output", {}), ensure_ascii=False, indent=2))
    out.append("")
    out.append("=== 前置检索控制耗时 ===")
    out.append(json.dumps(debug.get("router_timing", {}), ensure_ascii=False, indent=2))
    out.append("")
    out.append("=== 检索结果摘要 ===")
    out.append(json.dumps(debug.get("retrieval_result", {}), ensure_ascii=False, indent=2))
    out.append("")
    out.append("=== 检索校验输出 ===")
    out.append(json.dumps(debug.get("verifier_output", {}), ensure_ascii=False, indent=2))
    out.append("")
    out.append("=== 检索校验耗时 ===")
    out.append(json.dumps(debug.get("verifier_timing", {}), ensure_ascii=False, indent=2))
    out.append("")
    if debug.get("memory_tool"):
        out.append("=== Akane 主动记忆检索工具 ===")
        out.append(json.dumps(debug.get("memory_tool", {}), ensure_ascii=False, indent=2))
        out.append("")
    out.append("=== 检索片段（按编号） ===")
    if memory_snippets:
        for index, snippet in enumerate(memory_snippets, start=1):
            out.append(f"[{index}]")
            out.append(str(snippet))
            out.append("")
    else:
        out.append("(无)")
    out.append("=== 被选中的记忆片段 ===")
    if selected_memory_snippets:
        for item in selected_memory_snippets:
            label = f"[{item.get('index')}]" if item.get("index") is not None else "[fallback]"
            out.append(label)
            out.append(str(item.get("snippet") or ""))
            out.append("")
    else:
        out.append("(无)")
    out.append("")
    out.append("=== 最终回复 JSON ===")
    visible: dict[str, object] = {}
    for key in (
        "thought",
        "emotion",
        "speech",
        "speech_segments",
        "tool_call",
        "code_snippet",
        "status",
        "choices",
        "npc_turns",
        "client_mode",
        "client",
        "character",
        "scene",
        "persona",
        "memory_metadata",
    ):
        if key == "thought" and key not in frame:
            continue
        visible[key] = frame.get(key)
    out.append(json.dumps(visible, ensure_ascii=False, indent=2))
    out.append("=" * 48)

    logger.info("\n".join(out))


def log_turn_result(
    route: str,
    payload: dict,
    frame: dict,
    duration_ms: float,
    *,
    log_event: LogEvent,
) -> None:
    debug = frame.get("_debug") or {}
    log_event(
        "turn_complete",
        route=route,
        session_id=str(payload.get("user_id") or ""),
        trace_id=str(frame.get("trace_id") or ""),
        duration_ms=round(float(duration_ms), 1),
        router_ready_at_ms=debug.get("router_timing", {}).get("ready_at_ms"),
        verifier_mode=debug.get("verifier_timing", {}).get("mode"),
        final_status=str(frame.get("status") or ""),
        emotion=str(frame.get("emotion") or ""),
    )
