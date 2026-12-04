"""Public child driver: capture the model route, then run one isolated reply."""
from __future__ import annotations

from dataclasses import replace
from contextlib import contextmanager
from typing import Callable

import asyncio
import logging
import threading

from ..contracts import AgentSessionConfig, AgentSessionScope
from .model_route import model_route_fingerprint, resolve_subagent_route, freeze_subagent_llm
from .contracts import SubagentStartRequest, SubagentRunResult
from .preferences import SHARED_PROMPT_HEADER, QQ_REPLY_GUIDANCE


# Kept as a module constant because tooling and tests import the shared prompt
# source directly; it is one Bot-wide style, not a per-child setting.
TASK_SYSTEM_PROMPT = SHARED_PROMPT_HEADER


class EngineSubagentDriver:
    def __init__(self, engine):
        self.engine = engine
        self._control_lock = threading.RLock()
        self._execution_tokens = {}

    @contextmanager
    def _control_scope(self, request, token):
        key = (request.child_session_id, request.run_id, request.execution_epoch)
        with self._control_lock:
            self._execution_tokens[key] = token
        try:
            yield
        finally:
            with self._control_lock:
                if self._execution_tokens.get(key) == token:
                    self._execution_tokens.pop(key)

    def control(self, task_id: str, action: str, *, run_id: str = "", execution_epoch: int | None = None) -> dict:
        coordinator = self.engine.turn_coordinator
        if run_id or execution_epoch is not None:
            with self._control_lock:
                token = (self._execution_tokens.get((task_id, run_id, execution_epoch), "")
                    if run_id and type(execution_epoch) is int else "")
            if token != coordinator.active_token(task_id, task_id):
                token = ""
        else:
            # Compatibility only. Product callers provide the exact Jobs
            # execution identity, so delayed controls never hit its successor.
            token = coordinator.active_token(task_id, task_id)
        if not token:
            return {"ok": False, "status": "not_running", "reason": "task_not_running"}
        return coordinator.control_token(token, action)

    def __call__(self, request: SubagentStartRequest, *, cancelled: Callable[[], bool]) -> SubagentRunResult:
        def failed(reason):
            return SubagentRunResult("failed", request.child_session_id, reason=reason)
        def recovery_blocked(reason):
            # Admission/route checks precede all owning execution scopes.
            return SubagentRunResult("recovery_blocked", request.child_session_id,
                reason=reason, recovery_resources_released=True)
        manager = getattr(self.engine, "memcore_manager", None)
        if manager is None or not manager.enabled:
            return failed("subagent_trace_store_unavailable")
        metadata = dict(request.execution_context)
        if metadata.get("client_mode") not in {"qq_text", "desktop_pet"}:
            return failed("subagent_execution_context_required")
        completion_ids = request.input_record.get("_host_completion_job_ids") or []
        def completion_withdrawn():
            if not completion_ids:
                return False
            from companion_v01.jobs.contracts import HostJobOwner
            from companion_v01.tools.results.continuation import job_followup
            owner = HostJobOwner(request.parent_profile_user_id, request.parent_session_id)
            jobs = [self.engine.job_store.get(job_id, owner=owner) for job_id in completion_ids]
            return all(job is None or not job_followup(job).requires_model for job in jobs)

        # Admission is not authority to execute later. A queued completion may
        # be withdrawn before this worker obtains its actual turn, just as in
        # CompletionTurn.processing for the character channel.
        if completion_withdrawn():
            return SubagentRunResult("succeeded", request.child_session_id)
        if request.recovery_context:
            anchors = request.recovery_context.get("anchors")
            if (not request.run_id or type(request.execution_epoch) is not int or request.execution_epoch <= 0
                    or not isinstance(anchors, dict) or not anchors.get("input_source_id") or not anchors.get("turn_id")):
                return recovery_blocked("recovery_context_invalid")
            if request.recovery_route is None:
                return recovery_blocked("route_identity_unverifiable")
        route_ref = ""
        confirm_current_route = request.recovery_context.get("confirm_current_route") is True
        try:
            route = resolve_subagent_route(self.engine, frozen_model=request.model,
                                           inherited_role=metadata.get("model_role", "chat"))
            if not confirm_current_route and (model_route_fingerprint(route.target) != metadata.get("route_fingerprint")
                    or route.mode != metadata.get("route_mode", "inherit")):
                return (recovery_blocked("model_route_changed")
                    if request.recovery_context else failed("subagent_model_route_changed"))
            if not self.engine.llm.chat_supports_native_tools(execution_target=route.target):
                return (recovery_blocked("model_route_changed")
                    if request.recovery_context else failed("subagent_native_tools_unavailable"))
            if not confirm_current_route:
                route = replace(route, reasoning_effort=request.reasoning_effort,
                    thinking_mode=metadata.get("thinking_mode", route.thinking_mode),
                    max_output_tokens=int(metadata.get("max_output_tokens", route.max_output_tokens)),
                    timeout_seconds=float(metadata.get("request_timeout", route.timeout_seconds)))
            if request.recovery_route is not None:
                receipt = request.recovery_route(route)
                if receipt.get("ok") is not True:
                    return recovery_blocked(str(receipt.get("reason") or "route_identity_unverifiable"))
                route_ref = str(receipt.get("route_ref") or "")
            llm = freeze_subagent_llm(self.engine.llm, route)
        except Exception as exc:
            if request.recovery_context:
                return recovery_blocked("route_identity_unverifiable")
            return failed(str(exc) if str(exc).startswith("subagent_") else "subagent_model_route_unavailable")
        from .inputs import session_payload
        system_prompt = TASK_SYSTEM_PROMPT
        if metadata["client_mode"] == "qq_text":
            system_prompt += "\n\n" + QQ_REPLY_GUIDANCE
        from .preferences import child_identity_prompt
        client = self.engine._resolve_client_protocol_context(metadata)
        parent = self.engine._resolve_turn_speaker_identity(client, metadata.get("character_pack_id", ""))
        identity_prompt = child_identity_prompt(request, parent_name=parent["assistant_name"])
        system_prompt += "\n\n" + identity_prompt
        from ...jobs.contracts import HostJobOwner
        from ...project_workspaces.instructions import project_rules_prompt, read_project_instructions
        owner = HostJobOwner(request.parent_profile_user_id, request.parent_session_id)
        try:
            store = self.engine.host_subagent_jobs.store if request.run_id else None
            if store:
                snapshot_id = store.registration_snapshot_id(request.child_session_id, owner=owner)
                if snapshot_id.startswith('dispatch:'):
                    from ...memcore_integration.dispatch_snapshot import verify_dispatch_snapshot
                    try:
                        verify_dispatch_snapshot(manager, request.child_session_id, snapshot_id)
                    except Exception:
                        return failed('subagent_snapshot_unavailable')
            rules = store.subagent_project_instructions(request.run_id, owner=owner) if store else None
            if rules is None:
                rules = read_project_instructions(request.working_directory)
                if request.run_id:
                    rules = store.subagent_project_instructions(request.run_id, owner=owner, snapshot=rules)
            project_prompt = project_rules_prompt(rules)
        except (OSError, ValueError) as exc:
            return failed(str(exc) if isinstance(exc, ValueError) else "project_rules_read_failed")
        if project_prompt:
            system_prompt += "\n\n" + project_prompt
        scope = AgentSessionScope(request.child_session_id, request.label or "工作 Agent",
            request.parent_profile_user_id, request.parent_session_id, metadata.get("character_pack_id", ""),
            conversation_ref=request.conversation_ref, working_directory=request.working_directory, run_id=request.run_id)
        if request.recovery_context:
            anchors = request.recovery_context.get("anchors")
            if not isinstance(anchors, dict):
                return recovery_blocked("anchors_unavailable")
            verified = manager.validate_subagent_recovery_anchors(scope.agent_id,
                input_source_id=anchors.get("input_source_id"), turn_id=anchors.get("turn_id"))
            if verified.get("ok") is not True:
                return recovery_blocked("anchors_unavailable")
        stage_receipt = {}
        staged_handoff = {}

        def stage_recovery(candidate):
            nonlocal stage_receipt, staged_handoff
            if cancelled() or completion_withdrawn():
                return {"ok": False, "reason": "cancelled"}
            receipt = request.recovery_stage(candidate)
            if (isinstance(receipt, dict) and receipt.get("ok") is True
                    and type(receipt.get("stage_revision")) is int and receipt["stage_revision"] > 0):
                stage_receipt = dict(receipt)
                staged_handoff = dict(candidate["handoff"])
            return receipt

        def admit_recovery():
            reason = request.recovery_admit() if request.recovery_admit is not None else ""
            if reason:
                return reason
            try:
                current_route = resolve_subagent_route(self.engine, frozen_model=request.model,
                    inherited_role=metadata.get("model_role", "chat"))
                if not confirm_current_route:
                    current_route = replace(current_route, reasoning_effort=request.reasoning_effort,
                        thinking_mode=metadata.get("thinking_mode", current_route.thinking_mode),
                        max_output_tokens=int(metadata.get("max_output_tokens", current_route.max_output_tokens)),
                        timeout_seconds=float(metadata.get("request_timeout", current_route.timeout_seconds)))
                receipt = request.recovery_route(current_route)
                return "" if receipt.get("ok") is True else str(receipt.get("reason") or "route_identity_unverifiable")
            except Exception:
                return "route_identity_unverifiable"

        config = AgentSessionConfig(scope, llm, route.target, system_prompt,
            execution_epoch=request.execution_epoch,
            identity_prompt=identity_prompt, project_prompt=project_prompt,
            recovery_context=request.recovery_context,
            recovery_turn_id=f"agent-recovery:{request.run_id}:{request.execution_epoch}" if request.recovery_context else "",
            recovery_route_ref=route_ref,
            recovery_stage=stage_recovery if request.recovery_stage is not None else None,
            recovery_success=request.recovery_success, recovery_admit=admit_recovery)
        manager.bind_subagent_runtime(scope.agent_id, llm)
        manager.prepare_subagent_run(scope.agent_id)
        payload = session_payload(request, config)
        # Prepared handoffs, not sent receipts. Keep explicit stream intentions
        # even when their best-effort progress publication fails. Artifacts and
        # registration-only events never authorize a human delivery.
        deliveries = {}

        def collect_deliveries(events):
            from ...jobs.results import _artifact_references
            from ...tools.contracts import ToolExecutionResult
            for event in events:
                if (not isinstance(event, dict) or event.get("type") not in {"file_ready", "generated_file_ready"}
                        or event.get("send_to_user") is not True):
                    continue
                for reference in _artifact_references(ToolExecutionResult(tool_type="delivery", stream_events=[event])):
                    handle = reference["handle"]
                    mode = reference.get("delivery_mode", "file")
                    deliveries.setdefault((handle, mode), {"handle": handle, "delivery_mode": mode})

        async def execute():
            output = {}
            final_delivery = None
            async with self.engine.turn_coordinator.hold(scope.agent_id, scope.agent_id,
                    actor_id=metadata.get("actor_stable_id", ""), channel=metadata["client_mode"], turn_kind="agent") as token:
                payload["_turn_control_id"] = token
                with self._control_scope(request, token), self.engine.turn_coordinator.execution_scope(token,
                        cancelled=lambda: cancelled() or completion_withdrawn()):
                    # The same guarded core, including prepare, loop and finalize.
                    # A run-local sequence survives public trace rollover and
                    # still distinguishes repeated identical sentences.
                    from companion_v01.jobs.observations import observation_scope, observe
                    workbench = getattr(self.engine, "desktop_workbench", None)
                    sink = workbench.agent_observer(request, scope) if workbench is not None else None
                    # Explicitly replace an inherited parent's sink, including
                    # when this run has no desktop observation consumer.
                    with observation_scope(sink):
                        observe("run_start", {"speaker": scope.label, "model": route.target.model,
                            "reasoning_effort": route.reasoning_effort})
                        for sequence, event in enumerate(self.engine._process_turn_stream_inner(payload)):
                            collect_deliveries([event])
                            if event.get("type") in {"final", "turn_stopped"}:
                                output = event.get("payload") or {}
                                collect_deliveries(output.get("tool_events") or ())
                            if event.get("type") in {"final", "final_ui"} and stage_receipt:
                                # Internal handoff only: never publish a false
                                # service failure or claim public waiting here.
                                continue
                            progress_id = (f"recovery-v2:{request.execution_epoch}:{sequence}"
                                if request.execution_epoch > 1 else str(sequence))
                            published = self._publish(request, {**event, "progress_id": progress_id,
                                "execution_epoch": request.execution_epoch, "delivery_sequence": sequence})
                            if event.get("type") == "final":
                                final_delivery = published
                        # A host room wake has no reply sender. Its natural final
                        # belongs only to the already bound physical desktop observer.
                        if (payload.get("_room_wake_route") and metadata["client_mode"] == "desktop_pet"
                                and not request.reply_delivery and not stage_receipt and not cancelled()):
                            from companion_v01.collaboration.models import room_wake_final_text
                            speech = room_wake_final_text(output)
                            if speech:
                                observe("room_wake_final", {"fork_after_source_id": output.get('_workbench_final_source')}, speech)
                        observe("run_end", {"model_status": "recovery_staged" if stage_receipt else
                            "stopped" if output.get("status") == "stopped" else
                            "failed" if output.get("_transient_final_failure") else "completed"})
            if payload.get("initiative_rule_id") and not output.get("_initiative_wake_skipped"):
                receipt = final_delivery if isinstance(final_delivery, dict) else {}
                self.engine._note_initiative_turn_outcome(payload=payload, delivery={"frame": output,
                    "send_result": {"ok": receipt.get("delivery_ok") is True},
                    "reply_messages": [str(output.get("speech") or "")] if receipt.get("delivery_ok") else [],
                    "final_frame_received": bool(output)}, **scope.memory_coordinates)
            return output

        resources_released = False
        try:
            output = asyncio.run(execute())
            # This flag is set outside every owning scope, not when stage was
            # accepted. Exceptions in finalization or cleanup cannot queue.
            resources_released = bool(stage_receipt) and not cancelled() and not completion_withdrawn()
        except Exception as exc:
            logging.getLogger("akane.agent").exception("working Agent turn failed")
            return SubagentRunResult("failed", scope.agent_id, reason="agent_turn_" + type(exc).__name__,
                model_recovery=staged_handoff, recovery_stage_receipt=stage_receipt)
        finally:
            runtime = getattr(self.engine, "host_subagent_jobs", None)
            if cancelled() or completion_withdrawn():
                resources_released = False
            if (runtime is not None and request.run_id
                    and (not stage_receipt or not resources_released)):
                from companion_v01.jobs.contracts import HostJobOwner
                runtime.store.close_subagent_inputs(request.run_id,
                    owner=HostJobOwner(request.parent_profile_user_id, request.parent_session_id))
        failure = output.get("_service_failure") or output.get("_memcore_failure") or {}
        if completion_withdrawn():
            return SubagentRunResult("succeeded", scope.agent_id)
        if output.get("_goal_continuation_skipped") or output.get("_initiative_wake_skipped"):
            return SubagentRunResult("succeeded", scope.agent_id)
        status = "cancelled" if output.get("status") == "stopped" or cancelled() else (
            "failed" if output.get("_transient_final_failure") else "succeeded")
        reason = (str(output.get("reason") or "subagent_cancel_requested") if status == "cancelled" else
            str(failure.get("reason") or output.get("reason") or ""))
        text = str(output.get("speech") or "") if status == "succeeded" else ""
        metrics = llm.snapshot_metrics() if callable(getattr(llm, "snapshot_metrics", None)) else {}
        return SubagentRunResult(status, scope.agent_id, summary=text[:4000], reply_text=text,
            artifacts=tuple(output.get("artifacts") or ()), reason=reason,
            model=route.target.model, usage=metrics,
            deliveries=tuple(deliveries.values()) if status == "succeeded" and not cancelled() else (),
            model_recovery=dict(output.get("_model_recovery") or {}),
            recovery_stage_receipt=stage_receipt, recovery_resources_released=resources_released)

    def _publish(self, request, event):
        from companion_v01.jobs.contracts import HostJobOwner
        publisher = getattr(self.engine, "publish_subagent_progress", None)
        if callable(publisher):
            if event.get("type") == "speech_segment":
                event = {**event, "type": "progress"}
            try:
                return publisher(agent_id=request.child_session_id, run_id=request.run_id,
                    owner=HostJobOwner(request.parent_profile_user_id, request.parent_session_id), event=event)
            except Exception:
                logging.getLogger("akane.agent").exception("Agent progress publication failed")
