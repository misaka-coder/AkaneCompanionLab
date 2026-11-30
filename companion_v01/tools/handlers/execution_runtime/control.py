"""Interactive input, status pagination, and provider-confirmed cancellation."""

from __future__ import annotations

from typing import (
    Any,
)

from capcore import CapabilityResult

from companion_v01.capabilities.authorization.requests import build_approval_request_fingerprint

from companion_v01.execution.runs.commands import execute_exec_cancel, execute_exec_status

from ...definitions.execution import (
    EXEC_CANCEL_TOOL_SPEC,
    EXEC_INPUT_TOOL_SPEC,
    EXEC_STATUS_TOOL_SPEC,
)
from companion_v01.execution.contracts import (
    EXEC_MAX_STATUS_WAIT_SECONDS,
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_TIMED_OUT,
)

from ...contracts import ToolExecutionContext, ToolExecutionResult
from ...protocol.references import TASK_REFERENCE, resolve_task_call, reference_error_result, task_reference, task_argument

from .base import _ExecToolHandlerBase

from .run import ExecRunToolHandler


class ExecInputToolHandler(ExecRunToolHandler):
    """Reuse command authorization; input to an interpreter can execute code."""
    tool_type = "write_command_input"

    def tool_spec(self):
        return EXEC_INPUT_TOOL_SPEC

    def capability_status(self, **kwargs: Any) -> dict[str, Any]:
        if not callable(getattr(self.execution_provider, "input", None)):
            return {"enabled": False, "status": "unavailable", "reason": "interactive_input_not_supported"}
        return super().capability_status(**kwargs)

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        from companion_v01.execution.runs.output import is_valid_run_id
        if not isinstance(value, dict) or value.get("type") != self.tool_type:
            return None
        reference = task_argument(value)
        if not isinstance(reference, str) or not (is_valid_run_id(reference) or TASK_REFERENCE.fullmatch(reference)):
            return None
        action = value.get("action")
        if action not in {"write", "status"}:
            return None
        result = {"type": self.tool_type, "task_ref": reference, "action": action}
        if action == "status":
            return None if any(k in value for k in ("sequence", "text", "close")) else result
        if type(value.get("sequence")) is not int or value["sequence"] < 1:
            return None
        text, close = value.get("text", ""), value.get("close", False)
        if not isinstance(text, str) or len(text) > 16384 or type(close) is not bool:
            return None
        if not text and not close:
            return None
        return {**result, "sequence": value["sequence"], "text": text, "close": close}

    def _fingerprint(self, call: dict[str, Any]) -> str:
        return build_approval_request_fingerprint({k: call[k] for k in ("run_id", "action", "sequence", "text", "close") if k in call})

    @staticmethod
    def _approval_explanation(context: ToolExecutionContext) -> tuple[str, str, str, str]:
        return ("command_input_requires_confirmation", "向运行中的命令输入需要确认",
                "Akane 想向当前会话的命令写入输入；解释器可能将输入作为代码执行。",
                "[approval required: 请在能力审批中允许这次命令输入]")

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        try:
            call = resolve_task_call(self.reference_store, context, call)
        except ValueError as error:
            return reference_error_result(self.tool_type, error, context=context)
        if not callable(getattr(self.execution_provider, "input", None)):
            return self._unavailable_result("interactive_input_not_supported", context=context)
        if call["action"] == "write":
            decision = self._permission_decision(context, {"run_id": call["run_id"], "sequence": call["sequence"],
                "input_chars": len(call["text"]), "close": call["close"]})
            if not decision.allowed:
                if decision.requires_user_decision:
                    return self._ask_or_redeem(context, decision, call)
                return self._blocked(str(decision.reason or "capability_disabled_by_policy"), context=context)
        return self._execute_command(self.execution_provider, call, context)

    def _execute_command(self, provider: Any, call: dict[str, Any], context: ToolExecutionContext, *, workspace_id: str = "") -> ToolExecutionResult:
        import json
        result = provider.input(owner=self._owner(context), **{k: v for k, v in call.items() if k in {"run_id", "action", "sequence", "text", "close"}})
        data = {**result, "run_id": call["run_id"], "tool_type": self.tool_type}
        reference = task_reference(self.reference_store, context, call["run_id"])
        data["task_ref"] = reference
        capability_result = None
        if self._is_program_consumer(context):
            cap_payload = {
                key: value
                for key, value in data.items()
                if key != "tool_type" and (key != "run_id" or self.reference_store is None)
            }
            status = str(cap_payload.get("status") or "")
            reason = str(cap_payload.get("reason") or "")
            if status in {"idle", "pending", "written"}:
                capability_result = CapabilityResult(
                    is_error=False,
                    status="pending" if status == "pending" else "ok",
                    reason=reason,
                    content=cap_payload,
                    value=cap_payload,
                )
            else:
                capability_result = CapabilityResult(
                    is_error=True,
                    status=status or "rejected",
                    reason=reason or status or "input_rejected",
                    content=cap_payload,
                )
        feedback = json.dumps({k: v for k, v in data.items() if k != "run_id"}, ensure_ascii=False) + "\nwritten 只表示已写入管道；用 read_task_output 查看程序实际输出。pending 时查询 write_command_input(action=status)，不要换序号重发。"
        return ToolExecutionResult(tool_type=self.tool_type,
            capability_result=capability_result,
            stream_events=[{"type": "capability_execution_result", **data}],
            followup_context=feedback, state_updates={"capability_execution": data})


class ExecStatusToolHandler(_ExecToolHandlerBase):
    """``read_task_output``: query a run and read incremental output by cursor."""

    tool_type = "read_task_output"

    def tool_spec(self):
        return EXEC_STATUS_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        run_id = task_argument(value)
        if not run_id:
            return None
        normalized: dict[str, Any] = {"type": self.tool_type, "task_ref": run_id}
        if any(key in value for key in ("output_view", "line_count", "start_line", "query", "context_lines")):
            from companion_v01.execution.runs.views import normalize_output_query
            try:
                normalized.update(normalize_output_query(value))
            except ValueError:
                return None
        cursor = value.get("cursor")
        if cursor is not None:
            normalized["cursor"] = str(cursor).strip()
        if value.get("wait_seconds") is not None:
            try:
                normalized["wait_seconds"] = int(value.get("wait_seconds"))
            except (TypeError, ValueError):
                return None
        return normalized

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        try:
            call = resolve_task_call(self.reference_store, context, call)
        except ValueError as error:
            return reference_error_result(self.tool_type, error, context=context)
        provider = self.execution_provider
        if provider is None:
            return self._unavailable_result("execution_provider_unconfigured", context=context)
        run_id = str(call.get("run_id") or "").strip()
        mapped = execute_exec_status(
            provider,
            owner=self._owner(context),
            run_id=run_id,
            cursor=str(call.get("cursor") or "").strip() or None,
            wait_seconds=call.get("wait_seconds"),
        )
        from companion_v01.execution.runs.views import with_output_view
        mapped = with_output_view(mapped, provider, self._owner(context), call,
            default="since" if call.get("cursor") else "head_tail")
        mapped = self._settle_resources(mapped, run_id=run_id, context=context)
        runtime = getattr(self, "execution_job_runtime", None)
        if runtime is not None:
            runtime.observe_query(context=context, mapped=mapped)
        for scope in (context.execution_scope, context.parent_task_scope):
            if scope is not None and scope.pending_work is not None:
                scope.pending_work.observe(run_id, mapped)
                if mapped.event_status in {
                    EXEC_STATUS_COMPLETED, EXEC_STATUS_FAILED, EXEC_STATUS_TIMED_OUT, EXEC_STATUS_CANCELLED,
                }:
                    scope.pending_work.acknowledge(run_id)
        return self._mapped_result(mapped, context=context, call=call)


class ExecCancelToolHandler(_ExecToolHandlerBase):
    """``cancel_task``: stop a run after the provider confirms termination."""

    tool_type = "cancel_task"

    def tool_spec(self):
        return EXEC_CANCEL_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        run_id = task_argument(value)
        if not run_id:
            return None
        return {"type": self.tool_type, "task_ref": run_id}

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        try:
            call = resolve_task_call(self.reference_store, context, call)
        except ValueError as error:
            return reference_error_result(self.tool_type, error, context=context)
        provider = self.execution_provider
        if provider is None:
            return self._unavailable_result("execution_provider_unconfigured", context=context)
        run_id = str(call.get("run_id") or "").strip()
        runtime = getattr(self, "execution_job_runtime", None)
        if runtime is not None:
            runtime.request_cancel(context=context, run_id=run_id)
        mapped = execute_exec_cancel(
            provider,
            owner=self._owner(context),
            run_id=run_id,
        )
        mapped = self._settle_resources(mapped, run_id=run_id, context=context)
        runtime = getattr(self, "execution_job_runtime", None)
        if runtime is not None:
            runtime.observe_query(context=context, mapped=mapped)
        if (
            mapped.event_status == EXEC_STATUS_CANCELLED
            or (mapped.event_status == "already_ended" and mapped.reason in {
                EXEC_STATUS_COMPLETED, EXEC_STATUS_FAILED, EXEC_STATUS_TIMED_OUT, EXEC_STATUS_CANCELLED,
            })
        ):
            for scope in (context.execution_scope, context.parent_task_scope):
                if scope is not None and scope.pending_work is not None:
                    scope.pending_work.acknowledge(run_id)
        return self._mapped_result(mapped, context=context, call=call)
