"""Tokenless local authorization rejects browser CSRF before real side effects."""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from companion_v01.channels.desktop.auth import (
    DESKTOP_CHAT_HEADER, DESKTOP_CHAT_PROTOCOL_PREFIX, DesktopConversationAuth,
)
from companion_v01.configuration.overrides import SettingsOverrideStore
from companion_v01.host.security.deployment import AdminWriteAuth
from companion_v01.routes.control_center import build_control_center_router
from companion_v01.routes.desktop_auth import build_desktop_conversation_auth_router
from companion_v01.routes.voice import build_voice_router


class LocalAdminOriginTests(unittest.TestCase):
    setting = "QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS"
    write_path = "/control-center/settings-catalog/" + setting
    issue_path = "/api/bots/local/control-center/desktop-chat-session"
    voice_path = "/api/bots/local/voice/realtime"
    trusted_origins = (
        "http://127.0.0.1:1420", "http://localhost:1420", "http://tauri.localhost",
        "https://tauri.localhost", "tauri://localhost",
    )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="akane-local-origin-")
        self.addCleanup(temporary.cleanup)
        self.override_path = Path(temporary.name) / "settings.json"
        self.overrides = SettingsOverrideStore(self.override_path)
        self.config = SimpleNamespace(QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS=0)
        self.admin = AdminWriteAuth.local_compatibility()
        self.chat = DesktopConversationAuth(self.admin, route_prefix="/api/bots/local")
        self.app = FastAPI()
        # Reuse the actual middleware configuration without importing/starting
        # the production Host, opening its stores or reading its credentials.
        source = Path(__file__).resolve().parents[1] / "companion_v01/host/application.py"
        for node in ast.parse(source.read_text(encoding="utf-8")).body:
            if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr == "add_middleware"):
                exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"),
                     {"app": self.app, "CORSMiddleware": CORSMiddleware})
        self.app.include_router(build_control_center_router(
            settings_override_store=self.overrides, config_module=self.config, admin_auth=self.admin))
        self.app.include_router(build_desktop_conversation_auth_router(self.chat), prefix="/api/bots/local")
        self.app.include_router(build_voice_router(
            engine=SimpleNamespace(owner_private_policy=SimpleNamespace(enabled=True)),
            config_module=SimpleNamespace(), tts_client=None, runtime_metrics=SimpleNamespace(),
            log_event=lambda *args, **kwargs: None, admin_auth=self.chat), prefix="/api/bots/local")
        self.client = self.enterContext(TestClient(
            self.app, base_url="http://127.0.0.1:9999", client=("127.0.0.1", 23456)))

    def write(self, headers):
        # text/plain is a browser simple request: no preflight is required.
        return self.client.post(self.write_path, content='{"value":7}',
                                headers={"content-type": "text/plain", **headers})

    def assert_unmodified(self):
        self.assertFalse(self.override_path.exists())
        self.assertEqual(self.overrides.load(), {})
        self.assertEqual(self.config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS, 0)

    def test_cross_origin_simple_post_is_denied_before_disk_and_runtime_mutation(self):
        response = self.write({"origin": "https://untrusted.example"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["reason"], "local_origin_required")
        self.assertNotIn("access-control-allow-origin", response.headers)
        self.assert_unmodified()

    def test_null_origin_is_denied_even_when_cors_allows_response_reading(self):
        response = self.write({"origin": "null"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["access-control-allow-origin"], "null")
        self.assert_unmodified()

    def test_untrusted_and_malformed_origins_are_not_prefix_matches(self):
        for origin in ("", "https://untrusted.example", "http://127.0.0.1:1421",
                       "http://localhost:5173", "http://localhost:1420.evil.example",
                       "http://tauri.localhost.evil.example", "http://tauri.localhost:80",
                       "http://user@localhost:1420", "http://localhost:1420/",
                       "http://localhost:1420?", "http://localhost:1420#",
                       "http://localhost:1420?x=1", "http://localhost:1420#fragment",
                       "http://localhost:invalid", "http://[::1", "file://localhost",
                       "http://localhost:1420 https://untrusted.example"):
            with self.subTest(origin=origin):
                response = self.write({"origin": origin})
                self.assertEqual(response.status_code, 403)
                self.assert_unmodified()

    def test_native_and_confirmed_frontend_origins_remain_usable(self):
        for headers in ({}, *({"origin": origin} for origin in self.trusted_origins)):
            with self.subTest(headers=headers):
                self.assertEqual(self.write(headers).status_code, 200)
                self.assertEqual(self.overrides.load()[self.setting], 7)
                self.assertEqual(self.config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS, 7)

    def test_browser_without_origin_uses_referrer_or_fetch_metadata(self):
        for headers in ({"referer": "https://untrusted.example/"},
                        {"referer": "null"}, {"referer": ""},
                        {"referer": "http://localhost:1421/settings"},
                        {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"},
                        {"sec-fetch-site": "invalid"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.write(headers).status_code, 403)
                self.assert_unmodified()
        for headers in ({"referer": "http://127.0.0.1:1420/control-center-lab.html"},
                        {"referer": "http://127.0.0.1:9999/docs"},
                        {"sec-fetch-site": "same-origin"}, {"sec-fetch-site": "none"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.write(headers).status_code, 200)

    def test_origin_cannot_be_overridden_by_referrer_or_fetch_metadata(self):
        response = self.write({"origin": "null", "referer": "http://127.0.0.1:1420/",
                               "sec-fetch-site": "same-origin"})
        self.assertEqual(response.status_code, 403)
        self.assert_unmodified()

    def test_local_swagger_same_origin_allowed_but_arbitrary_host_not_trusted(self):
        self.assertEqual(self.write({"origin": "http://127.0.0.1:9999"}).status_code, 200)
        for headers in ({"host": "evil.example", "origin": "http://evil.example"},
                        {"host": "evil.example", "sec-fetch-site": "same-origin"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.write(headers).status_code, 403)

    def test_external_client_cannot_borrow_a_trusted_origin(self):
        with TestClient(self.app, client=("198.51.100.20", 23456)) as client:
            response = client.post(self.write_path, json={"value": 7},
                                   headers={"origin": self.trusted_origins[0]})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["reason"], "local_request_required")
        self.assert_unmodified()

    def test_untrusted_origin_cannot_mint_a_chat_credential(self):
        with patch.object(self.chat, "issue", wraps=self.chat.issue) as issue:
            for origin in ("https://untrusted.example", "null"):
                response = self.client.post(self.issue_path, headers={"origin": origin})
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("token", response.json())
            issue.assert_not_called()
            self.assertEqual(self.client.post(self.issue_path).status_code, 200)
            issue.assert_called_once()

    def test_cross_origin_voice_without_token_is_rejected_before_accept(self):
        with self.assertRaises(WebSocketDisconnect) as denied:
            with self.client.websocket_connect(self.voice_path, headers={"origin": "https://untrusted.example"}):
                self.fail("untrusted websocket was accepted")
        self.assertEqual(denied.exception.code, 1008)
        for origin in self.trusted_origins:
            with self.subTest(origin=origin):
                with self.client.websocket_connect(self.voice_path, headers={"origin": origin}) as socket:
                    socket.send_json({"type": "client.open"})
                    self.assertEqual(socket.receive_json()["type"], "server.failed")

    def test_valid_scoped_token_still_works_cross_device_and_cross_origin(self):
        token = self.chat.issue()["token"]
        protocol = DESKTOP_CHAT_PROTOCOL_PREFIX + token
        with TestClient(self.app, client=("198.51.100.20", 23456)) as client:
            with client.websocket_connect(self.voice_path, subprotocols=[protocol],
                                           headers={"origin": "https://remote-client.example"}) as socket:
                self.assertEqual(socket.accepted_subprotocol, protocol)
                socket.send_json({"type": "client.open"})
                self.assertEqual(socket.receive_json()["type"], "server.failed")
            # A conversation credential still cannot perform management writes.
            response = client.post(self.write_path, json={"value": 7},
                                   headers={DESKTOP_CHAT_HEADER: token})
            self.assertEqual(response.status_code, 403)
        self.assert_unmodified()

    def test_bound_admin_token_keeps_cross_device_and_origin_authorization(self):
        admin = AdminWriteAuth("isolated-admin-fixture", True, False)
        app = FastAPI()
        app.include_router(build_control_center_router(
            settings_override_store=self.overrides, config_module=self.config, admin_auth=admin))
        with TestClient(app, client=("198.51.100.20", 23456)) as client:
            for credential in ({"Authorization": "Bearer isolated-admin-fixture"},
                               {"x-akane-admin-token": "isolated-admin-fixture"}):
                response = client.post(self.write_path, json={"value": 7},
                                       headers={"origin": "null", **credential})
                self.assertEqual(response.status_code, 200)
            self.assertEqual(client.post(self.write_path, json={"value": 8},
                                         headers={"origin": self.trusted_origins[0]}).status_code, 401)
        self.assertEqual(self.overrides.load()[self.setting], 7)


if __name__ == "__main__":
    unittest.main()
