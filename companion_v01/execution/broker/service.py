"""Instance-owned dispatch, receipt validation and original idempotency ledgers."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import logging
import threading
import time
import uuid
from typing import Any, Callable, Mapping

from capcore import CapabilityToolSpec

from companion_v01.execution.broker.contracts import (
    BrokerExecutionResult,
    CapabilityOfferSource,
    ExecutionReceipt,
    ServerLocalBrokerResult,
)


logger = logging.getLogger("akane.execution.broker")


def _dispatch_diagnostic(exc: Exception, *, executor: str) -> dict[str, str]:
    """Correlate unknown outcomes without logging arguments or exception payloads."""
    # Custom exception names/messages/tracebacks can contain private external
    # data. Report the nearest built-in family, not arbitrary plugin text.
    exception_type = next(
        (cls.__name__ for cls in (TimeoutError, ConnectionError, PermissionError,
         FileNotFoundError, OSError, TypeError, ValueError, RuntimeError, Exception)
         if isinstance(exc, cls)),
        "Exception",
    )
    category = (
        "timeout" if isinstance(exc, TimeoutError) else
        "connection" if isinstance(exc, ConnectionError) else
        "os_error" if isinstance(exc, OSError) else "implementation_error"
    )
    diagnostic = {
        "diagnostic_id": uuid.uuid4().hex,
        "executor": executor,
        "stage": "policy_or_dispatch",
        "category": category,
        "exception_type": exception_type,
    }
    logger.warning("broker_execution_unknown %s", json.dumps(diagnostic, sort_keys=True))
    return diagnostic


class ExecutorBroker:
    """Instance-owned dispatch and idempotency boundary for every executor."""

    def __init__(self, offer_source: CapabilityOfferSource | None, *, clock=time.time, resource_policy=None, execution_policies=None) -> None:
        from companion_v01.execution.policies.limits import ExecutionResourcePolicy
        from companion_v01.execution.policies.pipeline import ExecutionPolicyPipeline
        self.resource_policy = resource_policy or ExecutionResourcePolicy()
        self.execution_policies = execution_policies or ExecutionPolicyPipeline()
        self.offer_source = offer_source
        self._clock = clock
        self._lock = threading.RLock()
        self._ledger: dict[
            tuple[str, str],
            tuple[str, BrokerExecutionResult | None],
        ] = {}
        self._server_local_ledger: dict[
            tuple[str, str],
            tuple[str, str, ServerLocalBrokerResult | None],
        ] = {}

    def execute_server_local(
        self,
        *,
        tool_id: str,
        invocation_id: str,
        dispatch: Callable[[], Any],
        retain_result: bool = True,
        ledger_scope: str = "",
        request_data: Mapping[str, Any] | None = None,
        input_arguments: Mapping[str, Any] | None = None,
        policy_spec=None,
        policy_client_mode="",
    ) -> ServerLocalBrokerResult:
        clean_tool_id = str(tool_id or "").strip()
        clean_invocation_id = str(invocation_id or "").strip()
        if not clean_tool_id:
            return ServerLocalBrokerResult(status="rejected", reason="missing_tool_id")
        if not clean_invocation_id:
            return ServerLocalBrokerResult(status="rejected", reason="missing_invocation_id")
        if not callable(dispatch):
            return ServerLocalBrokerResult(status="rejected", reason="invalid_server_local_dispatch")
        ledger_key = (str(ledger_scope or "").strip(), clean_invocation_id)
        request_fingerprint = _broker_request_fingerprint(
            {"tool_id": clean_tool_id, "request": dict(request_data or {})}
        )

        with self._lock:
            if ledger_key in self._ledger:
                return ServerLocalBrokerResult(
                    status="rejected",
                    reason="invocation_id_executor_conflict",
                )
            existing = self._server_local_ledger.get(ledger_key)
            if existing is not None:
                existing_tool_id, existing_fingerprint, existing_result = existing
                if existing_tool_id != clean_tool_id:
                    return ServerLocalBrokerResult(
                        status="rejected",
                        reason="invocation_id_tool_conflict",
                    )
                if existing_fingerprint != request_fingerprint:
                    return ServerLocalBrokerResult(
                        status="rejected",
                        reason="invocation_id_request_conflict",
                    )
                if existing_result is None:
                    return ServerLocalBrokerResult(
                        status="running",
                        reason="duplicate_invocation_in_progress",
                    )
                return existing_result
            self._server_local_ledger[ledger_key] = (
                clean_tool_id,
                request_fingerprint,
                None,
            )
            if len(self._server_local_ledger) > 512:
                terminal = [
                    key
                    for key, value in self._server_local_ledger.items()
                    if value[2] is not None
                ]
                # Pending reservations are not cache entries: evicting one can
                # dispatch the same action again while the first is still live.
                for key in terminal[:-384]:
                    del self._server_local_ledger[key]

        from companion_v01.execution.policies.limits import (
            dispatch_with_resource_policy,
            ExecutionResourceLimitExceeded,
        )
        from companion_v01.execution.policies.contracts import ExecutionPolicyRejected
        arguments = input_arguments if input_arguments is not None else dict(request_data or {})
        try:
            raw_result = dispatch_with_resource_policy(self.resource_policy, clean_tool_id,
                arguments, lambda: self.execution_policies.execute(tool_id=clean_tool_id,
                    invocation_id=clean_invocation_id, arguments=arguments, dispatch=dispatch,
                    spec=policy_spec, client_mode=policy_client_mode))
            if raw_result is None:
                result = ServerLocalBrokerResult(
                    status="failed",
                    reason="server_local_empty_result",
                )
            else:
                result = ServerLocalBrokerResult(
                    status="succeeded",
                    result=raw_result,
                )
        except ExecutionResourceLimitExceeded as exc:
            result = ServerLocalBrokerResult(status="resource_exhausted", reason=exc.result.reason,
                                             resource_limit=exc.result.content)
        except ExecutionPolicyRejected as exc:
            result = ServerLocalBrokerResult(status=exc.status, reason=str(exc), policy_failure=exc.details)
        except Exception as exc:
            result = ServerLocalBrokerResult(
                status="execution_unknown",
                reason="server_local_dispatch_failed",
                diagnostic=_dispatch_diagnostic(exc, executor="server_local"),
            )

        ledger_result = result
        if result.status == "succeeded" and not retain_result:
            ledger_result = ServerLocalBrokerResult(status="succeeded", reason="completed")
        with self._lock:
            self._server_local_ledger[ledger_key] = (
                clean_tool_id,
                request_fingerprint,
                ledger_result,
            )
        return result

    def execute(
        self,
        *,
        spec: CapabilityToolSpec,
        receipt_value: Mapping[str, Any] | None,
        invocation_id: str,
        arguments: Mapping[str, Any],
        timeout_seconds: float = 15.0,
        ledger_scope: str = "",
        policy_client_mode: str = "",
    ) -> BrokerExecutionResult:
        receipt = ExecutionReceipt.from_mapping(receipt_value)
        if receipt is None:
            return BrokerExecutionResult(
                status="rejected",
                reason="missing_execution_receipt",
                model_feedback="当前桌面动作没有有效的执行凭据，不能执行。",
            )
        if receipt.offer_expires_at <= float(self._clock()):
            refresh = getattr(self.offer_source, "refresh_receipt", None)
            if callable(refresh):
                receipt = refresh(spec, receipt) or receipt
        if receipt.offer_expires_at <= float(self._clock()):
            return BrokerExecutionResult(
                status="unavailable_before_dispatch",
                reason="offer_expired",
                model_feedback="当前桌面执行器不可用，这次桌面操作未执行。",
            )
        clean_invocation_id = str(invocation_id or "").strip()
        if not clean_invocation_id:
            return BrokerExecutionResult(status="rejected", reason="missing_invocation_id")
        ledger_key = (str(ledger_scope or "").strip(), clean_invocation_id)
        request_fingerprint = _broker_request_fingerprint(
            {
                "tool_id": spec.capability_id,
                "schema_hash": spec.schema_hash,
                "instance_id": receipt.instance_id,
                "arguments": dict(arguments),
            }
        )
        with self._lock:
            if ledger_key in self._server_local_ledger:
                return BrokerExecutionResult(
                    status="rejected",
                    reason="invocation_id_executor_conflict",
                )
            if ledger_key in self._ledger:
                existing_fingerprint, existing_result = self._ledger[ledger_key]
                if existing_fingerprint != request_fingerprint:
                    return BrokerExecutionResult(
                        status="rejected",
                        reason="invocation_id_request_conflict",
                    )
                if existing_result is None:
                    return BrokerExecutionResult(
                        status="running",
                        reason="duplicate_invocation_in_progress",
                        model_feedback="同一桌面动作已经在处理中，不会重复执行。",
                    )
                return existing_result
            self._ledger[ledger_key] = (request_fingerprint, None)
            if len(self._ledger) > 512:
                terminal = [
                    key
                    for key, value in self._ledger.items()
                    if value[1] is not None
                ]
                # Capacity pressure may prune terminal receipts, never live work.
                for key in terminal[:-384]:
                    del self._ledger[key]
        from companion_v01.execution.policies.limits import (
            current_resource_budget,
            ExecutionResourceBudget,
        )
        budget = current_resource_budget.get() or ExecutionResourceBudget(self.resource_policy)
        failed = budget.input_failure(arguments)
        if failed is not None:
            failed.content["target"] = spec.capability_id
            result = BrokerExecutionResult(status="resource_exhausted", reason=failed.reason,
                model_feedback=json.dumps(failed.content, ensure_ascii=False), data={"resource_limit": failed.content})
            with self._lock:
                self._ledger[ledger_key] = (request_fingerprint, result)
            return result
        source = self.offer_source
        if source is None:
            result = BrokerExecutionResult(
                status="unavailable_before_dispatch",
                reason="executor_unavailable",
                model_feedback="当前桌面执行器不可用，这次桌面操作未执行。",
            )
        else:
            reason = source.validate_receipt(spec, receipt)
            if reason:
                result = BrokerExecutionResult(
                    status="unavailable_before_dispatch",
                    reason=reason,
                    model_feedback="当前桌面执行器不可用，这次桌面操作未执行。",
                )
            else:
                try:
                    from companion_v01.execution.policies.contracts import ExecutionPolicyRejected
                    result = self.execution_policies.execute(tool_id=spec.capability_id,
                        invocation_id=clean_invocation_id, arguments=dict(arguments), spec=spec,
                        executor="desktop_satellite", client_mode=policy_client_mode, dispatch=lambda: source.dispatch(
                            spec=spec, receipt=receipt, invocation_id=clean_invocation_id,
                            arguments=dict(arguments), timeout_seconds=max(1.0, min(30.0, float(timeout_seconds)))))
                except ExecutionPolicyRejected as exc:
                    result = BrokerExecutionResult(status=exc.status, reason=str(exc),
                        model_feedback=json.dumps(exc.details, ensure_ascii=False), data={"policy_failure": exc.details})
                except Exception as exc:
                    result = BrokerExecutionResult(
                        status="execution_unknown",
                        reason="executor_dispatch_failed",
                        model_feedback="桌面动作的执行结果暂时无法确认，请不要声称动作已完成。",
                        data={"diagnostic": _dispatch_diagnostic(exc, executor="desktop_satellite")},
                    )
        with self._lock:
            # Screenshots may be several MB. Keep at most one private image for
            # replay rather than multiplying it by the ordinary 512-call ledger.
            if "imageBase64" in result.data:
                self._ledger = {key: entry for key, entry in self._ledger.items()
                                if entry[1] is None or "imageBase64" not in entry[1].data}
            retained = result
            if spec.capability_id in {"computer_use", "browser_page_personal"}:
                data = dict(result.data)
                data["screenshots"] = [{k:v for k,v in shot.items() if k != "imageBase64"}
                                       for shot in data.get("screenshots", []) if isinstance(shot, dict)]
                retained = replace(result, data=data)
            self._ledger[ledger_key] = (request_fingerprint, retained)
        return result


def _broker_request_fingerprint(value: Mapping[str, Any]) -> str:
    payload = json.dumps(
        dict(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
