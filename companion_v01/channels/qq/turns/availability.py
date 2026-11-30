"""Fail closed before proactive news spends model tokens for an offline QQ bot."""

from __future__ import annotations

import asyncio


_UNAVAILABLE_STATUSES = frozenset({
    "bridge_disabled", "account_identity_unknown", "account_offline",
    "account_status_unknown", "account_unhealthy", "invalid_url", "timeout",
    "unreachable", "auth_failed", "http_error", "redirect_rejected",
    "invalid_response", "onebot_error", "connection_error",
})


async def qq_delivery_unavailable_reason(qq_gateway) -> str:
    """Use the gateway's bounded, read-only OneBot login/status check.

    Backend/plugin liveness is not evidence of QQ connectivity. Unknown states
    and transport failures must not admit paid proactive work. Never include an
    exception or the gateway's free-form response in a persistent reason code.
    """
    try:
        result = await asyncio.to_thread(qq_gateway.self_check)
    except Exception:
        return "qq_delivery_check_failed"
    if not isinstance(result, dict):
        return "qq_delivery_status_unknown"
    if result.get("ok") is True and result.get("status") == "connected":
        return ""
    status = result.get("status")
    if isinstance(status, str) and status in _UNAVAILABLE_STATUSES:
        return "qq_delivery_" + status
    return "qq_delivery_status_unknown"
