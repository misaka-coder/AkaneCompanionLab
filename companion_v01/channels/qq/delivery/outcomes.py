"""QQ delivery facts shared by turn settlement, emotion, attention and logging.

A batch's count is attempts, not successful sends. Planned text and artifact
markers are never evidence. Aggregate success is deliberately separate from
whether any real content reached the transport.
"""
from __future__ import annotations

from typing import Any

from .artifacts import _qq_has_visible_action_receipt


_NON_DELIVERED_STATUSES = frozenset({
    "skipped", "queued", "suppressed", "stopped", "pending", "unknown",
    "execution_unknown", "failed", "invalid", "unavailable",
})


def retryable_send(receipt: dict[str, Any] | None) -> bool:
    """An absent or explicitly failed attempt may run; an uncertain one may not."""
    if not receipt:
        return True
    return not receipt.get("ok") and str(receipt.get("status") or "") not in {
        "unknown", "execution_unknown", "queued", "pending", "processing", "partial",
    }


def successful_send_count(receipt: dict[str, Any] | None) -> int:
    """Count successful transport leaves, including partial file/voice batches."""
    if not receipt:
        return 0
    if "results" in receipt:
        return sum(successful_send_count(item) for item in receipt["results"])
    # Generated audio delivered as both a file and voice has two real receipts.
    if "voice_result" in receipt or "file_result" in receipt:
        return sum(successful_send_count(receipt.get(key)) for key in ("voice_result", "file_result"))
    if str(receipt.get("status") or "") in _NON_DELIVERED_STATUSES:
        return 0
    if not receipt.get("ok"):
        return 0
    return int(receipt.get("count", 1))


def delivered_text_messages(messages: list[str], receipt: dict[str, Any]) -> list[str]:
    """send_replies returns one ordered result per attempted message."""
    return [text for text, result in zip(messages, receipt.get("results", []))
            if successful_send_count(result)]


def summarize_qq_delivery(turn_result: dict[str, Any]) -> dict[str, Any]:
    """Summarize real primary delivery and host notices without reinterpreting intent.

    text_result includes immediate stream receipts after settlement; its results
    must not also be counted from the aggregate send_result.results. Accessory
    emotion/stickers do not make an otherwise absent model reply delivered.
    """
    send = turn_result.get("send_result") or {}
    files = turn_result.get("file_send_result") or {}
    text_count = successful_send_count(send.get("text_result"))
    voice_count = successful_send_count(send.get("voice_result"))
    file_count = successful_send_count(files)
    notices = [turn_result.get(key) or {} for key in (
        "final_failure_notice_result", "final_reply_fallback_result", "file_delivery_feedback_result",
    )]
    notice_count = sum(successful_send_count(receipt) for receipt in notices)
    action = bool(turn_result.get("visible_action_delivered")) or _qq_has_visible_action_receipt(
        (turn_result.get("frame") or {}).get("tool_events")
    )
    reply_delivered = bool(text_count or voice_count or file_count or action)
    any_delivered = reply_delivered or bool(notice_count)
    all_succeeded = bool(send.get("ok", True)) and bool(files.get("ok", True)) and all(
        receipt.get("ok", True) for receipt in notices
    )
    return {
        "text_sent_count": text_count, "voice_sent_count": voice_count,
        "file_sent_count": file_count, "notice_sent_count": notice_count,
        "action_delivered": action, "reply_delivered": reply_delivered,
        "any_delivered": any_delivered, "all_succeeded": all_succeeded,
        "partial_delivery": any_delivered and not all_succeeded,
        "status": "partial" if any_delivered and not all_succeeded else
                  "complete" if any_delivered else "none" if all_succeeded else "failed",
    }
