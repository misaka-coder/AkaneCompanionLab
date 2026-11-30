"""Bind desktop conversation and delivery callbacks to existing Bot services."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from .auth import DesktopConversationAuth


@dataclass(frozen=True)
class DesktopChannelBindings:
    auth: DesktopConversationAuth
    deliver: Callable[..., Any] | None
    available: Callable[[], bool] | None


def bind_desktop_channel(*, runtime: Any, route_prefix: str) -> DesktopChannelBindings:
    """Use the shared satellite service and pin delivery to this Bot."""
    desktop_auth = DesktopConversationAuth(runtime.admin_write_auth, route_prefix=route_prefix)

    satellite_service = getattr(runtime, "desktop_satellite_service", None)

    desktop_delivery = (
        (
            lambda frame, service=satellite_service, bot_id=runtime.bot_id: service.deliver_agent_frame(
                frame,
                bot_id=bot_id,
            )
        )
        if satellite_service is not None
        and callable(getattr(satellite_service, "deliver_agent_frame", None))
        else None
    )

    def desktop_agent_event_available() -> bool:
        snapshot = satellite_service.diagnostics()
        return (
            bool(snapshot.get("desktopUiConnected"))
            and str(snapshot.get("desktopUiBotId") or snapshot.get("activeBotId") or "") == runtime.bot_id
        )

    return DesktopChannelBindings(
        auth=desktop_auth,
        deliver=desktop_delivery,
        available=desktop_agent_event_available if desktop_delivery is not None else None,
    )
