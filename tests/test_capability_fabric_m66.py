from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from companion_v01.tools.definitions.browser import OPEN_BROWSER_TOOL_SPEC
from companion_v01.execution.broker.contracts import BrokerExecutionResult
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.exposure.models import CapabilitySnapshot
from companion_v01.channels.protocol import ClientMode
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.channels.desktop.satellite.service import DesktopSatelliteService
from companion_v01.tools.definitions.desktop import DESKTOP_SATELLITE_TOOL_SPECS
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.capabilities.catalog.tools import _build_backend_tool_entries
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs
from companion_v01.routes.satellite import build_satellite_router
from companion_v01.configuration.catalog import MANAGED_DEPLOYMENT, get_spec
from companion_v01.tools.protocol.invocation import (
    NATIVE_OPENAI,
    NATIVE_TOOL_CALLS_FIELD,
    TOOL_EXECUTION_RECEIPT_FIELD,
    TOOL_EXECUTION_RECEIPTS_FIELD,
    TOOL_INVOCATION_ID_FIELD,
    TOOL_SOURCE_FIELD,
)
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.protocol.parsing import normalize_tool_invocation
from companion_v01.tools.execution.preparation import validate_tool_invocation
from companion_v01.tools.handlers.web_browser import OpenBrowserToolHandler
from companion_v01.tools.scheduling.parameters import scheduled_tool_spec


ROOT = Path(__file__).resolve().parents[1]


class MutableClock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def _registration(instance_id: str, *, schema_hash: str | None = None) -> dict[str, object]:
    return {
        "type": "register",
        "protocol_version": 1,
        "instance_id": instance_id,
        "bot_id": instance_id,
        "offers": [
            {
                "tool_id": OPEN_BROWSER_TOOL_SPEC.capability_id,
                "spec_version": OPEN_BROWSER_TOOL_SPEC.spec_version,
                "schema_version": OPEN_BROWSER_TOOL_SPEC.schema_version,
                "schema_hash": schema_hash or OPEN_BROWSER_TOOL_SPEC.schema_hash,
            }
        ],
    }


def _execution_message(
    message_type: str,
    registered: dict[str, object],
    invocation_id: str,
    *,
    status: str = "",
) -> dict[str, object]:
    offer_ids = registered["offer_ids"]
    assert isinstance(offer_ids, dict)
    payload: dict[str, object] = {
        "type": message_type,
        "protocol_version": 1,
        "instance_id": registered["instance_id"],
        "lease_epoch": registered["lease_epoch"],
        "offer_id": offer_ids[OPEN_BROWSER_TOOL_SPEC.capability_id],
        "invocation_id": invocation_id,
        "tool_id": OPEN_BROWSER_TOOL_SPEC.capability_id,
    }
    if status:
        payload["status"] = status
    return payload


class CapabilityFabricM66Tests(unittest.TestCase):
    def test_music_search_waits_for_device_browser_result_and_preserves_failure(self) -> None:
        from companion_v01.tools.protocol.invocation import ToolInvocation
        from companion_v01.tools.results.envelopes import server_local_broker_result
        from companion_v01.tools.handlers.web_browser import OpenMusicSearchToolHandler
        from companion_v01.tools.contracts import ToolExecutionContext

        service = DesktopSatelliteService(instance_id="instance-a", token="test-device")
        broker = ExecutorBroker(service)
        handler = OpenMusicSearchToolHandler(offer_source=service, executor_broker=broker)
        call = handler.normalize_call({"type": "open_music_search", "title": "搁浅", "artist": "周杰伦", "platform": "netease_music"})
        with TestClient(self._app(service)) as client:
            with client.websocket_connect("/capabilities/satellite/ws", headers={"Authorization": "Bearer test-device"}) as websocket:
                websocket.receive_json()
                websocket.send_json(_registration("instance-a"))
                registered = websocket.receive_json()
                for terminal in ("succeeded", "failed"):
                    invocation_id = f"music-{terminal}"
                    context = ToolExecutionContext(profile_user_id="owner", session_id="music-session", now_ts=1,
                                                   visual_payload={}, client_mode="desktop_pet", invocation_id=invocation_id)
                    results = []
                    def execute():
                        results.append(broker.execute_server_local(
                            tool_id="open_music_search", invocation_id=invocation_id,
                            ledger_scope="owner\x1fmusic-session", request_data={"arguments": call},
                            dispatch=lambda: handler.execute(call=call, context=context),
                        ))
                    worker = threading.Thread(target=execute, daemon=True)
                    worker.start()
                    message = websocket.receive_json()
                    child_id = f"{invocation_id}:music_search_browser"
                    self.assertEqual(message["tool_id"], "open_browser")
                    self.assertEqual(message["invocation_id"], child_id)
                    self.assertIn("music.163.com/#/search/m/", message["arguments"]["url"])
                    websocket.send_json(_execution_message("accepted", registered, child_id))
                    self.assertTrue(worker.is_alive())
                    self.assertEqual(results, [])
                    completion = _execution_message("result", registered, child_id, status=terminal)
                    if terminal == "failed":
                        completion["reason"] = "os_open_failed"
                    websocket.send_json(completion)
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(results[0].status, "succeeded")
                    result, envelope = server_local_broker_result(
                        invocation=ToolInvocation("open_music_search", {"title": "搁浅"}, id=invocation_id),
                        broker_result=results[0],
                    )
                    self.assertEqual(result.state_updates["music_request_status"], terminal)
                    self.assertEqual(envelope.status, "ok" if terminal == "succeeded" else "error")
                    self.assertFalse(any(event["type"] == "browser_open_requested" for event in result.stream_events))
                    if terminal == "failed":
                        self.assertEqual(result.state_updates["capability_execution"]["reason"], "os_open_failed")

    def _app(self, service: DesktopSatelliteService) -> FastAPI:
        app = FastAPI()
        app.include_router(
            build_satellite_router(
                satellite_service=service,
                admin_auth=AdminWriteAuth.local_compatibility(),
            )
        )
        return app

    def test_satellite_rejects_bad_token_instance_and_schema(self) -> None:
        service = DesktopSatelliteService(instance_id="instance-a", token="device-secret")
        with TestClient(self._app(service)) as client:
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect(
                    "/capabilities/satellite/ws",
                    headers={"Authorization": "Bearer wrong-secret"},
                ):
                    pass

            with client.websocket_connect(
                "/capabilities/satellite/ws",
                headers={"Authorization": "Bearer device-secret"},
            ) as websocket:
                websocket.receive_json()
                websocket.send_json(_registration("instance-b"))
                with self.assertRaises(WebSocketDisconnect) as mismatch:
                    websocket.receive_json()
                self.assertEqual(mismatch.exception.code, 4403)

            with client.websocket_connect(
                "/capabilities/satellite/ws",
                headers={"Authorization": "Bearer device-secret"},
            ) as websocket:
                websocket.receive_json()
                websocket.send_json(_registration("instance-a", schema_hash="sha256:wrong"))
                with self.assertRaises(WebSocketDisconnect) as mismatch:
                    websocket.receive_json()
                self.assertEqual(mismatch.exception.code, 4403)

        self.assertEqual(service.diagnostics()["status"], "offline")
        self.assertNotIn("device-secret", str(service.diagnostics()))

    def test_satellite_diagnostics_require_admin_auth_without_secret_leak(self) -> None:
        service = DesktopSatelliteService(instance_id="instance-a", token="device-secret")
        app = FastAPI()
        app.include_router(
            build_satellite_router(
                satellite_service=service,
                admin_auth=AdminWriteAuth(
                    token="admin-secret",
                    require_token=True,
                    allow_loopback_without_token=False,
                ),
            )
        )
        with TestClient(app) as client:
            denied = client.get("/capabilities/satellite/status")
            allowed = client.get(
                "/capabilities/satellite/status",
                headers={"Authorization": "Bearer admin-secret"},
            )
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["reason"], "admin_auth_required")
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json()["status"], "offline")
        serialized = str(allowed.json())
        self.assertNotIn("device-secret", serialized)
        self.assertNotIn("admin-secret", serialized)

    def test_offer_controls_desktop_and_qq_schema_and_frozen_receipt(self) -> None:
        clock = MutableClock()
        service = DesktopSatelliteService(
            instance_id="instance-a",
            token="device-secret",
            clock=clock,
        )
        registry = CapabilityRegistry(offer_source=service)
        browser_handler = OpenBrowserToolHandler(offer_source=service)
        def browser_status():
            return _build_backend_tool_entries({"open_browser": browser_handler})[0]
        self.assertEqual(browser_status()["status"], "unavailable")
        offline = registry.select(
            CapabilitySnapshot(client_mode=ClientMode.DESKTOP_PET),
            intent_text="请用浏览器打开这个网页 https://example.com",
        )
        self.assertNotIn("open_browser", offline.tool_names)
        stable_offer_schema = {"open_browser", *(spec.capability_id for spec in DESKTOP_SATELLITE_TOOL_SPECS)}
        self.assertTrue(stable_offer_schema.issubset(offline.schema_tool_names))
        self.assertEqual({spec.capability_id for spec in offline.tool_specs}, stable_offer_schema)
        self.assertEqual(offline.disclosures[-1].state, "unavailable")

        with TestClient(self._app(service)) as client:
            with client.websocket_connect(
                "/capabilities/satellite/ws",
                headers={"Authorization": "Bearer device-secret"},
            ) as websocket:
                hello = websocket.receive_json()
                self.assertEqual(hello["instance_id"], "instance-a")
                websocket.send_json(_registration("instance-a"))
                websocket.receive_json()

                self.assertEqual(browser_status()["status"], "ready")

                for mode in (ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT):
                    selection = registry.select(CapabilitySnapshot(client_mode=mode))
                    self.assertIn("open_browser", selection.tool_names)
                    self.assertTrue(stable_offer_schema.issubset(selection.schema_tool_names))
                    self.assertEqual({spec.capability_id for spec in selection.tool_specs}, stable_offer_schema)
                    self.assertEqual(
                        selection.execution_receipts["open_browser"]["instance_id"],
                        "instance-a",
                    )

                selection = registry.select(CapabilitySnapshot(client_mode=ClientMode.DESKTOP_PET))
                raw_call = {
                    "type": "open_browser",
                    "url": "https://example.com/docs",
                    # fd2604c5 removed the legacy JSON channel; only native
                    # carriers minted by the extraction boundary reach parsing.
                    TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                    TOOL_INVOCATION_ID_FIELD: "call_offer",
                    TOOL_EXECUTION_RECEIPT_FIELD: selection.execution_receipts["open_browser"],
                }
                engine = SimpleNamespace(tool_handlers={"open_browser": OpenBrowserToolHandler()})
                invocation = normalize_tool_invocation(engine, raw_call)
                self.assertIsNotNone(invocation)
                assert invocation is not None
                self.assertEqual(
                    invocation.execution_receipt["offer_id"], selection.execution_receipts["open_browser"]["offer_id"]
                )
                self.assertTrue(validate_tool_invocation(engine, invocation).ok)

                native = build_openai_native_tool_specs(
                    {"open_browser": OpenBrowserToolHandler()},
                    allowed_tool_names={"open_browser"},
                )
                # 0478154e appends the derived return contract to the native
                # description, so only the authoritative prose must match.
                native_description = native[0]["function"]["description"]
                self.assertTrue(native_description.startswith(OPEN_BROWSER_TOOL_SPEC.description))
                self.assertIn("Return contract (TypeScript", native_description)
                self.assertEqual(
                    native[0]["function"]["parameters"],
                    scheduled_tool_spec(OPEN_BROWSER_TOOL_SPEC).input_schema,
                )

        clock.value += 31
        self.assertEqual(browser_status()["status"], "unavailable")
        self.assertEqual(browser_status()["reason"], "satellite_offline")
        self.assertNotIn(
            "open_browser",
            registry.select(CapabilitySnapshot(client_mode=ClientMode.QQ_TEXT)).tool_names,
        )
        self.assertTrue(
            stable_offer_schema.issubset(
                registry.select(CapabilitySnapshot(client_mode=ClientMode.QQ_TEXT)).schema_tool_names
            )
        )

    def test_broker_requires_exact_instance_live_lease_and_real_result(self) -> None:
        clock = MutableClock()
        service = DesktopSatelliteService(
            instance_id="instance-a",
            token="device-secret",
            clock=clock,
        )
        broker = ExecutorBroker(service, clock=clock)
        with TestClient(self._app(service)) as client:
            with client.websocket_connect(
                "/capabilities/satellite/ws",
                headers={"Authorization": "Bearer device-secret"},
            ) as websocket:
                websocket.receive_json()
                websocket.send_json(_registration("instance-a"))
                registered = websocket.receive_json()
                receipt = service.resolve_receipt(OPEN_BROWSER_TOOL_SPEC)
                self.assertIsNotNone(receipt)
                assert receipt is not None

                from companion_v01.execution.policies.limits import ExecutionResourcePolicy
                broker.resource_policy = ExecutionResourcePolicy.from_config({"max_input_bytes": 8})
                blocked = broker.execute(spec=OPEN_BROWSER_TOOL_SPEC, receipt_value=receipt.as_dict(),
                    invocation_id="call_resource_blocked", arguments={"url": "https://example.com"}, ledger_scope="owner\x1fsession")
                self.assertEqual(blocked.status, "resource_exhausted")
                self.assertEqual(blocked.data["resource_limit"]["execution_status"], "not_started")
                broker.resource_policy = ExecutionResourcePolicy()
                replay = broker.execute(spec=OPEN_BROWSER_TOOL_SPEC, receipt_value=receipt.as_dict(),
                    invocation_id="call_resource_blocked", arguments={"url": "https://example.com"}, ledger_scope="owner\x1fsession")
                self.assertIs(replay, blocked)
                from companion_v01.tools.protocol.invocation import ToolInvocation
                from companion_v01.tools.execution.desktop import _execute_open_browser_with_broker
                rendered, envelope = _execute_open_browser_with_broker(SimpleNamespace(executor_broker=broker),
                    invocation=ToolInvocation(OPEN_BROWSER_TOOL_SPEC.capability_id, {"url": "https://example.com"},
                        id="call_resource_blocked", execution_receipt=receipt.as_dict()),
                    profile_user_id="owner", session_id="session")
                self.assertEqual(rendered.capability_result.status, "resource_exhausted")
                self.assertEqual(envelope.status, "error")
                self.assertIn("resource_limit", json.dumps(envelope.events))

                wrong_instance = receipt.as_dict()
                wrong_instance["instance_id"] = "instance-b"
                rejected = broker.execute(
                    spec=OPEN_BROWSER_TOOL_SPEC,
                    receipt_value=wrong_instance,
                    invocation_id="call_wrong_instance",
                    arguments={"url": "https://example.com"},
                )
                self.assertEqual(rejected.status, "unavailable_before_dispatch")
                self.assertEqual(rejected.reason, "receipt_instance_mismatch")

                result_box: dict[str, object] = {}

                def execute() -> None:
                    result_box["result"] = broker.execute(
                        spec=OPEN_BROWSER_TOOL_SPEC,
                        receipt_value=receipt.as_dict(),
                        invocation_id="call_real_ack",
                        arguments={"url": "https://example.com/docs"},
                    )

                worker = threading.Thread(target=execute, daemon=True)
                worker.start()
                invoke = websocket.receive_json()
                self.assertEqual(invoke["instance_id"], "instance-a")
                self.assertEqual(invoke["schema_hash"], OPEN_BROWSER_TOOL_SPEC.schema_hash)
                websocket.send_json(_execution_message("accepted", registered, "call_real_ack"))
                websocket.send_json(_execution_message("result", registered, "call_real_ack", status="succeeded"))
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
                result = result_box["result"]
                self.assertEqual(result.status, "succeeded")
                self.assertNotIn("https://", str(result))

                duplicate = broker.execute(
                    spec=OPEN_BROWSER_TOOL_SPEC,
                    receipt_value=receipt.as_dict(),
                    invocation_id="call_real_ack",
                    arguments={"url": "https://example.com/docs"},
                )
                self.assertEqual(duplicate.status, "succeeded")

                expiring_receipt = service.resolve_receipt(OPEN_BROWSER_TOOL_SPEC)
                assert expiring_receipt is not None
                clock.value = expiring_receipt.offer_expires_at + 1
                expired = broker.execute(
                    spec=OPEN_BROWSER_TOOL_SPEC,
                    receipt_value=expiring_receipt.as_dict(),
                    invocation_id="call_expired",
                    arguments={"url": "https://example.com"},
                )
                self.assertEqual(expired.reason, "offer_expired")

    def test_generation_receipt_is_private_and_frozen_into_tool_call(self) -> None:
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        receipt = {
            "instance_id": "instance-a",
            "tool_id": "open_browser",
            "offer_id": "offer-a",
            "lease_epoch": "lease-a",
            "offer_expires_at": 2000.0,
            "spec_version": OPEN_BROWSER_TOOL_SPEC.spec_version,
            "schema_version": OPEN_BROWSER_TOOL_SPEC.schema_version,
            "schema_hash": OPEN_BROWSER_TOOL_SPEC.schema_hash,
        }
        # fd2604c5 removed the legacy JSON channel, so the round only reads
        # native carriers; keep the same receipt-freezing assertion on that path.
        output = {
            NATIVE_TOOL_CALLS_FIELD: [
                {
                    "type": "open_browser",
                    "url": "https://example.com",
                    TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                    TOOL_INVOCATION_ID_FIELD: "call_generation",
                }
            ]
        }
        engine._attach_tool_execution_receipts(
            output,
            {TOOL_EXECUTION_RECEIPTS_FIELD: {"open_browser": receipt}},
        )
        engine._normalize_tool_call = lambda value, **_kwargs: dict(value)
        final, calls, rejections = engine._prepare_tool_round_decisions(
            final_output=output,
            user_message="打开网页",
            client_context=SimpleNamespace(),
            profile_user_id="master",
            session_id="s1",
        )
        self.assertEqual(rejections, [])
        self.assertEqual(calls[0][TOOL_EXECUTION_RECEIPT_FIELD], receipt)
        self.assertNotIn(TOOL_EXECUTION_RECEIPTS_FIELD, final)

    def test_broker_failure_is_not_shaped_as_success(self) -> None:
        class FailedBroker:
            def execute(self, **_kwargs):
                return BrokerExecutionResult(
                    status="execution_unknown",
                    reason="executor_disconnected_after_accept",
                    model_feedback="结果无法确认，请不要声称已经打开。",
                )

        receipt = {
            "instance_id": "instance-a",
            "tool_id": "open_browser",
            "offer_id": "offer-a",
            "lease_epoch": "lease-a",
            "offer_expires_at": 2000.0,
            "spec_version": OPEN_BROWSER_TOOL_SPEC.spec_version,
            "schema_version": OPEN_BROWSER_TOOL_SPEC.schema_version,
            "schema_hash": OPEN_BROWSER_TOOL_SPEC.schema_hash,
        }
        engine = SimpleNamespace(
            tool_handlers={"open_browser": OpenBrowserToolHandler()},
            executor_broker=FailedBroker(),
        )
        invocation = normalize_tool_invocation(
            engine,
            {
                "type": "open_browser",
                "url": "https://example.com",
                TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                TOOL_INVOCATION_ID_FIELD: "call_broker_failure",
                TOOL_EXECUTION_RECEIPT_FIELD: receipt,
            },
        )
        assert invocation is not None
        result, envelope = execute_tool_invocation(
            engine,
            invocation=invocation,
            profile_user_id="master",
            session_id="s1",
            visual_payload={},
            now_ts=1000,
        )
        self.assertEqual(envelope.status, "error")
        self.assertEqual(envelope.data["status"], "execution_unknown")
        self.assertEqual(result.stream_events[0]["type"], "capability_execution_result")
        self.assertTrue(AkaneMemoryEngine.__new__(AkaneMemoryEngine)._tool_result_is_error(result))
        self.assertNotIn("https://", str(envelope.data))

    def test_disconnect_after_wire_dispatch_is_unknown_with_or_without_ack(self) -> None:
        # Both cases already receive the invoke frame on the client. Missing
        # acceptance cannot prove the client did not execute it before disconnect.
        for acknowledged in (False, True):
            with self.subTest(acknowledged=acknowledged):
                service = DesktopSatelliteService(instance_id="instance-a", token="device-secret")
                broker = ExecutorBroker(service)
                result_box: dict[str, object] = {}
                with TestClient(self._app(service)) as client:
                    with client.websocket_connect(
                        "/capabilities/satellite/ws",
                        headers={"Authorization": "Bearer device-secret"},
                    ) as websocket:
                        websocket.receive_json()
                        websocket.send_json(_registration("instance-a"))
                        registered = websocket.receive_json()
                        receipt = service.resolve_receipt(OPEN_BROWSER_TOOL_SPEC)
                        assert receipt is not None

                        def execute() -> None:
                            result_box["result"] = broker.execute(
                                spec=OPEN_BROWSER_TOOL_SPEC,
                                receipt_value=receipt.as_dict(),
                                invocation_id=f"call_disconnect_{acknowledged}",
                                arguments={"url": "https://example.com"},
                                timeout_seconds=4,
                            )

                        worker = threading.Thread(target=execute, daemon=True)
                        worker.start()
                        websocket.receive_json()
                        if acknowledged:
                            websocket.send_json(
                                _execution_message(
                                    "accepted",
                                    registered,
                                    f"call_disconnect_{acknowledged}",
                                )
                            )
                    worker.join(timeout=5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(result_box["result"].status, "execution_unknown")

    def test_satellite_native_schema_is_byte_identical_across_offline_online_reconnect(self) -> None:
        """Same ClientMode keeps an identical tools schema regardless of readiness.

        Offline, online, disconnect and reconnect must project the same native
        tool JSON (order + bytes). Only execution receipts / readiness change.
        """
        from companion_v01.tools.handlers.adapters import DesktopSatelliteToolHandler

        clock = MutableClock()
        service = DesktopSatelliteService(
            instance_id="instance-a",
            token="device-secret",
            clock=clock,
        )
        handlers = {
            tool_id: DesktopSatelliteToolHandler(
                tool_id=tool_id,
                offer_source=service,
            )
            for tool_id in (spec.capability_id for spec in DESKTOP_SATELLITE_TOOL_SPECS)
        }
        tool_ids = tuple(spec.capability_id for spec in DESKTOP_SATELLITE_TOOL_SPECS)

        def schema_dump() -> str:
            specs = build_openai_native_tool_specs(handlers, allowed_tool_names=set(tool_ids))
            return json.dumps([dict(spec) for spec in specs], ensure_ascii=False, sort_keys=False)

        offline = schema_dump()
        self.assertTrue(offline)

        with TestClient(self._app(service)) as client:
            with client.websocket_connect(
                "/capabilities/satellite/ws",
                headers={"Authorization": "Bearer device-secret"},
            ) as websocket:
                websocket.receive_json()
                websocket.send_json(_registration("instance-a"))
                websocket.receive_json()
                online = schema_dump()
                self.assertEqual(online, offline)

            # Disconnect: readiness drops, schema must stay identical.
            self.assertEqual(service.diagnostics()["status"], "offline")
            self.assertEqual(schema_dump(), offline)

            # Reconnect: schema still byte-identical.
            with client.websocket_connect(
                "/capabilities/satellite/ws",
                headers={"Authorization": "Bearer device-secret"},
            ) as websocket:
                websocket.receive_json()
                websocket.send_json(_registration("instance-a"))
                websocket.receive_json()
                self.assertEqual(schema_dump(), offline)

    def test_device_secret_is_deployment_managed_and_not_a_public_setting(self) -> None:
        spec = get_spec("AKANE_DESKTOP_SATELLITE_TOKEN")
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertTrue(spec.sensitive)
        self.assertEqual(spec.managed_in, MANAGED_DEPLOYMENT)

    def test_cloud_launcher_has_no_backend_process_branch(self) -> None:
        source = (ROOT / "start_akane_next.ps1").read_text(encoding="utf-8")
        self.assertIn("if (-not $CloudSatellite -and -not $SkipBackend)", source)
        self.assertIn("cloud_satellite_instance_verification_failed", source)
        self.assertIn("cloud_satellite_token_required", source)
        self.assertIn("cloud_satellite_requires_https", source)
        self.assertIn("Import-AkaneSatelliteTokenForInstance", source)
        self.assertIn("$env:AKANE_DESKTOP_SATELLITE_TOKEN = New-AkaneSatelliteToken", source)
        cloud_guard = source.index("if (-not $CloudSatellite -and -not $SkipBackend)")
        self.assertLess(cloud_guard, source.index("Stop-AkaneBackendProcess", cloud_guard))
        self.assertLess(cloud_guard, source.index("Starting backend with", cloud_guard))
        desktop_guard = source.index("if (-not $SkipDesktop -or $DeviceOnly)")
        self.assertLess(
            source.index("Stop-AkaneDesktopProcesses -ExePath $instanceExe", desktop_guard),
            source.index("& npm run tauri -- build", desktop_guard),
        )

    def test_personal_cloud_launcher_owns_tunnel_and_offer_verification(self) -> None:
        source = (ROOT / "start_akane_cloud_personal.ps1").read_text(encoding="utf-8")
        batch = (ROOT / "start_akane_cloud_personal.bat").read_text(encoding="utf-8")
        voice_source = (ROOT / "scripts" / "akane_voice_runtime.ps1").read_text(encoding="utf-8")
        self.assertIn("scripts\\akane_voice_runtime.ps1", source)
        self.assertIn("Ensure-AkaneGptSoVitsApi", source)

        self.assertIn('"-N"', source)
        self.assertIn('"ExitOnForwardFailure=yes"', source)
        self.assertIn('"ServerAliveInterval=30"', source)
        self.assertIn('"-R"', source)
        self.assertIn("$GptSoVitsLocalPort = 9880", source)
        self.assertIn("$GptSoVitsRemotePort = 19880", source)
        self.assertIn("AKANE_GPT_SOVITS_ROOT", voice_source)
        self.assertIn("api_v2.py", voice_source)
        self.assertIn("GPT_SoVITS/configs/tts_infer.yaml", voice_source)
        self.assertIn("gpt_sovits_api.pid", source)
        self.assertIn("gpt_sovits_reverse_tunnel.pid", source)
        self.assertIn("Get-AkaneGptSoVitsApi", voice_source)
        self.assertIn("Get-AkaneRemoteGptSoVitsApi", source)
        self.assertIn("Invoke-AkaneCloudGptSoVitsHealthCheck", source)
        self.assertIn("cloud_gpt_sovits_health_refresh_failed", source)
        self.assertIn('"/tts"', source)
        self.assertIn("Get-CimInstance Win32_Process", voice_source)
        self.assertIn("$actualExecutableValue = ([string]$process.ExecutablePath).Trim()", voice_source)
        self.assertIn("if (-not $actualExecutableValue -or -not $expectedExecutableValue)", voice_source)
        self.assertIn("catch {", source)
        self.assertIn("Stop-Process -Id $storedProcessId -Force", voice_source)
        self.assertIn("Import-AkanePersonalSatelliteToken", source)
        self.assertIn("AKANE_DESKTOP_SATELLITE_TOKEN_$suffix", source)
        self.assertIn("Test-AkaneCloudHealth", source)
        self.assertIn("CloudSatellite = $true", source)
        self.assertIn("tool.open_browser", source)
        self.assertIn("tool.desktop_context_snapshot", source)
        self.assertIn("tool.system_media_snapshot", source)
        self.assertIn("tool.system_media_control", source)
        self.assertIn("Import-AkaneCloudAdminToken", source)
        self.assertIn('$env:AKANE_ADMIN_TOKEN = $token', source)
        self.assertIn("cloud_admin_token_unavailable", source)
        self.assertNotIn(
            "$env:AKANE_ADMIN_TOKEN = $env:AKANE_DESKTOP_SATELLITE_TOKEN",
            source,
        )
        self.assertNotRegex(source, r"AKANE_DESKTOP_SATELLITE_TOKEN\s*=\s*[\"'][^\"']{16,}")
        self.assertNotRegex(source, r"AKANE_ADMIN_TOKEN\s*=\s*[\"'][^\"']{16,}")
        self.assertIn("start_akane_cloud_personal.ps1", batch)

    def test_local_media_launcher_accepts_ready_in_process_demucs(self) -> None:
        source = (ROOT / "scripts" / "start_akane_local_media.ps1").read_text(encoding="utf-8")

        self.assertIn("-not [bool]$health.separation.ready", source)
        self.assertNotIn('$health.separation.executor -notlike "isolated_*"', source)

    def test_personal_cloud_launcher_reuses_verified_loopback_tunnel(self) -> None:
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if not powershell:
            self.skipTest("PowerShell is unavailable")

        class HealthHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path != "/health":
                    self.send_response(404)
                    self.end_headers()
                    return
                body = b'{"status":"ok","instance_id":"personal","root_binding":"valid"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format, *_args):
                return

        health_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        health_thread = threading.Thread(target=health_server.serve_forever, daemon=True)
        health_thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                env = dict(os.environ)
                env["AKANE_DESKTOP_SATELLITE_TOKEN_PERSONAL"] = "test-personal-device-token"
                result = subprocess.run(
                    [
                        powershell,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ROOT / "start_akane_cloud_personal.ps1"),
                        "-LocalPort",
                        str(health_server.server_port),
                        "-DataRoot",
                        temp_dir,
                        "-SkipDesktop",
                        "-SkipOfferCheck",
                        "-SkipLocalMedia",
                        "-SkipGptSoVits",
                    ],
                    cwd=ROOT,
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Reusing the verified cloud tunnel", result.stdout)
                self.assertIn("Cloud instance verified: personal", result.stdout)
                self.assertIn("Akane cloud personal startup completed", result.stdout)
        finally:
            health_server.shutdown()
            health_server.server_close()
            health_thread.join(timeout=3)

    def test_cloud_launcher_real_smoke_verifies_remote_without_touching_local_port(self) -> None:
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if not powershell:
            self.skipTest("PowerShell is unavailable")

        class HealthHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path != "/health":
                    self.send_response(404)
                    self.end_headers()
                    return
                instance_id = str(getattr(self.server, "instance_id", "instance-a"))
                body = ('{"status":"ok","instance_id":"%s","root_binding":"valid"}' % instance_id).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format, *_args):
                return

        health_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
        health_thread = threading.Thread(target=health_server.serve_forever, daemon=True)
        health_thread.start()
        sentinel = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sentinel.bind(("127.0.0.1", 0))
        sentinel.listen(1)
        sentinel.settimeout(0.2)
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                data_root = Path(temp_dir)
                manifest = data_root / "instances" / "instance-a" / "instance.toml"
                manifest.parent.mkdir(parents=True)
                manifest.write_text(
                    'schema_version = 1\ninstance_id = "instance-a"\ncharacter_pack_id = "akane_v1"\n'
                    "[features]\ncare = true\n",
                    encoding="utf-8",
                )
                env = dict(os.environ)
                env["AKANE_DESKTOP_SATELLITE_TOKEN"] = "test-device-token"
                command = [
                    powershell,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ROOT / "start_akane_next.ps1"),
                    "-CloudSatellite",
                    "-BackendUrl",
                    f"http://127.0.0.1:{health_server.server_port}",
                    "-InstanceId",
                    "instance-a",
                    "-DataRoot",
                    str(data_root),
                    "-BackendPort",
                    str(sentinel.getsockname()[1]),
                    "-SkipDesktop",
                    "-NoBuild",
                ]
                result = subprocess.run(
                    command,
                    cwd=ROOT,
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("[INFO] Done.", result.stdout)
                health_server.instance_id = "instance-b"
                mismatch = subprocess.run(
                    command,
                    cwd=ROOT,
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertNotEqual(mismatch.returncode, 0)
                self.assertIn("cloud_satellite_instance_verification_failed", mismatch.stdout + mismatch.stderr)
                with self.assertRaises((TimeoutError, socket.timeout)):
                    connection, _ = sentinel.accept()
                    connection.close()
        finally:
            sentinel.close()
            health_server.shutdown()
            health_server.server_close()
            health_thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
