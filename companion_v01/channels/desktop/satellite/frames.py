"""Transport display frames and resolve the existing client acknowledgement."""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Mapping
from companion_v01.agent.controls.cancellation import current_cancellation_check, cancellation_requested
from .models import SATELLITE_PROTOCOL_VERSION, _SAFE_DEVICE_SCOPE_ID, _PendingAgentFrame, _SatelliteConnection


class DesktopSatelliteFramesMixin:
    async def deliver_agent_frame(
        self,
        frame: Mapping[str, Any],
        *,
        bot_id: str,
        timeout_seconds: float = 5.0,
    ) -> dict[str, Any]:
        """Queue one ordinary desktop reply frame on the active app session."""

        if not isinstance(frame, Mapping):
            return {"ok": False, "status": "failed", "reason": "agent_frame_invalid"}
        expected_bot_id = str(bot_id or "").strip()
        if _SAFE_DEVICE_SCOPE_ID.fullmatch(expected_bot_id) is None:
            return {"ok": False, "status": "failed", "reason": "desktop_bot_invalid"}
        if cancellation_requested():
            return {"ok": False, "status": "cancelled", "reason": "turn_scope_revoked"}
        delivery_id = f"agent_{uuid.uuid4().hex}"
        with self._lock:
            connection = self._active_ui_connection_locked()
            if connection is None:
                return {"ok": False, "status": "unavailable", "reason": "desktop_ui_unavailable"}
            if connection.bot_id != expected_bot_id:
                return {"ok": False, "status": "unavailable", "reason": "desktop_bot_unavailable"}
            pending = _PendingAgentFrame(
                connection_id=connection.connection_id,
                lease_epoch=connection.lease_epoch,
                cancelled=current_cancellation_check(),
            )
            self._pending_agent_frames[delivery_id] = pending
            queued = self._queue_message_locked(
                connection,
                {
                    "type": "agent_event_frame",
                    "protocol_version": SATELLITE_PROTOCOL_VERSION,
                    "instance_id": self.instance_id,
                    "lease_epoch": connection.lease_epoch,
                    "delivery_id": delivery_id,
                    "payload": dict(frame),
                },
            )
            if not queued:
                self._pending_agent_frames.pop(delivery_id, None)
                return {"ok": False, "status": "unavailable", "reason": "desktop_queue_unavailable"}
        try:
            result = await asyncio.wait_for(
                asyncio.wrap_future(pending.result),
                timeout=max(1.0, min(15.0, float(timeout_seconds))),
            )
        except TimeoutError:
            return {"ok": False, "status": "unavailable", "reason": "desktop_delivery_ack_timeout"}
        finally:
            with self._lock:
                self._pending_agent_frames.pop(delivery_id, None)
        return result

    def _handle_agent_frame_result(self, connection: _SatelliteConnection, message: dict[str, Any]) -> None:
        delivery_id = str(message.get("delivery_id") or "").strip()
        with self._lock:
            pending_frame = self._pending_agent_frames.get(delivery_id)
            if (
                pending_frame is None
                or pending_frame.connection_id != connection.connection_id
                or str(message.get("instance_id") or "").strip() != self.instance_id
                or str(message.get("lease_epoch") or "").strip() != pending_frame.lease_epoch
                or pending_frame.result.done()
            ):
                return
            status = str(message.get("status") or "failed").strip().lower()
            reason = str(message.get("reason") or "").strip().lower()
            if status == "queued":
                pending_frame.result.set_result({"ok": True, "status": "queued", "reason": ""})
            else:
                pending_frame.result.set_result(
                    {"ok": False, "status": "failed", "reason": reason or "desktop_event_rejected"}
                )
        return
