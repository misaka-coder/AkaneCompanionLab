"""Host execution bridge connecting ``capability_exec`` to runtime, bridge, workspace, and dispatch."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import copy
from dataclasses import replace
import json
import math
from typing import Any, Callable, Mapping
import uuid

from capcore import CapabilityResult, CapabilityToolSpec, InvocationContext, validate_tool_spec_result

from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.agent.controls.work import TaskWork
from companion_v01.plugins.host_services.artifacts import GeneratedFileManagedArtifactSink
from companion_v01.plugins.results.presentation import (
    DEFAULT_PLUGIN_RESULT_PREVIEW_CHARS,
    project_model_result,
)

from ..contracts import (
    ParentTaskScope,
    ToolExecutionContext,
    ToolExecutionResult,
    ToolFollowupEnvelope,
)
from ..definitions.orchestration import CAPABILITY_EXEC_DEFAULT_TIMEOUT_SECONDS
from ..execution.dispatch import execute_tool_invocation
from ..exposure.projection import route_capability_target
from ..protocol.invocation import invocation_from_call
from ..protocol.names import canonical_tool_name
from ..scheduling.wait import detach_wait_budget
from .bridge import (
    BridgeCancelRequest,
    BridgeDispatchOutcome,
    BridgeInvokeRequest,
    BridgeWaitRequest,
    OrchestrationBridge,
    _normalize_tool_execution_result,
)
from .feedback import ReturnedPages, render_orchestration_feedback
from .runtime import RuntimeConfig, RuntimeResult, ToolCallRequest, execute as execute_js_runtime
from .workspace import (
    OrchestrationWorkspaceScope,
    OrchestrationWorkspaceStore,
    WorkspaceError,
    WorkspaceScopeError,
)


_MAX_CONSOLE_SUMMARY_ENTRIES = 20
_MAX_CONSOLE_SUMMARY_CHARS = 2400
_BACKGROUND_HANDLE_STATUSES = frozenset({"accepted", "running", "queued", "cancelling"})
_CHANNEL_EFFECT_EVENT_TYPES = frozenset({
    "file_ready", "generated_file_ready", "file_unavailable", "capability_approval_required",
})


def _bounded_text(value: str, max_chars: int) -> str:
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 3)] + "..."


def _strict_json_dumps(value: Any) -> str:
    """Serialize strictly as RFC-8259 JSON (no NaN/Infinity, no silent type coercion)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _run_coroutine_sync(coro_factory: Callable[[], Any]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(coro_factory())).result()


class OrchestrationHostExecutor:
    """Executes one ``capability_exec`` script with real host dispatch, workspace, and cleanup."""

    def __init__(
        self,
        *,
        engine: Any | None = None,
        workspace_store: OrchestrationWorkspaceStore | None = None,
        runtime_config: RuntimeConfig | None = None,
        max_timeout_seconds: float | None = None,
        execute_runtime_fn: Callable[..., Any] = execute_js_runtime,
    ) -> None:
        self._engine = engine
        self._workspace_store = workspace_store
        self._runtime_config = runtime_config or RuntimeConfig(
            default_timeout_seconds=CAPABILITY_EXEC_DEFAULT_TIMEOUT_SECONDS,
        )
        self._max_timeout_seconds = max_timeout_seconds
        self._execute_runtime_fn = execute_runtime_fn

    def _resolve_workspace_store(self) -> OrchestrationWorkspaceStore | None:
        if self._workspace_store is not None:
            return self._workspace_store
        if self._engine is not None:
            return getattr(self._engine, "orchestration_workspaces", None)
        return None

    def _resolve_bot_id(self) -> str:
        if self._engine is None:
            return ""
        instance_ctx = getattr(self._engine, "instance_context", None)
        return str(getattr(instance_ctx, "instance_id", "") or "").strip()

    def resolve_scope(self, context: ToolExecutionContext) -> OrchestrationWorkspaceScope:
        return OrchestrationWorkspaceScope.from_tool_context(
            context,
            bot_id=self._resolve_bot_id(),
            isolate_actor=None,
        )

    def _resolve_client_context(self, context: ToolExecutionContext) -> Any:
        req_ctx = context.request_context if isinstance(context.request_context, Mapping) else {}
        client_context = req_ctx.get("_client_context")
        if client_context is not None:
            return client_context
        resolver = getattr(self._engine, "_resolve_client_protocol_context", None)
        if callable(resolver) and context.client_mode:
            return resolver({"client_mode": str(context.client_mode)})
        return None

    def _resolve_selection(self, context: ToolExecutionContext, client_context: Any) -> Any:
        if context.capability_selection is not None:
            return context.capability_selection
        resolver = getattr(self._engine, "_resolve_capability_selection", None)
        if not callable(resolver):
            return None
        req_ctx = context.request_context if isinstance(context.request_context, Mapping) else {}
        return resolver(
            client_context=client_context,
            profile_user_id=str(context.profile_user_id or ""),
            session_id=str(context.session_id or ""),
            domain_profile_id=str(req_ctx.get("domain_profile_id") or ""),
            authorization_profile_user_id=str(req_ctx.get("actor_profile_user_id") or ""),
            character_pack_id=str(context.character_pack_id or ""),
        )

    @staticmethod
    def _build_child_request_context(
        context: ToolExecutionContext,
        *,
        parent_scope: ParentTaskScope,
        client_context: Any,
    ) -> dict[str, Any]:
        req_ctx = dict(context.request_context) if isinstance(context.request_context, Mapping) else {}
        req_ctx.pop("_tool_invocation_id", None)
        req_ctx["_parent_task_scope"] = parent_scope
        if context.execution_scope is not None and "_task_execution_scope" not in req_ctx:
            req_ctx["_task_execution_scope"] = context.execution_scope
        if context.agent_session is not None and "_agent_session_scope" not in req_ctx:
            req_ctx["_agent_session_scope"] = context.agent_session
        if context.working_directory is not None and "_turn_working_directory" not in req_ctx:
            req_ctx["_turn_working_directory"] = context.working_directory
        if client_context is not None and "_client_context" not in req_ctx:
            req_ctx["_client_context"] = client_context
        return req_ctx

    @staticmethod
    def error_result(
        *,
        status: str,
        reason: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> ToolExecutionResult:
        return OrchestrationHostExecutor._error_result(
            status=status,
            reason=reason,
            message=message,
            details=details,
        )

    @staticmethod
    def _error_result(
        *,
        status: str,
        reason: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> ToolExecutionResult:
        payload: dict[str, Any] = {
            "ok": False,
            "status": status,
            "reason": reason,
            "message": message,
        }
        if details:
            payload["details"] = dict(details)
        try:
            body = _strict_json_dumps(payload)
        except (TypeError, ValueError):
            payload.pop("details", None)
            body = _strict_json_dumps(payload)
        return ToolExecutionResult(
            tool_type="capability_exec",
            followup_context=body,
            followup_envelope=ToolFollowupEnvelope(
                content=body,
                producer_bounded=True,
                complete=True,
                diagnostics={"status": status, "reason": reason},
            ),
            capability_result=CapabilityResult(
                is_error=True,
                status=status,
                reason=reason,
                content=payload,
            ),
            state_updates={
                "capability_execution": {
                    "tool_type": "capability_exec",
                    "status": status,
                    "reason": reason,
                }
            },
        )

    @staticmethod
    def _resolve_bound_spec(routed_selection: Any, target: str) -> CapabilityToolSpec | None:
        resolved = getattr(routed_selection, "resolved_handlers", None)
        if not isinstance(resolved, Mapping):
            return None
        handler = resolved.get(target)
        if handler is None:
            return None
        tool_spec_fn = getattr(handler, "tool_spec", None)
        if callable(tool_spec_fn):
            spec = tool_spec_fn()
            if isinstance(spec, CapabilityToolSpec):
                return spec
        return None

    @staticmethod
    def _validate_output_contract(
        *,
        spec: CapabilityToolSpec | None,
        result: ToolExecutionResult,
        task_ref: str,
        job_id: str,
    ) -> BridgeDispatchOutcome | None:
        cap = result.capability_result
        if not isinstance(cap, CapabilityResult):
            return None
        if spec is None or not spec.output_schema:
            return None

        cap_status = str(cap.status or "").strip().lower()
        if cap_status in _BACKGROUND_HANDLE_STATUSES:
            return None

        if cap.is_error:
            error_schema = getattr(spec, "error_schema", None)
            if error_schema:
                temp_spec = replace(spec, output_schema=error_schema)
                validation = validate_tool_spec_result(temp_spec, cap.content)
                if not validation.ok:
                    detail = "; ".join(f"{err.argument}: {err.detail}" for err in validation.errors[:4])
                    return BridgeDispatchOutcome(
                        status="failed",
                        error_code="output_contract_violation",
                        reason="output_contract_violation",
                        error_message=detail or "Error payload violated declared error schema.",
                        model_feedback=str(result.followup_context or ""),
                        task_ref=task_ref,
                        job_id=job_id,
                    )
            elif cap.content is None and not cap.reason and not cap.status:
                return BridgeDispatchOutcome(
                    status="failed",
                    error_code="output_contract_violation",
                    reason="output_contract_violation",
                    error_message="Error CapabilityResult violated error contract (missing content/reason/status).",
                    model_feedback=str(result.followup_context or ""),
                    task_ref=task_ref,
                    job_id=job_id,
                )
            return None

        if not cap.has_value:
            return BridgeDispatchOutcome(
                status="failed",
                error_code="output_contract_violation",
                reason="output_contract_violation",
                error_message="Tool declared output_schema but CapabilityResult omitted value.",
                model_feedback=str(result.followup_context or ""),
                task_ref=task_ref,
                job_id=job_id,
            )

        validation = validate_tool_spec_result(spec, cap.value)
        if not validation.ok:
            detail = "; ".join(f"{err.argument}: {err.detail}" for err in validation.errors[:4])
            return BridgeDispatchOutcome(
                status="failed",
                error_code="output_contract_violation",
                reason="output_contract_violation",
                error_message=detail or "Tool output value violated declared output_schema.",
                model_feedback=str(result.followup_context or ""),
                task_ref=task_ref,
                job_id=job_id,
            )
        return None

    @staticmethod
    def _fallback_program_capability_result(result: ToolExecutionResult) -> ToolExecutionResult:
        """Expose an explicitly textual local result without parsing follow-up prose.

        Native handlers should provide a real ``CapabilityResult``.  A few
        legacy/text-only handlers still return only model-facing text; for
        program consumers that text is a deliberately small ``{text}`` value.
        Missing text remains an unavailable contract rather than an invented
        success.  Failure events keep their terminal status and are not wrapped
        as successful data.
        """
        if isinstance(result.capability_result, CapabilityResult):
            return result
        text = str(result.followup_context or "")
        if not text:
            return result
        # The envelope branch below owns explicit tool-use errors.  Do not
        # turn an error-marked follow-up into a successful `{text}` value just
        # because a legacy handler omitted its stream event.
        if "<tool_use_error>" in text:
            return result
        error_statuses = {
            "failed", "error", "rejected", "unavailable", "cancelled",
            "timed_out", "unknown", "execution_unknown", "blocked",
        }
        is_error = False
        status = "ok"
        reason = ""
        for event in result.stream_events or ():
            if not isinstance(event, Mapping):
                continue
            event_type = str(event.get("type") or "").strip()
            event_status = str(event.get("status") or "").strip().lower()
            if event_type in {"tool_execution_failed", "tool_execution_blocked", "capability_approval_required"} or event_status in error_statuses:
                is_error = True
                status = event_status or "failed"
                reason = str(event.get("reason") or event.get("approvalReason") or status)
                break
        if isinstance(result.state_updates, Mapping) and result.state_updates.get("operation_failure"):
            failure = result.state_updates["operation_failure"]
            is_error = True
            status = str(failure.get("status") or "failed") if isinstance(failure, Mapping) else "failed"
            reason = str(failure.get("reason") or status) if isinstance(failure, Mapping) else status
        capability_kwargs: dict[str, Any] = {
            "is_error": is_error,
            "status": status,
            "reason": reason,
            "content": {"text": text},
        }
        if not is_error:
            capability_kwargs["value"] = {"text": text}
        capability = CapabilityResult(**capability_kwargs)
        return replace(result, capability_result=capability)

    @staticmethod
    def _normalize_dispatch_outcome(
        result: Any,
        envelope: Any,
        *,
        task_ref: str = "",
        job_id: str = "",
        spec: CapabilityToolSpec | None = None,
    ) -> BridgeDispatchOutcome:
        if isinstance(result, ToolExecutionResult):
            result = OrchestrationHostExecutor._fallback_program_capability_result(result)
        if not isinstance(result, ToolExecutionResult):
            return BridgeDispatchOutcome(
                status="failed",
                error_code="invalid_tool_result",
                reason="invalid_tool_result",
                error_message="Dispatched tool did not return a ToolExecutionResult.",
                task_ref=task_ref,
                job_id=job_id,
            )

        if isinstance(result.capability_result, CapabilityResult):
            base = _normalize_tool_execution_result(result)
            resolved_ref = task_ref or base.task_ref
            resolved_job = job_id or base.job_id
            violation = OrchestrationHostExecutor._validate_output_contract(
                spec=spec,
                result=result,
                task_ref=resolved_ref,
                job_id=resolved_job,
            )
            if violation is not None:
                return violation
            return replace(base, task_ref=resolved_ref, job_id=resolved_job)

        cap_exec = (
            result.state_updates.get("capability_execution")
            if isinstance(result.state_updates, Mapping)
            else None
        )
        if isinstance(cap_exec, Mapping) and cap_exec:
            exec_status = str(cap_exec.get("status") or "").strip().lower()
            reason = str(cap_exec.get("reason") or exec_status or "").strip()
            if exec_status == "approval_required":
                feedback = str(getattr(envelope, "model_feedback", "") or result.followup_context or "").strip()
                return BridgeDispatchOutcome(
                    status="rejected",
                    error_code=reason or "approval_required",
                    reason=reason or "approval_required",
                    error_message=feedback or "Tool invocation requires explicit approval.",
                    model_feedback=feedback,
                    task_ref=task_ref,
                    job_id=job_id,
                )

        for event in result.stream_events:
            if not isinstance(event, Mapping):
                continue
            ev_type = str(event.get("type") or "").strip()
            if ev_type in {"capability_approval_required", "tool_execution_blocked"}:
                reason = str(event.get("approvalReason") or event.get("reason") or ev_type).strip()
                feedback = str(getattr(envelope, "model_feedback", "") or result.followup_context or "").strip()
                return BridgeDispatchOutcome(
                    status="rejected",
                    error_code=reason,
                    reason=reason,
                    error_message=feedback or f"Tool invocation blocked ({reason}).",
                    model_feedback=feedback,
                    task_ref=task_ref,
                    job_id=job_id,
                )

        env_status = str(getattr(envelope, "status", "") or "").strip().lower()
        if env_status in {"error", "unavailable", "ask", "rejected"}:
            feedback = str(getattr(envelope, "model_feedback", "") or result.followup_context or "").strip()
            mapped = "unavailable" if env_status == "unavailable" else "rejected" if env_status in {"ask", "rejected"} else "failed"
            return BridgeDispatchOutcome(
                status=mapped,
                error_code=env_status,
                reason=env_status,
                error_message=feedback or f"Tool invocation ended with status={env_status}.",
                model_feedback=feedback,
                task_ref=task_ref,
                job_id=job_id,
            )

        base = _normalize_tool_execution_result(result)
        return replace(
            base,
            task_ref=task_ref or base.task_ref,
            job_id=job_id or base.job_id,
        )

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        if self._engine is None:
            return self._error_result(
                status="unavailable",
                reason="orchestration_engine_unconfigured",
                message="Host engine is unavailable for capability_exec.",
            )
        workspace_store = self._resolve_workspace_store()
        if workspace_store is None:
            return self._error_result(
                status="unavailable",
                reason="orchestration_workspace_unconfigured",
                message="Orchestration workspace store is not initialized on host engine.",
            )
        try:
            scope = self.resolve_scope(context)
        except WorkspaceScopeError as exc:
            return self._error_result(
                status="error",
                reason=exc.code or "workspace_scope_invalid",
                message=str(exc),
            )

        code = str(call.get("code") or "")
        if not code.strip():
            return self._error_result(
                status="error",
                reason="bad_args",
                message="capability_exec requires a non-empty code string.",
            )

        timeout_raw = call.get("timeout_seconds")
        timeout_seconds: float | None = None
        if timeout_raw is not None:
            if isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float)) or not math.isfinite(float(timeout_raw)):
                return self._error_result(
                    status="error",
                    reason="bad_args",
                    message="timeout_seconds must be a finite number.",
                )
            timeout_seconds = float(timeout_raw)
            if timeout_seconds <= 0:
                return self._error_result(
                    status="error",
                    reason="bad_args",
                    message="timeout_seconds must be greater than 0.",
                )
            if self._max_timeout_seconds is not None and timeout_seconds > self._max_timeout_seconds:
                return self._error_result(
                    status="error",
                    reason="bad_args",
                    message=f"timeout_seconds exceeds configured host limit ({self._max_timeout_seconds}s).",
                )

        client_context = self._resolve_client_context(context)
        active_selection = self._resolve_selection(context, client_context)
        if active_selection is None or getattr(active_selection, "capability_catalog", None) is None:
            return self._error_result(
                status="unavailable",
                reason="capability_selection_unavailable",
                message="Unable to resolve active capability selection for orchestration.",
            )

        return _run_coroutine_sync(
            lambda: self._execute_async(
                code=code,
                timeout_seconds=timeout_seconds,
                context=context,
                workspace_store=workspace_store,
                scope=scope,
                client_context=client_context,
                active_selection=active_selection,
            )
        )

    async def _execute_async(
        self,
        *,
        code: str,
        timeout_seconds: float | None,
        context: ToolExecutionContext,
        workspace_store: OrchestrationWorkspaceStore,
        scope: OrchestrationWorkspaceScope,
        client_context: Any,
        active_selection: Any,
    ) -> ToolExecutionResult:
        engine = self._engine
        execution_id = f"capexec_{uuid.uuid4().hex[:16]}"
        parent_work = TaskWork()
        parent_scope = ParentTaskScope(task_id=execution_id, pending_work=parent_work)
        cancel_event = asyncio.Event()
        abort_event = asyncio.Event()

        def is_cancelled() -> bool:
            if cancel_event.is_set() or abort_event.is_set():
                return True
            if callable(context.cancel_requested) and bool(context.cancel_requested()):
                cancel_event.set()
                return True
            return False

        try:
            tx = workspace_store.begin_transaction(
                scope,
                execution_id=execution_id,
                cancel_requested=is_cancelled,
            )
        except WorkspaceError as exc:
            parent_work.close()
            parent_work.finish()
            return self._error_result(
                status="error",
                reason=exc.code or "workspace_transaction_failed",
                message=str(exc),
            )

        child_request_context = self._build_child_request_context(
            context,
            parent_scope=parent_scope,
            client_context=client_context,
        )
        child_visual_payload = copy.deepcopy(context.visual_payload) if isinstance(context.visual_payload, dict) else {}
        child_now_ts = int(context.now_ts or 0)
        child_effect_events: list[dict[str, Any]] = []
        seen_child_effects: set[tuple[str, str]] = set()

        def _capture_child_effects(result: ToolExecutionResult, source_ref: str) -> None:
            # Relay host-authored channel effects, not child progress or model
            # prose. Script filtering/throwing cannot undo an accepted effect.
            for event in result.stream_events:
                if not isinstance(event, dict) or event.get("type") not in _CHANNEL_EFFECT_EVENT_TYPES:
                    continue
                snapshot = copy.deepcopy(event)
                key = (source_ref, _strict_json_dumps(snapshot))
                if key not in seen_child_effects:
                    seen_child_effects.add(key)
                    child_effect_events.append(snapshot)

        def _dispatch_routed(
            *,
            target: str,
            arguments: dict[str, Any],
            invocation_id: str,
            background: bool | None = None,
            selection_override: Any = None,
        ) -> tuple[ToolExecutionResult, Any, CapabilityToolSpec | None]:
            # Worker counters are script-local; the broker ledger is session-wide.
            # Bind once before admission, preserving same-child retry identity.
            invocation_id = f"{execution_id}:{invocation_id}"
            selection = selection_override or active_selection
            routed_call, routed_selection = route_capability_target(
                capability_id=target,
                arguments=arguments,
                selection=selection,
                invocation_id=invocation_id,
                background=background,
            )
            bound_spec = self._resolve_bound_spec(routed_selection, target)
            invocation = invocation_from_call(
                routed_call,
                source="",
                invocation_id=invocation_id,
                capability_selection=routed_selection,
            )
            if invocation is None:
                raise ValueError("invalid_tool_invocation")
            with detach_wait_budget(seconds=None), cancellation_scope(is_cancelled):
                result, envelope = execute_tool_invocation(
                    engine,
                    invocation=invocation,
                    profile_user_id=str(context.profile_user_id or ""),
                    session_id=str(context.session_id or ""),
                    character_pack_id=str(context.character_pack_id or ""),
                    visual_payload=child_visual_payload,
                    now_ts=child_now_ts,
                    current_user_source_id=str(context.current_user_source_id or ""),
                    client_context=client_context,
                    request_context=dict(child_request_context),
                    domain_profile_id=str(child_request_context.get("domain_profile_id") or ""),
                    raw_tool_call=routed_call,
                    result_consumer="program",
                    model_result_required=False,
                    parent_task_scope=parent_scope,
                )
            return result, envelope, bound_spec

        def _record_sync_evidence(
            *,
            target: str,
            routed_args: dict[str, Any],
            call_id: str,
            result: ToolExecutionResult,
        ) -> tuple[str, str]:
            cap_exec = (
                result.state_updates.get("capability_execution")
                if isinstance(result.state_updates, Mapping)
                else None
            )
            existing_ref = str(cap_exec.get("task_ref") or "") if isinstance(cap_exec, Mapping) else ""
            existing_job = str(cap_exec.get("job_id") or "") if isinstance(cap_exec, Mapping) else ""
            if not existing_ref and isinstance(result.capability_result, CapabilityResult):
                cap = result.capability_result
                payload = cap.value if cap.has_value else cap.content
                if isinstance(payload, Mapping):
                    existing_ref = str(payload.get("task_ref") or "")
                    existing_job = existing_job or str(payload.get("job_id") or "")
            if existing_ref:
                return existing_ref, existing_job

            host_jobs = getattr(engine, "host_tool_jobs", None)
            recorder = getattr(host_jobs, "record_completed_child", None)
            if not callable(recorder):
                return "", existing_job
            receipt = recorder(
                context=context,
                capability_id=target,
                call=routed_args,
                result=result,
                invocation_id=f"{execution_id}:{call_id}",
                parent_task_scope=parent_scope,
            )
            if isinstance(receipt, Mapping) and receipt.get("ok"):
                return str(receipt.get("task_ref") or ""), str(receipt.get("job_id") or "")
            return "", existing_job

        async def _invoke_tool(req: BridgeInvokeRequest) -> BridgeDispatchOutcome:
            target = canonical_tool_name(req.tool_name)
            routed_args = dict(req.arguments or {})
            if req.background and target == "run_command" and "background" not in routed_args:
                routed_args["background"] = True
            call_id = str(req.call_id or f"sub_{uuid.uuid4().hex[:12]}")
            try:
                result, envelope, bound_spec = await asyncio.to_thread(
                    _dispatch_routed,
                    target=target,
                    arguments=routed_args,
                    invocation_id=call_id,
                    background=True if req.background else None,
                )
            except ValueError as exc:
                code_str = str(exc) or "capability_not_allowed"
                return BridgeDispatchOutcome(
                    status="rejected",
                    error_code=code_str,
                    reason=code_str,
                    error_message=f"Tool invocation rejected: {code_str}",
                )

            task_ref = ""
            job_id = ""
            if isinstance(result, ToolExecutionResult):
                # A general evidence query must never re-send old delivery
                # intents. Owned start/call completion is handled below.
                if target != "read_task_output":
                    _capture_child_effects(result, f"invoke:{call_id}")
                task_ref, job_id = await asyncio.to_thread(
                    _record_sync_evidence,
                    target=target,
                    routed_args=routed_args,
                    call_id=call_id,
                    result=result,
                )
            return self._normalize_dispatch_outcome(
                result,
                envelope,
                task_ref=task_ref,
                job_id=job_id,
                spec=bound_spec,
            )

        wait_poll_sequence = 0

        async def _wait_task(req: BridgeWaitRequest) -> BridgeDispatchOutcome:
            nonlocal wait_poll_sequence
            # Polls are separate read operations, not retries of the original
            # tool invocation (nor repeats of the previous cached query).
            wait_poll_sequence += 1
            wait_args: dict[str, Any] = {"task_ref": req.task_ref}
            if req.wait_seconds is not None:
                wait_s = max(0.0, float(req.wait_seconds))
                wait_args["wait_seconds"] = 0 if wait_s < 1.0 else min(60, int(wait_s))
            if req.cursor:
                wait_args["cursor"] = req.cursor
            call_id = f"{req.call_id or 'wait'}:poll:{wait_poll_sequence}"
            try:
                result, envelope, bound_spec = await asyncio.to_thread(
                    _dispatch_routed,
                    target="read_task_output",
                    arguments=wait_args,
                    invocation_id=call_id,
                    background=None,
                )
            except ValueError as exc:
                code_str = str(exc) or "capability_not_allowed"
                return BridgeDispatchOutcome(
                    status="rejected",
                    error_code=code_str,
                    reason=code_str,
                    error_message=f"Task wait rejected: {code_str}",
                )
            if req.task_ref in bridge.owned_tasks_snapshot():
                _capture_child_effects(result, f"task:{req.task_ref}")
            outcome = self._normalize_dispatch_outcome(
                result, envelope, task_ref=req.task_ref, spec=bound_spec,
            )
            # read_task_output succeeds as a query even when the target failed.
            # tools.wait, however, reports the child's terminal execution state.
            if isinstance(outcome.data, Mapping) and outcome.data.get("status") in {"failed", "cancelled", "timed_out"}:
                execution_status = outcome.data["status"]
                status = "failed" if execution_status == "timed_out" else execution_status
                reason = str(outcome.data.get("reason") or execution_status)
                return replace(outcome, status=status, reason=reason,
                    error_code=reason, error_message=reason)
            return outcome

        async def _cancel_task(req: BridgeCancelRequest) -> BridgeDispatchOutcome:
            cancel_args = {"task_ref": req.task_ref}
            call_id = str(req.call_id or f"cancel_{uuid.uuid4().hex[:12]}")
            try:
                result, envelope, bound_spec = await asyncio.to_thread(
                    _dispatch_routed,
                    target="cancel_task",
                    arguments=cancel_args,
                    invocation_id=call_id,
                    background=None,
                )
            except ValueError as exc:
                code_str = str(exc) or "capability_not_allowed"
                return BridgeDispatchOutcome(
                    status="rejected",
                    error_code=code_str,
                    reason=code_str,
                    error_message=f"Task cancel rejected: {code_str}",
                )
            return self._normalize_dispatch_outcome(
                result,
                envelope,
                task_ref=req.task_ref,
                spec=bound_spec,
            )

        bridge = OrchestrationBridge(
            invoke_tool=_invoke_tool,
            wait_task=_wait_task,
            cancel_task=_cancel_task,
            workspace_tx=tx,
            cancel_requested=is_cancelled,
        )
        returned_pages = ReturnedPages()

        async def _handle_program_request(request: ToolCallRequest) -> dict[str, Any]:
            response = await bridge.handle_request(request)
            returned_pages.observe(response)
            return response

        def _on_abort() -> None:
            abort_event.set()
            cancel_event.set()
            parent_work.control("stop")

        async def _watch_external_cancel() -> None:
            while not cancel_event.is_set():
                if callable(context.cancel_requested) and bool(context.cancel_requested()):
                    _on_abort()
                    return
                await asyncio.sleep(0.05)

        watcher_task = asyncio.create_task(_watch_external_cancel())
        runtime_result: RuntimeResult | None = None
        fallback_cleanups: list[dict[str, Any]] = []
        try:
            runtime_result = await self._execute_runtime_fn(
                code,
                invoke_callback=_handle_program_request,
                workspace_transaction=tx,
                config=self._runtime_config,
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
                on_abort=_on_abort,
                cleanup_callback=bridge.cancel_active_children,
                cleanup_on_complete=True,
            )
        finally:
            watcher_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await watcher_task
            if runtime_result is None or not runtime_result.ok:
                parent_work.control("stop")
            if bridge.owned_tasks_snapshot():
                with suppress(Exception):
                    extra = await bridge.cancel_active_children()
                    for item in extra:
                        to_dict = getattr(item, "to_dict", None)
                        fallback_cleanups.append(to_dict() if callable(to_dict) else {"item": str(item)})
            if tx.is_active:
                with suppress(Exception):
                    tx.discard()
            parent_work.close()
            parent_work.finish()

        assert runtime_result is not None
        result = await self._format_runtime_result(
            engine=engine,
            context=context,
            execution_id=execution_id,
            runtime_result=runtime_result,
            bridge=bridge,
            returned_pages=returned_pages,
            workspace_store=workspace_store,
            scope=scope,
            fallback_cleanups=fallback_cleanups,
        )
        result.stream_events.extend(child_effect_events)
        return result

    @staticmethod
    async def _format_runtime_result(
        *,
        engine: Any,
        context: ToolExecutionContext,
        execution_id: str,
        runtime_result: RuntimeResult,
        bridge: OrchestrationBridge,
        returned_pages: ReturnedPages,
        workspace_store: OrchestrationWorkspaceStore,
        scope: OrchestrationWorkspaceScope,
        fallback_cleanups: list[dict[str, Any]],
    ) -> ToolExecutionResult:
        diag = runtime_result.diagnostics
        console_lines: list[dict[str, Any]] = []
        if diag is not None and diag.console_entries:
            remaining_chars = _MAX_CONSOLE_SUMMARY_CHARS
            for entry in diag.console_entries[:_MAX_CONSOLE_SUMMARY_ENTRIES]:
                msg = _bounded_text(entry.message, max(40, min(400, remaining_chars)))
                remaining_chars -= len(msg)
                console_lines.append({"seq": entry.seq, "level": entry.level, "message": msg})
                if remaining_chars <= 0:
                    break

        ledger_entries = [
            {
                "call_ref": entry.call_ref,
                "tool_name": entry.tool_name,
                "operation": entry.operation,
                "status": entry.status,
                **({"task_ref": entry.task_ref} if entry.task_ref else {}),
                **({"error_code": entry.error_code} if entry.error_code else {}),
            }
            for entry in bridge.ledger_snapshot()
        ]
        reloadable_tasks = [
            {
                "task_ref": entry.task_ref,
                "tool_name": entry.tool_name,
                "status": entry.status,
                "tool": "read_task_output",
            }
            for entry in bridge.ledger_snapshot()
            if entry.task_ref and entry.operation in {"call", "start"}
        ]

        workspace_summary: dict[str, Any] = {}
        if runtime_result.workspace_commit is not None:
            commit = runtime_result.workspace_commit
            workspace_summary = {
                "ok": commit.ok,
                "status": commit.status,
                "scope_revision": commit.scope_revision,
                "applied_writes": len(commit.committed_keys),
                "applied_deletes": len(commit.deleted_keys),
            }
        else:
            with suppress(Exception):
                idx = workspace_store.list_index(scope)
                workspace_summary = {
                    "ok": True,
                    "status": "unchanged" if runtime_result.ok else "discarded",
                    "scope_revision": idx.scope_revision,
                    "entry_count": idx.entry_count,
                }

        cleanup_list = list(diag.cleanup_results if diag is not None else ())
        if fallback_cleanups:
            seen_refs = {str(item.get("task_ref") or "") for item in cleanup_list if isinstance(item, Mapping)}
            for item in fallback_cleanups:
                ref = str(item.get("task_ref") or "")
                if not ref or ref not in seen_refs:
                    cleanup_list.append(item)

        payload: dict[str, Any] = {
            "ok": runtime_result.ok,
            "execution_id": execution_id,
            "status": runtime_result.status,
        }
        if runtime_result.ok:
            payload["value"] = runtime_result.value
        elif runtime_result.error is not None:
            payload["error"] = runtime_result.error.to_dict()
        if console_lines:
            payload["console"] = console_lines
        if diag is not None and diag.console_dropped_count:
            payload["console_dropped_count"] = diag.console_dropped_count
        if workspace_summary:
            payload["workspace"] = workspace_summary
        if ledger_entries:
            payload["subcalls"] = ledger_entries
        if reloadable_tasks:
            payload["reloadable_tasks"] = reloadable_tasks
        if diag is not None:
            diag_summary: dict[str, Any] = {
                "duration_ms": round(diag.duration_ms, 2),
                "tool_call_count": diag.tool_call_count,
                "workspace_call_count": diag.workspace_call_count,
            }
            if diag.unsettled_inflight_calls:
                diag_summary["unsettled_inflight_calls"] = list(diag.unsettled_inflight_calls)
            if cleanup_list:
                diag_summary["cleanup_results"] = cleanup_list
            payload["diagnostics"] = diag_summary

        try:
            rendered = _strict_json_dumps(payload)
        except (TypeError, ValueError) as exc:
            return OrchestrationHostExecutor._error_result(
                status="error",
                reason="non_json_serializable_result",
                message=f"Orchestration return value is not strict JSON-serializable: {exc}",
                details={"execution_id": execution_id},
            )

        if runtime_result.ok:
            cap_result = CapabilityResult(
                is_error=False,
                status="completed",
                content=payload,
                value=payload,
            )
        else:
            reason = (
                runtime_result.error.code
                if runtime_result.error is not None and runtime_result.error.code
                else runtime_result.status
            )
            cap_result = CapabilityResult(
                is_error=True,
                status=runtime_result.status,
                reason=reason,
                content=payload,
            )

        sink: GeneratedFileManagedArtifactSink | None = None
        gen_factory = getattr(engine, "_get_generated_file_service", None)
        if callable(gen_factory):
            with suppress(Exception):
                gen_service = gen_factory()
                if gen_service is not None:
                    sink = GeneratedFileManagedArtifactSink(gen_service)

        feedback, omitted = render_orchestration_feedback(
            payload, returned_pages, budget=DEFAULT_PLUGIN_RESULT_PREVIEW_CHARS,
        )
        envelope = await project_model_result(
            result=cap_result,
            rendered=rendered if omitted else feedback,
            capability_id="capability_exec",
            context=InvocationContext(
                profile_user_id=str(context.profile_user_id or ""),
                session_id=str(context.session_id or ""),
                client_mode=str(context.client_mode or ""),
            ),
            sink=sink,
            preview_chars=DEFAULT_PLUGIN_RESULT_PREVIEW_CHARS,
            prepared_preview=feedback if omitted else None,
        )
        merged_diagnostics = dict(envelope.diagnostics or {})
        merged_diagnostics.update(
            {
                "status": runtime_result.status,
                "tool_call_count": diag.tool_call_count if diag is not None else 0,
                "workspace_call_count": diag.workspace_call_count if diag is not None else 0,
            }
        )
        envelope = replace(envelope, diagnostics=merged_diagnostics)

        return ToolExecutionResult(
            tool_type="capability_exec",
            followup_context=envelope.content,
            followup_envelope=envelope,
            capability_result=cap_result,
            state_updates={
                "capability_execution": {
                    "tool_type": "capability_exec",
                    "execution_id": execution_id,
                    "status": runtime_result.status,
                    "ok": runtime_result.ok,
                }
            },
        )


__all__ = ["OrchestrationHostExecutor"]
