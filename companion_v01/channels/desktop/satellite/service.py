"""One shared desktop connection service with explicit transport owners."""
from __future__ import annotations

import threading
import time
from typing import Any
from .connections import DesktopSatelliteConnectionsMixin
from .invocations import DesktopSatelliteInvocationsMixin
from .frames import DesktopSatelliteFramesMixin
from .models import SATELLITE_LEASE_TTL_SECONDS, _SatelliteConnection, _PendingInvocation, _PendingAgentFrame
from .offers import BotScopedDesktopSatelliteOfferSource


class DesktopSatelliteService(
    DesktopSatelliteConnectionsMixin,
    DesktopSatelliteInvocationsMixin,
    DesktopSatelliteFramesMixin,
):
    """Own the sole lock, connections and pending receipts shared by Bot scopes."""

    def __init__(
        self,
        *,
        instance_id: str,
        token: str,
        clock=time.time,
        lease_ttl_seconds: int = SATELLITE_LEASE_TTL_SECONDS,
    ) -> None:
        self.instance_id = str(instance_id or "").strip()
        self._token = str(token or "").strip()
        self._clock = clock
        self._lease_ttl_seconds = max(5, min(120, int(lease_ttl_seconds)))
        self._lock = threading.RLock()
        self._connection: _SatelliteConnection | None = None
        self._ui_connection: _SatelliteConnection | None = None
        self._pending: dict[str, _PendingInvocation] = {}
        self._pending_agent_frames: dict[str, _PendingAgentFrame] = {}

    @property
    def enabled(self) -> bool:
        return bool(self._token)

    def for_bot(self, *, bot_id: str, memory_space_id: str) -> "BotScopedDesktopSatelliteOfferSource":
        return BotScopedDesktopSatelliteOfferSource(
            service=self,
            bot_id=bot_id,
            memory_space_id=memory_space_id,
        )

    def diagnostics(self) -> dict[str, Any]:
        now = float(self._clock())
        with self._lock:
            connection = self._connection
            active = connection is not None and connection.expires_at > now
            ui_connection = self._active_ui_connection_locked()
            return {
                "ok": True,
                "status": "online" if active else ("disabled" if not self.enabled else "offline"),
                "connected": active,
                "activeOfferCount": len(connection.tool_ids) if active and connection is not None else 0,
                "pendingInvocationCount": len(self._pending),
                "pendingAgentFrameCount": len(self._pending_agent_frames),
                "activeBotId": connection.bot_id if active and connection is not None else "",
                "desktopUiConnected": ui_connection is not None,
                "desktopUiBotId": ui_connection.bot_id if ui_connection is not None else "",
            }
