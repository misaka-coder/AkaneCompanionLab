"""Execution result projection, continuation metadata, and artifact delivery feedback."""

from __future__ import annotations

import json

from dataclasses import (
    replace,
)

from typing import (
    Any,
)

from capcore import CapabilityResult

from companion_v01.execution.contracts import (
    ARTIFACT_STATUS_NOT_REQUESTED,
    ARTIFACT_STATUS_REGISTRATION_FAILED,
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_RUNNING,
    EXEC_STATUS_TIMED_OUT,
    EXEC_STATUS_UNAVAILABLE,
    EXEC_REASON_OUTPUT_OPEN_AFTER_EXIT,
)

from ...contracts import ToolExecutionContext, ToolExecutionResult, ToolFollowupEnvelope
from ...protocol.references import task_reference, page_reference


class ExecutionReceiptMixin:
    """Bounded tool receipts, real command coordinates, and artifact feedback."""

    @staticmethod
    def _is_program_consumer(context: Any) -> bool:
        return getattr(context, "result_consumer", "model") == "program"

    def _rejection_capability_result(
        self,
        *,
        context: Any,
        status: str,
        reason: str,
    ) -> CapabilityResult | None:
        if not self._is_program_consumer(context):
            return None
        payload = {"status": status, "reason": reason, "executed": False}
        return CapabilityResult(
            is_error=True,
            status=status,
            reason=reason,
            content=payload,
        )

    def _mapped_capability_result(
        self,
        *,
        mapped: Any,
        data: dict[str, Any],
        reference: str,
        next_cursor: str | None,
        context: Any,
    ) -> CapabilityResult | None:
        if not self._is_program_consumer(context):
            return None
        status = str(mapped.event_status or "")
        reason = str(mapped.reason or "")
        if self.tool_type == "cancel_task":
            is_error = (data.get("ok") is False) or status not in {"cancelled", "already_ended"}
        elif self.tool_type == "read_task_output":
            # A known failed/cancelled process is a successful query, not a
            # failed query. Preserve the execution status inside the value.
            is_error = status not in {
                EXEC_STATUS_COMPLETED, EXEC_STATUS_RUNNING, EXEC_STATUS_FAILED,
                EXEC_STATUS_TIMED_OUT, EXEC_STATUS_CANCELLED,
            }
        else:
            is_error = status not in {
                EXEC_STATUS_COMPLETED,
                EXEC_STATUS_RUNNING,
                "ok",
                "accepted",
                "queued",
                "pending",
                "cancelling",
            }
        payload: dict[str, Any] = {"status": status}
        if reference:
            payload["task_ref"] = reference
        if self.reference_store is None and data.get("run_id"):
            payload["run_id"] = str(data.get("run_id") or "")
        if "ok" in data:
            payload["ok"] = bool(data.get("ok"))
        if reason or "reason" in data:
            payload["reason"] = reason
        for key in (
            "exit_code",
            "progress",
            "stdout",
            "stderr",
            "tail",
            "output",
            "effective_cwd",
            "workspace_id",
        ):
            if key in data and data[key] is not None:
                payload[key] = data[key]
        if isinstance(data.get("output_view"), dict):
            payload["output_view"] = dict(data["output_view"])
        if next_cursor:
            payload["next_cursor"] = next_cursor
        if data.get("output_ref"):
            payload["output_ref"] = str(data.get("output_ref") or "")
        for key in ("max_chars", "actual_chars", "started_at", "finished_at", "observed_at"):
            if data.get(key) is not None:
                payload[key] = data.get(key)
        if "generated_resources" in data and data.get("generated_resources") is not None:
            payload["generated_resources"] = list(data.get("generated_resources") or [])
        for key in ("artifact_status", "artifact_reason"):
            if data.get(key):
                payload[key] = str(data.get(key) or "")
        if isinstance(data.get("next_action"), dict):
            payload["next_action"] = dict(data.get("next_action") or {})
        if isinstance(data.get("feedback_notes"), list) and data.get("feedback_notes"):
            payload["feedback_notes"] = list(data.get("feedback_notes") or [])
        if is_error:
            return CapabilityResult(
                is_error=True,
                status=status or "error",
                reason=reason or status or "execution_failed",
                content=payload,
            )
        lifecycle_statuses = {
            EXEC_STATUS_RUNNING,
            "accepted",
            "queued",
            "paused",
            "cancelling",
            EXEC_STATUS_CANCELLED,
            "already_ended",
        }
        cap_status = status if status in lifecycle_statuses else "ok"
        if self.tool_type == "read_task_output" and status != EXEC_STATUS_RUNNING:
            cap_status = "ok"
        return CapabilityResult(
            is_error=False,
            status=cap_status,
            reason=reason,
            content=payload,
            value=payload,
        )

    def _unavailable_result(
        self,
        reason: str,
        *,
        context: ToolExecutionContext | None = None,
    ) -> ToolExecutionResult:
        clean_reason = str(reason or "execution_provider_unconfigured")
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=self._rejection_capability_result(
                context=context,
                status="unavailable",
                reason=clean_reason,
            ),
            stream_events=[
                {
                    "type": "capability_execution_result",
                    "tool_type": self.tool_type,
                    "status": "unavailable",
                    "reason": clean_reason,
                }
            ],
            followup_context=(
                f"<capability_unavailable>执行器不可用，本次未执行：{clean_reason}。</capability_unavailable>"
            ),
            state_updates={
                "capability_execution": {
                    "tool_type": self.tool_type,
                    "status": "unavailable",
                    "reason": clean_reason,
                }
            },
        )

    def _mapped_result(self, mapped: Any, *, context=None, call=None) -> ToolExecutionResult:
        data = dict(mapped.data or {})
        next_cursor = str(data.get("next_cursor") or "").strip() or None
        reference = str(data.get("run_id") or "")
        feedback = str(mapped.model_feedback or "")
        wait_for_output = mapped.event_status == EXEC_STATUS_RUNNING and (
            not data["output_view"]["has_omitted_output"] if "output_view" in data
            else not any(data.get(key) for key in ("tail", "stdout", "stderr"))
        )
        if self.reference_store is not None and context is not None and reference:
            reference = task_reference(self.reference_store, context, reference)
            next_cursor = page_reference(self.reference_store, context, tool="read_task_output",
                target=str(data["run_id"]), cursor=next_cursor)
            data["task_ref"] = reference
            if "output_view" in data:
                from companion_v01.execution.runs.views import output_view_feedback
                view = {**data["output_view"], "output": data["output"], "next_cursor": next_cursor}
                feedback = output_view_feedback(view, reference, call or {})
            else:
                facts = {key: data[key] for key in ("status", "exit_code", "reason", "progress") if key in data}
                facts.update(task_ref=reference)
                output = str(data.get("tail") or "")
                if "stdout" in data or "stderr" in data:
                    from companion_v01.execution.runs.feedback import _format_execution_output
                    output = _format_execution_output(stdout=data.get("stdout", ""), stderr=data.get("stderr", ""))
                output = output or ("(no new captured stdout/stderr; task is still running)" if mapped.event_status == EXEC_STATUS_RUNNING else "(no output in this page)")
                feedback = json.dumps(facts, ensure_ascii=False, separators=(",", ":")) + "\n" + output
                if mapped.reason == EXEC_REASON_OUTPUT_OPEN_AFTER_EXIT:
                    from companion_v01.execution.runs.feedback import _OPEN_OUTPUT_MARKER
                    feedback += "\n" + _OPEN_OUTPUT_MARKER
                if next_cursor:
                    label = "status_query" if wait_for_output else "next_call"
                    feedback += "\n" + label + ": read_task_output(" + json.dumps({"task_ref": reference, "cursor": next_cursor}, separators=(",", ":")) + ")"
            if "effective_cwd" in data:
                feedback += "\n" + json.dumps({key: data[key] for key in ("effective_cwd", "workspace_id") if key in data}, ensure_ascii=False)
            for note in data.get("feedback_notes") or []:
                feedback += "\n" + note
        continuation = (
            {
                "type": "read_task_output",
                "task_ref": reference,
                "cursor": next_cursor,
            }
            if next_cursor
            else None
        )
        state_updates: dict[str, Any] = {
            "capability_execution": {
                "tool_type": self.tool_type,
                "status": str(mapped.event_status or ""),
                "reason": str(mapped.reason or ""),
                "run_id": str(data.get("run_id") or ""),
                "task_ref": reference,
                "exit_code": data.get("exit_code"),
                "next_cursor": next_cursor,
                "output_ref": str(data.get("output_ref") or "") or None,
                "started_at": data.get("started_at"),
                "finished_at": data.get("finished_at"),
                "observed_at": data.get("observed_at"),
            }
        }
        for key in ("max_chars", "actual_chars"):
            if data.get(key) is not None:
                state_updates["capability_execution"][key] = data.get(key)
        for key in ("effective_cwd", "workspace_id"):
            if data.get(key) is not None:
                state_updates["capability_execution"][key] = data.get(key)
        for key in ("output", "output_view", "progress"):
            if key in data:
                state_updates["capability_execution"][key] = data[key]
        if data.get("generated_resources"):
            state_updates["capability_execution"]["generated_resources"] = list(data.get("generated_resources") or [])
        if data.get("artifact_status"):
            state_updates["capability_execution"]["artifact_status"] = str(data.get("artifact_status") or "")
        if data.get("artifact_reason"):
            state_updates["capability_execution"]["artifact_reason"] = str(data.get("artifact_reason") or "")
        if data.get("next_action"):
            state_updates["capability_execution"]["next_action"] = dict(data.get("next_action") or {})
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=self._mapped_capability_result(
                mapped=mapped,
                data=data,
                reference=reference,
                next_cursor=next_cursor,
                context=context,
            ),
            stream_events=[dict(mapped.event)],
            followup_context=feedback,
            followup_envelope=ToolFollowupEnvelope(
                content=feedback,
                producer_bounded=True,
                complete=next_cursor is None,
                continuation=continuation,
            ),
            state_updates=state_updates,
        )

    @staticmethod
    def _with_execution_location(
        mapped: Any,
        *,
        provider: Any,
        cwd: str,
        workspace_id: str,
    ) -> Any:
        """Attach the one actual command coordinate without duplicating project state."""

        resolver = getattr(provider, "resolve_workdir", None)
        if not callable(resolver):
            return mapped
        try:
            effective_cwd = str(resolver(cwd))
        except Exception:
            return mapped
        data = dict(mapped.data or {})
        data["effective_cwd"] = effective_cwd
        data["workspace_id"] = str(workspace_id or "")
        event = dict(mapped.event or {})
        event["effective_cwd"] = effective_cwd
        if workspace_id:
            event["workspace_id"] = str(workspace_id)
        feedback = str(mapped.model_feedback or "")
        location = f"effective_cwd={effective_cwd}; workspace_id={workspace_id or 'none'}"
        feedback = f"{feedback}\n[{location}]" if feedback else f"[{location}]"
        return replace(mapped, data=data, event=event, model_feedback=feedback)

    def _blocked(
        self,
        reason: str,
        *,
        context: ToolExecutionContext | None = None,
    ) -> ToolExecutionResult:
        clean_reason = str(reason or "capability_disabled_by_policy")
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=self._rejection_capability_result(
                context=context,
                status="blocked",
                reason=clean_reason,
            ),
            stream_events=[
                {
                    "type": "capability_execution_result",
                    "tool_type": self.tool_type,
                    "status": "blocked",
                    "reason": clean_reason,
                }
            ],
            followup_context=(
                f"命令被当前能力策略阻止，本次未执行：{clean_reason}。"
            ),
            state_updates={
                "capability_execution": {
                    "tool_type": self.tool_type,
                    "status": "blocked",
                    "reason": clean_reason,
                }
            },
        )

    def _resource_rejected(
        self,
        reason: str,
        *,
        context: ToolExecutionContext | None = None,
    ) -> ToolExecutionResult:
        clean_reason = str(reason or "execution_resources_rejected")
        guidance = (
            "先用 manage_project_workspace(action=open) 注册该目录，再重试；已有文件可用 manage_generated_file(action=register) 登记。"
            if clean_reason in {"output_cwd_not_registered", "output_cwd_escapes_workspace"}
            else "请检查资源句柄、目标相对路径与输出声明后调整。"
        )
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=self._rejection_capability_result(
                context=context,
                status="blocked",
                reason=clean_reason,
            ),
            stream_events=[
                {
                    "type": "capability_execution_result",
                    "tool_type": self.tool_type,
                    "status": "blocked",
                    "reason": clean_reason,
                }
            ],
            followup_context=(
                f"这次命令没有执行：资源暂存被拒绝（{clean_reason}）。{guidance}"
            ),
            state_updates={
                "capability_execution": {
                    "tool_type": self.tool_type,
                    "status": "blocked",
                    "reason": clean_reason,
                }
            },
        )

    def _project_rejected(
        self,
        reason: str,
        *,
        context: ToolExecutionContext | None = None,
    ) -> ToolExecutionResult:
        clean_reason = str(reason or "project_workspace_rejected")
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=self._rejection_capability_result(
                context=context,
                status="rejected",
                reason=clean_reason,
            ),
            stream_events=[
                {
                    "type": "capability_execution_result",
                    "tool_type": self.tool_type,
                    "status": "rejected",
                    "reason": clean_reason,
                }
            ],
            followup_context=(
                f"这次命令没有执行：{clean_reason}。alias:project 需要先选择持久项目；"
                "也可以先用真实命令发现目录，再直接传可访问的 cwd。不要猜测服务器目录。"
            ),
            state_updates={
                "capability_execution": {
                    "tool_type": self.tool_type,
                    "status": "rejected",
                    "reason": clean_reason,
                }
            },
        )

    def _enrich_resources(self, mapped: Any, registration: dict[str, Any], *, context=None) -> Any:
        if not isinstance(registration, dict):
            return mapped
        resources = list(registration.get("generated_resources") or [])
        artifact_status = str(registration.get("artifact_status") or ARTIFACT_STATUS_NOT_REQUESTED)
        data = dict(mapped.data or {})
        data["generated_resources"] = resources
        data["artifact_status"] = artifact_status
        artifact_reason = str(registration.get("reason") or "")
        if artifact_reason:
            data["artifact_reason"] = artifact_reason
        feedback = str(mapped.model_feedback or "")
        if resources:
            labels = "、".join(f"{item.get('handle')}({item.get('name')})" for item in resources)
            targets = [item.get("handle") for item in resources]
            task_owned = context is not None and context.execution_scope is not None
            if not task_owned:
                data["next_action"] = {"tool": "send_file", "targets": targets}
            delivery = ("文件句柄和哈希随任务结果交给父代理；由父代理处理用户交付。" if task_owned
                        else "需要交付时调用 send_file(targets=[...])；不要自动替用户发送。")
            if artifact_status == ARTIFACT_STATUS_REGISTRATION_FAILED:
                reason = artifact_reason or "output_registration_incomplete"
                feedback = (
                    f"{feedback}\n仅部分输出登记成功：{labels}；其余输出登记失败（{reason}）。"
                    f"{delivery}其余文件尚未登记。"
                )
            else:
                feedback = (
                    f"{feedback}\n已登记生成资源：{labels}。{delivery}"
                )
        elif artifact_status == ARTIFACT_STATUS_REGISTRATION_FAILED:
            reason = artifact_reason or "unknown"
            feedback = (
                f"{feedback}\n命令已完成，但输出登记失败（{reason}）。请调整输出声明或告知用户交付失败，"
                "不要声称文件已经生成或已经交付。"
            )
        original = str(mapped.model_feedback or "")
        if feedback != original:
            data["feedback_notes"] = [*data.get("feedback_notes", []), feedback[len(original):].lstrip("\n")]
        return replace(mapped, data=data, model_feedback=feedback)

    def _settle_resources(
        self,
        mapped: Any,
        *,
        run_id: str,
        context: ToolExecutionContext,
        initial_result: bool = False,
    ) -> Any:
        """Finalize declared files only after known completion or a rejected start.

        A query error or unavailable query cannot confirm that a process ended.
        Preserve its staged files and binding for a later authoritative result.
        """

        bridge = self.resource_bridge
        if bridge is None or not run_id:
            return mapped
        owner = self._owner(context)
        if not bridge.has_binding(run_id=run_id, owner=owner):
            return mapped
        status = str(mapped.event_status or "")
        if status == "already_ended":
            status = str(mapped.reason or "")
        if status == EXEC_STATUS_COMPLETED:
            registration = bridge.register_outputs(run_id=run_id, owner=owner)
        elif status in {EXEC_STATUS_FAILED, EXEC_STATUS_TIMED_OUT, EXEC_STATUS_CANCELLED}:
            registration = bridge.finalize_without_outputs(
                run_id=run_id, owner=owner, reason=f"command_{status}",
            )
        elif initial_result and status == EXEC_STATUS_UNAVAILABLE:
            registration = bridge.finalize_without_outputs(
                run_id=run_id, owner=owner, reason="command_not_started",
            )
        else:
            return mapped
        return self._enrich_resources(mapped, registration, context=context)

    def _job_tracking_rejected(
        self,
        reason: str,
        *,
        context: ToolExecutionContext | None = None,
    ) -> ToolExecutionResult:
        clean_reason = str(reason or "host_job_unavailable")[:160]
        return ToolExecutionResult(
            tool_type=self.tool_type,
            capability_result=self._rejection_capability_result(
                context=context,
                status="failed",
                reason=clean_reason,
            ),
            stream_events=[{
                "type": "capability_execution_result",
                "tool_type": self.tool_type,
                "status": "failed",
                "reason": clean_reason,
            }],
            followup_context=(
                f"<tool_use_error>命令没有开始：后台执行状态未能可靠登记（{clean_reason}）。"
                "请如实说明失败，不要声称命令正在运行。</tool_use_error>"
            ),
            state_updates={
                "capability_execution": {
                    "tool_type": self.tool_type,
                    "status": "failed",
                    "reason": clean_reason,
                }
            },
        )
