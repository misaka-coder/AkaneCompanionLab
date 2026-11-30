"""Register, lease and transport the existing desktop connections."""
from __future__ import annotations

import asyncio
import concurrent.futures
import hmac
import uuid
from typing import Any, Mapping
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect
from capcore import CapabilityToolSpec
from companion_v01.execution.broker.contracts import BrokerExecutionResult
from companion_v01.tools.definitions.browser import OPEN_BROWSER_TOOL_SPEC
from companion_v01.tools.definitions.desktop import desktop_satellite_spec
from .models import (SATELLITE_PROTOCOL_VERSION, SATELLITE_HEARTBEAT_SECONDS,
                     SATELLITE_REGISTER_TIMEOUT_SECONDS, _SAFE_DEVICE_SCOPE_ID, _SatelliteConnection)


class DesktopSatelliteConnectionsMixin:
    async def handle_websocket(self, websocket: WebSocket, *, presentation_only: bool = False) -> None:
        if not self._authorize_headers(websocket.headers):
            await websocket.close(code=4401, reason="satellite_auth_required")
            return
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "hello",
                "protocol_version": SATELLITE_PROTOCOL_VERSION,
                "instance_id": self.instance_id,
                "heartbeat_seconds": SATELLITE_HEARTBEAT_SECONDS,
                "lease_ttl_seconds": self._lease_ttl_seconds,
            }
        )
        try:
            registration = await asyncio.wait_for(
                websocket.receive_json(),
                timeout=SATELLITE_REGISTER_TIMEOUT_SECONDS,
            )
        except (TimeoutError, WebSocketDisconnect, ValueError):
            await websocket.close(code=4408, reason="satellite_registration_required")
            return
        registration_result = self._validate_registration(registration, presentation_only=presentation_only)
        if registration_result is None:
            await websocket.close(code=4403, reason="satellite_registration_rejected")
            return
        supported, bot_id = registration_result

        now = float(self._clock())
        connection = _SatelliteConnection(
            connection_id=f"satconn_{uuid.uuid4().hex}",
            lease_epoch=f"lease_{uuid.uuid4().hex}",
            offer_id=f"offer_{uuid.uuid4().hex}",
            loop=asyncio.get_running_loop(),
            outbound=asyncio.Queue(maxsize=64),
            expires_at=now + self._lease_ttl_seconds,
            connected_at=now,
            bot_id=bot_id,
            tool_ids=frozenset(supported),
            desktop_ui=registration.get("desktop_ui", True) is True,
            presentation_only=presentation_only,
        )
        if not self._install_connection(connection):
            await websocket.close(code=4429, reason="satellite_already_connected")
            return
        await websocket.send_json(
            {
                "type": "registered",
                "protocol_version": SATELLITE_PROTOCOL_VERSION,
                "instance_id": self.instance_id,
                "bot_id": connection.bot_id,
                "lease_epoch": connection.lease_epoch,
                "offer_ids": {tool_id: connection.offer_id for tool_id in sorted(connection.tool_ids)},
                "expires_at": connection.expires_at,
            }
        )
        sender = asyncio.create_task(self._send_loop(websocket, connection))
        try:
            while True:
                message = await websocket.receive_json()
                await self._handle_client_message(connection, message)
        except (WebSocketDisconnect, ValueError, RuntimeError):
            pass
        finally:
            sender.cancel()
            self._remove_connection(connection.connection_id)
            await asyncio.gather(sender, return_exceptions=True)

    async def _send_loop(self, websocket: WebSocket, connection: _SatelliteConnection) -> None:
        while True:
            payload = await connection.outbound.get()
            if payload.get("type") == "invoke":
                invocation_id = str(payload.get("invocation_id") or "")
                with self._lock:
                    invocation = self._pending.get(invocation_id)
                if invocation is None:
                    continue
                reason = self._cancellation_reason(invocation.cancelled)
                with self._lock:
                    # The dispatch owner may time out while the scope check runs.
                    if (self._pending.get(invocation_id) is not invocation
                            or invocation.result is not None or invocation.send_started
                            or invocation.connection_id != connection.connection_id):
                        continue
                    if not reason and (self._connection is not connection
                                       or connection.expires_at <= float(self._clock())):
                        reason = "executor_unavailable"
                    if reason:
                        invocation.result = BrokerExecutionResult(
                            status="unavailable_before_dispatch", reason=reason)
                        invocation.event.set()
                        continue
                    # Once sending starts, no ack cannot prove no execution.
                    invocation.send_started = True
            if payload.get("type") == "agent_event_frame":
                delivery_id = str(payload.get("delivery_id") or "")
                with self._lock:
                    pending = self._pending_agent_frames.get(delivery_id)
                if pending is None:
                    continue
                reason = self._cancellation_reason(pending.cancelled)
                with self._lock:
                    if (self._pending_agent_frames.get(delivery_id) is not pending
                            or pending.result.done() or pending.connection_id != connection.connection_id):
                        continue
                    if not reason and (self._current_connection_locked(connection) is not connection
                                       or connection.expires_at <= float(self._clock())):
                        reason = "desktop_client_unavailable"
                if reason:
                    try:
                        pending.result.set_result({"ok": False, "status": "cancelled", "reason": reason})
                    except concurrent.futures.InvalidStateError:
                        # Delivery timed out/cancelled on its owning loop
                        # while the scope check ran; it has no live receipt.
                        pass
                    continue
            await websocket.send_json(payload)

    def _validate_registration(self, value: Any, *, presentation_only: bool = False) -> tuple[set[str], str] | None:
        if not isinstance(value, dict) or str(value.get("type") or "") != "register":
            return None
        if int(value.get("protocol_version") or 0) != SATELLITE_PROTOCOL_VERSION:
            return None
        if str(value.get("instance_id") or "").strip() != self.instance_id:
            return None
        bot_id = str(value.get("bot_id") or "").strip()
        if _SAFE_DEVICE_SCOPE_ID.fullmatch(bot_id) is None:
            return None
        raw_offers = value.get("offers")
        if not isinstance(raw_offers, list):
            return None
        if presentation_only:
            # A presentation connection never contributes execution offers.
            return (set(), bot_id) if value.get("desktop_ui") is True and not raw_offers else None
        supported: set[str] = set()
        for raw in raw_offers[:16]:
            if not isinstance(raw, dict):
                continue
            tool_id = str(raw.get("tool_id") or "").strip()
            spec = (
                OPEN_BROWSER_TOOL_SPEC
                if tool_id == OPEN_BROWSER_TOOL_SPEC.capability_id
                else desktop_satellite_spec(tool_id)
            )
            if spec is None:
                continue
            if (
                str(raw.get("spec_version") or "").strip() == spec.spec_version
                and int(raw.get("schema_version") or 0) == spec.schema_version
                and str(raw.get("schema_hash") or "").strip().lower() == spec.schema_hash
            ):
                supported.add(spec.capability_id)
        return (supported, bot_id) if supported else None

    def _install_connection(self, connection: _SatelliteConnection) -> bool:
        now = float(self._clock())
        with self._lock:
            current = self._current_connection_locked(connection)
            if current is not None and current.expires_at > now:
                return False
            if connection.presentation_only:
                self._ui_connection = connection
            else:
                self._connection = connection
        return True

    def _remove_connection(self, connection_id: str) -> None:
        with self._lock:
            current = self._connection
            if current is not None and current.connection_id == connection_id:
                self._connection = None
            if self._ui_connection is not None and self._ui_connection.connection_id == connection_id:
                self._ui_connection = None
            for pending in self._pending.values():
                if pending.connection_id == connection_id and pending.result is None:
                    if pending.send_started or pending.acknowledged:
                        pending.result = BrokerExecutionResult(
                            status="execution_unknown",
                            reason=("executor_disconnected_after_accept" if pending.acknowledged
                                    else "executor_disconnected_after_dispatch"),
                            model_feedback="桌面执行器在操作过程中断开，结果无法确认；请不要声称本地操作已经完成。",
                        )
                    else:
                        pending.result = BrokerExecutionResult(
                            status="unavailable_before_dispatch",
                            reason="executor_disconnected_before_accept",
                            model_feedback="桌面执行器在接受操作前断开，这次没有执行本地能力。",
                        )
                    pending.event.set()
            for pending in self._pending_agent_frames.values():
                if pending.connection_id == connection_id and not pending.result.done():
                    pending.result.set_result(
                        {"ok": False, "status": "unavailable", "reason": "desktop_client_disconnected"}
                    )

    def _active_connection_locked(self, spec: CapabilityToolSpec) -> _SatelliteConnection | None:
        connection = self._active_connection_any_locked()
        if connection is None:
            return None
        if spec.capability_id not in connection.tool_ids:
            return None
        return connection

    def _active_connection_any_locked(self) -> _SatelliteConnection | None:
        connection = self._connection
        if connection is None or connection.expires_at <= float(self._clock()):
            return None
        return connection

    def _current_connection_locked(self, connection: _SatelliteConnection) -> _SatelliteConnection | None:
        return self._ui_connection if connection.presentation_only else self._connection

    def _active_ui_connection_locked(self) -> _SatelliteConnection | None:
        ui = self._ui_connection
        if ui is not None and ui.expires_at > float(self._clock()):
            return ui
        connection = self._active_connection_any_locked()
        return connection if connection is not None and connection.desktop_ui else None

    def _queue_message_locked(self, connection: _SatelliteConnection, payload: dict[str, Any]) -> bool:
        invocation_id = str(payload.get("invocation_id") or "").strip()
        delivery_id = str(payload.get("delivery_id") or "").strip()

        def enqueue() -> None:
            try:
                connection.outbound.put_nowait(payload)
            except asyncio.QueueFull:
                with self._lock:
                    pending = self._pending.get(invocation_id)
                    if pending is not None and pending.result is None:
                        pending.result = BrokerExecutionResult(
                            status="unavailable_before_dispatch",
                            reason="executor_queue_unavailable",
                            model_feedback="桌面执行器当前无法接受新操作，这次没有执行本地能力。",
                        )
                        pending.event.set()
                    pending_frame = self._pending_agent_frames.get(delivery_id)
                    if pending_frame is not None and not pending_frame.result.done():
                        pending_frame.result.set_result(
                            {"ok": False, "status": "unavailable", "reason": "desktop_queue_unavailable"}
                        )

        try:
            connection.loop.call_soon_threadsafe(enqueue)
        except RuntimeError:
            return False
        return True

    def _authorize_headers(self, headers: Mapping[str, Any]) -> bool:
        if not self.enabled:
            return False
        authorization = str(headers.get("authorization") or "").strip()
        scheme, separator, supplied = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer":
            supplied = str(headers.get("x-akane-satellite-token") or "").strip()
        return bool(supplied) and hmac.compare_digest(supplied, self._token)

    async def _handle_client_message(self, connection: _SatelliteConnection, message: Any) -> None:
        if not isinstance(message, dict):
            return
        message_type = str(message.get("type") or "").strip()
        if message_type == "heartbeat":
            await self._handle_heartbeat(connection, message)
            return
        if message_type == "agent_event_result":
            self._handle_agent_frame_result(connection, message)
            return
        self._handle_invocation_result(connection, message, message_type)

    async def _handle_heartbeat(self, connection: _SatelliteConnection, message: dict[str, Any]) -> None:
        if str(message.get("lease_epoch") or "").strip() != connection.lease_epoch:
            return
        with self._lock:
            current = self._current_connection_locked(connection)
            if current is not None and current.connection_id == connection.connection_id:
                current.expires_at = float(self._clock()) + self._lease_ttl_seconds
                expires_at = current.expires_at
            else:
                return
        await connection.outbound.put(
            {
                "type": "heartbeat_ack",
                "lease_epoch": connection.lease_epoch,
                "expires_at": expires_at,
            }
        )
        return
