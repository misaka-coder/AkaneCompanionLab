"""QQ text notification sending and notification-specific output policy."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from akane_plugin import NotificationIntent, NotificationResult

MAX_NOTIFICATION_TEXT_CHARS = 4000
_RECIPIENT_PATTERN = re.compile(r"^(group|user):(\d{1,20})$")


class QQTextNotificationPort:
    """Deliver text notifications to QQ groups or users via NapCatQQGateway.

    Construction does not touch the gateway.  Each send() call dispatches
    synchronously through the gateway on a thread-pool worker so the caller's
    asyncio event loop is not blocked.

    recipient_id format:
        "group:<group_id>"  — send_replies to a group (is_group=True)
        "user:<qq_number>"  — send_replies to a private user (is_group=False)

    Error paths always return a NotificationResult rather than raising so that
    a job's delivery loop can continue without catching exceptions.
    """

    def __init__(self, gateway: Any) -> None:
        if not callable(getattr(gateway, "send_replies", None)):
            raise TypeError("gateway_must_have_send_replies")
        self._gateway = gateway

    async def send(self, intent: NotificationIntent) -> NotificationResult:
        if intent.channel != "qq_text":
            return NotificationResult(ok=False, status="rejected", reason="unsupported_channel")

        match = _RECIPIENT_PATTERN.fullmatch(str(intent.recipient_id or "").strip())
        if match is None:
            return NotificationResult(ok=False, status="rejected", reason="invalid_recipient_id")

        recipient_type = match.group(1)
        recipient_num = int(match.group(2))
        if recipient_num <= 0:
            return NotificationResult(ok=False, status="rejected", reason="invalid_recipient_id")

        text = str(intent.text or "").strip()
        if not text:
            return NotificationResult(ok=False, status="rejected", reason="empty_text")
        # Bound text length before delivery
        text_truncated = len(text) > MAX_NOTIFICATION_TEXT_CHARS
        if text_truncated:
            text = text[:MAX_NOTIFICATION_TEXT_CHARS]

        try:
            context = _build_proactive_context(recipient_type, recipient_num)
            result = await asyncio.to_thread(self._gateway.send_replies, context, [text])
            ok = bool(result.get("ok", False)) if isinstance(result, dict) else False
            reason = str(result.get("reason") or "") if isinstance(result, dict) else ""
            if ok and text_truncated and not reason:
                reason = "text_truncated"
            return NotificationResult(
                ok=ok,
                status="delivered" if ok else "error",
                reason=reason,
            )
        except Exception:
            return NotificationResult(ok=False, status="error", reason="delivery_exception")


def _build_proactive_context(recipient_type: str, recipient_num: int) -> Any:
    """Return a minimal QQMessageContext for a proactive (not-reply) delivery.

    Only the fields used by send_reply / send_replies for routing are set.
    All other fields keep their defaults.
    """
    from companion_v01.channels.qq.context import QQMessageContext

    is_group = recipient_type == "group"
    return QQMessageContext(
        should_respond=True,
        reason="proactive_plugin_notification",
        should_record=False,
        is_group=is_group,
        target_id=recipient_num,
        user_id=0 if is_group else recipient_num,
        group_id=recipient_num if is_group else 0,
    )


_LEGACY_NON_DELIVERY_LABEL = re.compile(
    r"^(?:【\s*(?:暂(?:时)?|本次)?不(?:作为[^，。；\n】]{1,12})?(?:推送|发送|播报|通知)\s*】"
    r"|\[\s*(?:暂(?:时)?|本次)?不(?:作为[^，。；\n\]]{1,12})?(?:推送|发送|播报|通知)\s*\])"
)


def plugin_notification_text_suppression(frame: dict[str, Any], turn_payload: dict[str, Any]) -> str:
    if (
        turn_payload.get("turn_kind") != "plugin_event"
        or str(turn_payload.get("client_mode") or frame.get("client_mode") or "") != "qq_text"
        or turn_payload.get("plugin_text_delivery") != "single_message"
        or not isinstance(turn_payload.get("plugin_external_event"), dict)
        or not turn_payload["plugin_external_event"].get("event_type")
        or frame.get("_transient_final_failure")
    ):
        return ""
    speech = frame.get("speech")
    if not isinstance(speech, str):
        return ""
    text = speech.strip()
    prefix = str(turn_payload.get("plugin_text_prefix") or "").strip()
    if prefix and text.startswith(prefix):
        text = text[len(prefix) :].lstrip()
    return "legacy_notification_silence" if _LEGACY_NON_DELIVERY_LABEL.match(text) else ""


def apply_plugin_notification_output_policy(frame: dict[str, Any], turn_payload: dict[str, Any]) -> dict[str, Any]:
    reason = plugin_notification_text_suppression(frame, turn_payload)
    if reason:
        # A host suppression is NOT a model-authored empty response. Keep the
        # raw provider envelope untouched, and finalize without an assistant
        # message. The engine records a typed non-delivery receipt instead.
        frame["_notification_suppressed"] = reason
        frame["speech"] = ""
        frame["speech_segments"] = []
    return frame
