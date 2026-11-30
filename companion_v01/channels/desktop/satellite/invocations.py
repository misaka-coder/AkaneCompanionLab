"""Dispatch desktop tool calls and settle their real execution receipts."""
from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Callable, Mapping
from capcore import CapabilityToolSpec
from companion_v01.execution.broker.contracts import BrokerExecutionResult, ExecutionReceipt
from companion_v01.tools.definitions.browser import OPEN_BROWSER_TOOL_SPEC
from companion_v01.tools.definitions.desktop import desktop_satellite_spec
from companion_v01.agent.controls.cancellation import current_cancellation_check
from .models import SATELLITE_PROTOCOL_VERSION, _PendingInvocation, _SatelliteConnection


class DesktopSatelliteInvocationsMixin:
    def resolve_receipt(self, spec: CapabilityToolSpec) -> ExecutionReceipt | None:
        with self._lock:
            connection = self._active_connection_locked(spec)
            if connection is None:
                return None
            return ExecutionReceipt(
                instance_id=self.instance_id,
                tool_id=spec.capability_id,
                offer_id=connection.offer_id,
                lease_epoch=connection.lease_epoch,
                offer_expires_at=connection.expires_at,
                spec_version=spec.spec_version,
                schema_version=spec.schema_version,
                schema_hash=spec.schema_hash,
            )

    def refresh_receipt(self, spec: CapabilityToolSpec, receipt: ExecutionReceipt) -> ExecutionReceipt | None:
        """Renew time on the same live offer, never bind a frozen call to a new device."""
        with self._lock:
            current = self.resolve_receipt(spec)
            if current is None or replace(current, offer_expires_at=receipt.offer_expires_at) != receipt:
                return None
            return current

    def validate_receipt(self, spec: CapabilityToolSpec, receipt: ExecutionReceipt) -> str:
        with self._lock:
            connection = self._active_connection_locked(spec)
            if connection is None:
                return "executor_unavailable"
            if receipt.instance_id != self.instance_id or receipt.tool_id != spec.capability_id:
                return "receipt_instance_mismatch"
            if receipt.offer_id != connection.offer_id or receipt.lease_epoch != connection.lease_epoch:
                return "receipt_lease_mismatch"
            if receipt.offer_expires_at <= float(self._clock()):
                return "offer_expired"
            if (
                receipt.spec_version != spec.spec_version
                or receipt.schema_version != spec.schema_version
                or receipt.schema_hash != spec.schema_hash
            ):
                return "receipt_schema_mismatch"
        return ""

    def dispatch(
        self,
        *,
        spec: CapabilityToolSpec,
        receipt: ExecutionReceipt,
        invocation_id: str,
        arguments: Mapping[str, Any],
        timeout_seconds: float,
    ) -> BrokerExecutionResult:
        cancelled = current_cancellation_check()
        reason = self._cancellation_reason(cancelled)
        if reason:
            return BrokerExecutionResult(status="unavailable_before_dispatch", reason=reason)
        reason = self.validate_receipt(spec, receipt)
        if reason:
            return BrokerExecutionResult(status="unavailable_before_dispatch", reason=reason)
        with self._lock:
            connection = self._active_connection_locked(spec)
            if connection is None:
                return BrokerExecutionResult(status="unavailable_before_dispatch", reason="executor_unavailable")
            pending = _PendingInvocation(
                connection_id=connection.connection_id,
                lease_epoch=connection.lease_epoch,
                offer_id=connection.offer_id,
                tool_id=spec.capability_id,
                cancelled=cancelled,
            )
            self._pending[invocation_id] = pending
            payload = {
                "type": "invoke",
                "protocol_version": SATELLITE_PROTOCOL_VERSION,
                "instance_id": self.instance_id,
                "lease_epoch": receipt.lease_epoch,
                "offer_id": receipt.offer_id,
                "invocation_id": invocation_id,
                "tool_id": spec.capability_id,
                "spec_version": spec.spec_version,
                "schema_version": spec.schema_version,
                "schema_hash": spec.schema_hash,
                "arguments": dict(arguments),
            }
            if spec.capability_id in {"computer_use", "browser_page_personal"}:
                from companion_v01.execution.desktop.context import dispatch_scope, dispatch_control
                payload["control_scope"] = dispatch_scope.get()
                payload["control_dispatch"] = dict(dispatch_control.get() or {})
            queued = self._queue_message_locked(connection, payload)
            if not queued:
                self._pending.pop(invocation_id, None)
                return BrokerExecutionResult(status="unavailable_before_dispatch", reason="executor_queue_unavailable")
        if not pending.event.wait(max(1.0, min(30.0, float(timeout_seconds)))):
            with self._lock:
                current = self._pending.pop(invocation_id, None)
            if current is not None and current.result is not None:
                return current.result
            if pending.send_started or pending.acknowledged:
                return BrokerExecutionResult(
                    status="execution_unknown",
                    reason="executor_result_timeout" if pending.acknowledged else "executor_ack_timeout",
                    model_feedback="本地能力的执行结果暂时无法确认，请不要声称操作已经完成。",
                )
            return BrokerExecutionResult(
                status="unavailable_before_dispatch",
                reason="executor_ack_timeout",
                model_feedback="这次操作在发给桌面执行器前已超时，本地能力没有执行。",
            )
        with self._lock:
            self._pending.pop(invocation_id, None)
        return pending.result or BrokerExecutionResult(
            status="execution_unknown",
            reason="executor_result_missing",
            model_feedback="本地能力的执行结果暂时无法确认，请不要声称操作已经完成。",
        )

    @staticmethod
    def _cancellation_reason(check: Callable[[], bool] | None) -> str:
        if check is None:
            return ""
        try:
            return "turn_scope_revoked" if check() else ""
        except Exception:
            return "turn_scope_check_failed"

    @staticmethod
    def _success_feedback(tool_id: str) -> str:
        if tool_id == OPEN_BROWSER_TOOL_SPEC.capability_id:
            return "已在用户绑定的电脑上真实打开该公开网页；不要声称读取了页面内容。"
        spec = desktop_satellite_spec(tool_id)
        if spec is not None:
            return f"已从用户绑定电脑真实完成：{spec.display_name}。以下是执行器返回的实际结果。"
        return "已从用户绑定电脑真实完成这次本地能力调用。"

    @staticmethod
    def _failure_feedback(tool_id: str, *, rejected: bool) -> str:
        if tool_id == OPEN_BROWSER_TOOL_SPEC.capability_id:
            return (
                "用户的电脑拒绝了这次打开网页操作，请自然说明没有打开。"
                if rejected
                else "用户的电脑没有成功打开网页，请自然说明这次操作失败。"
            )
        spec = desktop_satellite_spec(tool_id)
        operation = spec.display_name if spec is not None else "本地能力调用"
        if rejected:
            return f"用户的电脑拒绝了这次{operation}，请如实说明没有执行。"
        return f"用户的电脑没有成功完成{operation}，请如实说明这次操作失败。"

    @staticmethod
    def _unknown_feedback(tool_id: str) -> str:
        spec = desktop_satellite_spec(tool_id)
        operation = spec.display_name if spec is not None else "本地能力调用"
        return (
            f"已向用户绑定电脑发送{operation}指令，但执行器没有确认到实际状态变化；"
            "请如实说明结果未确认，不要声称操作已经完成。"
        )

    @staticmethod
    def _safe_result_data(value: Any) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            return {}
        blocked = {"path", "absolutepath", "localpath", "token", "secret", "password", "authorization"}

        def safe_key(value: Any) -> bool:
            normalized = "".join(character for character in str(value).lower() if character.isalnum())
            return not any(normalized == item or normalized.endswith(item) for item in blocked)

        def clean_text(value: Any) -> str:
            text = str(value or "")[:1000]
            text = re.sub(r"(?i)\bbearer\s+[^\s]+", "Bearer [redacted]", text)
            text = re.sub(
                r"(?i)\b(api[_-]?key|password|secret|token|authorization)\s*[:=]\s*[^\s,;]+",
                r"\1=[redacted]",
                text,
            )
            text = re.sub(
                r"(?P<quote>[\"'])(?:[A-Za-z]:[\\/]|\\\\)[^\"'\r\n]+(?P=quote)",
                "[local_path]",
                text,
            )
            text = re.sub(r"(?<![\w/])(?:[A-Za-z]:[\\/]|\\\\)[^\r\n,;|<>]*", "[local_path]", text)
            text = re.sub(
                r"(?<![\w/])/(?:users|home|root|var|tmp|mnt|Volumes)/[^\r\n,;|<>\s]+",
                "[local_path]",
                text,
            )
            return text

        def clean(item: Any, depth: int = 0, field_name: str = "") -> Any:
            if depth > 4:
                return None
            if isinstance(item, Mapping):
                return {
                    str(key): clean(raw, depth + 1, str(key))
                    for key, raw in list(item.items())[:64]
                    if safe_key(key)
                }
            if isinstance(item, list):
                limit = 128 if field_name == "processes" else 32
                return [clean(raw, depth + 1) for raw in item[:limit]]
            if isinstance(item, (str, int, float, bool)) or item is None:
                return item if not isinstance(item, str) else clean_text(item)
            return clean_text(item)[:200]

        result = clean(value)
        return result if isinstance(result, dict) else {}

    @staticmethod
    def _safe_reason(value: Any) -> str:
        reason = str(value or "").strip().lower()
        if reason in {
            "invalid_url",
            "unsafe_url",
            "os_open_failed",
            "permission_denied",
            "instance_mismatch",
            "lease_mismatch",
            "schema_mismatch",
            "invalid_action",
            "result_serialization_failed",
            "media_control_failed",
            "media_state_not_confirmed",
            "unsupported_platform",
            "foreground_is_desktop_pet",
            "foreground_unavailable",
            "no_active_session",
            "control_failed",
            "read_failed",
            "join_failed",
            "process_enumeration_failed",
            "screen_dimensions_unavailable",
            "screen_capture_unavailable",
            "screen_capture_failed",
            "screen_encoding_failed",
            "screen_image_too_large",
            "permission_denied",
            "terminate_failed",
            "invalid_pid",
            "protected_process",
            "termination_unconfirmed",
            "volume_read_failed",
            "volume_set_failed",
            "invocation_id_tool_conflict",
            "unknown_tool",
        }:
            return reason
        return "executor_failed"

    def _handle_invocation_result(self, connection: _SatelliteConnection, message: dict[str, Any], message_type: str) -> None:
        invocation_id = str(message.get("invocation_id") or "").strip()
        if not invocation_id:
            return
        with self._lock:
            pending = self._pending.get(invocation_id)
            if pending is None:
                return
            if (
                pending.connection_id != connection.connection_id
                or str(message.get("instance_id") or "").strip() != self.instance_id
                or str(message.get("lease_epoch") or "").strip() != pending.lease_epoch
                or str(message.get("offer_id") or "").strip() != pending.offer_id
                or str(message.get("tool_id") or "").strip() != pending.tool_id
            ):
                return
            if message_type in {"accepted", "running"}:
                pending.acknowledged = True
                return
            if message_type != "result":
                return
            raw_status = str(message.get("status") or "failed").strip().lower()
            reason = self._safe_reason(message.get("reason"))
            tool_id = str(message.get("tool_id") or "").strip()
            data = self._safe_result_data(message.get("data"))
            if tool_id in {"computer_use", "browser_page_personal"}:
                from companion_v01.execution.desktop.media import sanitize_device_result
                data = sanitize_device_result(message.get("data"))
                raw_reason = str(message.get("reason") or "")
                if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", raw_reason):
                    reason = raw_reason
            # Image bytes are private transport material, consumed by the artifact
            # bridge before any model feedback or public event is constructed.
            if tool_id == "desktop_screenshot" and isinstance(message.get("data"), Mapping):
                encoded = message["data"].get("imageBase64")
                data.pop("imageBase64", None)
                if isinstance(encoded, str) and len(encoded) <= 12 * 1024 * 1024:
                    data["imageBase64"] = encoded
            if raw_status == "succeeded":
                pending.result = BrokerExecutionResult(
                    status="succeeded",
                    model_feedback=self._success_feedback(tool_id),
                    data=data,
                )
            elif raw_status == "execution_unknown":
                pending.result = BrokerExecutionResult(
                    status="execution_unknown",
                    reason=reason or "execution_unknown",
                    model_feedback=self._unknown_feedback(tool_id),
                    data=data,
                )
            elif raw_status == "rejected":
                pending.result = BrokerExecutionResult(
                    status="failed",
                    reason=reason or "executor_rejected",
                    model_feedback=self._failure_feedback(tool_id, rejected=True),
                    data=data,
                )
            else:
                pending.result = BrokerExecutionResult(
                    status="failed",
                    reason=reason or "executor_failed",
                    model_feedback=self._failure_feedback(tool_id, rejected=False),
                    data=data,
                )
            pending.event.set()
