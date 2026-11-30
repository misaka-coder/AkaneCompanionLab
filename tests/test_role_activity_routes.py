"""Management routes require owner administration and preserve request identity."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from companion_v01.routes.activities import build_role_activity_router


class RoleActivityRoutesTests(unittest.TestCase):
    def setUp(self):
        self.service = SimpleNamespace(engine=SimpleNamespace(),
            status=Mock(return_value={"ok": True, "status": "ready", "execution_mode": "conversation"}),
            manage=Mock(return_value={"ok": True, "execution_mode": "conversation", "item_id": "wake1"}))
        auth = SimpleNamespace(authorize=lambda request: SimpleNamespace(
            ok=request.headers.get("X-Test-Owner") == "yes", reason="owner_auth_required", status_code=401))
        app = FastAPI()
        app.include_router(build_role_activity_router(service=self.service, admin_auth=auth))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_both_read_and_write_require_the_existing_admin_gate(self):
        for method in (self.client.get, self.client.post):
            self.assertEqual(method("/admin/activities/bilibili").status_code, 401)
        self.service.status.assert_not_called()
        self.service.manage.assert_not_called()

    def test_manual_run_retains_request_identity_and_cannot_select_an_owner_namespace(self):
        response = self.client.post("/admin/activities/bilibili", headers={"X-Test-Owner": "yes"}, json={
            "action": "run", "character_pack_id": "cecilia", "request_id": "one-click", "read_only": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["execution_mode"], "conversation")
        self.service.manage.assert_called_once_with("cecilia", request_id="one-click", action="run", read_only=True)
        response = self.client.post("/admin/activities/bilibili", headers={"X-Test-Owner": "yes"}, json={
            "action": "run", "character_pack_id": "cecilia", "profile_user_id": "another-owner"})
        self.assertEqual(response.status_code, 400)

    def test_status_and_bad_configuration_do_not_start_a_model(self):
        response = self.client.get("/admin/activities/bilibili?character_pack_id=cecilia", headers={"X-Test-Owner": "yes"})
        self.assertEqual(response.json()["status"], "ready")
        for options in ({"notification_interval_minutes": 0}, {"read_only": "false"}, {"action": "unknown"}):
            response = self.client.post("/admin/activities/bilibili", headers={"X-Test-Owner": "yes"}, json={
                "action": "configure", "character_pack_id": "cecilia", **options})
            self.assertEqual(response.status_code, 400, response.text)
        self.service.manage.assert_not_called()
