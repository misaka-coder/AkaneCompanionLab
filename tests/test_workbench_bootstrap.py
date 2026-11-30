"""Authenticated desktop restoration and complete role history use workbench owners."""
import unittest
from companion_v01.channels.desktop.auth import DesktopConversationAuth
from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.host.security.deployment import AdminWriteAuth
from tests import test_workbench_sessions as fixtures


class WorkbenchBootstrapTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.WorkbenchSessionTests.asyncSetUp
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    get = fixtures.WorkbenchSessionTests.get
    post = fixtures.WorkbenchSessionTests.post

    def message(self, text, *, profile="owner", session="desktop", character="cecilia"):
        return self.engine.store.add_message(profile_user_id=profile, session_id=session,
            character_pack_id=character, role="assistant", content=text, timestamp=100)

    def final(self, text, *, profile="owner", session="desktop", character="cecilia"):
        self.engine.store.append_eval_turn(trace_id=text, profile_user_id=profile, session_id=session,
            character_pack_id=character, user_message="hello", router_json={}, verifier_json={},
            final_json={"speech": text, "emotion": "happy"})

    async def test_bootstrap_restores_latest_and_pages_full_history_without_observation_cut(self):
        for number in range(1, 151):
            self.message(str(number))
        self.final("restored")
        original = (await self.get("/history")).json()
        self.message("151")
        bundle = (await self.post("/bootstrap")).json()
        self.assertEqual(bundle["session"]["session_id"], "desktop")
        self.assertNotIn("sessions", bundle)
        self.assertNotIn("profile_user_id", bundle["session"])
        self.assertEqual(bundle["latest_final_json"], {"speech": "restored", "emotion": "happy"})
        page = bundle["history"]
        self.assertEqual([row["content"] for row in page["messages"]], [str(i) for i in range(32, 152)])
        self.assertTrue(page["has_more"])
        older = (await self.get("/history", view="conversation", before=page["next_before_seq"], limit=60)).json()
        self.assertEqual([row["content"] for row in older["messages"]], [str(i) for i in range(1, 32)])
        self.assertFalse(older["has_more"])
        self.assertIsNone(older["next_before_seq"])
        self.assertEqual((await self.get("/history")).json(), original)
        self.assertEqual((await self.post("/bootstrap")).json(), bundle)
        self.assertEqual(self.engine.inputs, [])
        self.assertEqual(self.engine.llm.requests, [])

    async def test_private_memory_mapping_preserves_physical_session_and_character_isolation(self):
        self.identity["real_user_id"] = "master"
        self.engine.owner_private_policy = OwnerPrivateSessionPolicy(enabled=True, master_qq="123",
            references=self.refs, manager=None, store=self.engine.store)
        self.message("private role", profile="master", session="master")
        self.final("private final", profile="master", session="master")
        self.message("physical old", profile="master")
        self.final("physical wrong", profile="master")
        self.message("other role", profile="master", session="master", character="other")
        self.final("other final", profile="master", session="master", character="other")
        bundle = (await self.post("/bootstrap")).json()
        self.assertEqual(bundle["session"]["session_id"], "desktop")
        self.assertEqual(bundle["session"]["character_pack_id"], "cecilia")
        self.assertEqual(bundle["latest_final_json"]["speech"], "private final")
        self.assertEqual([row["content"] for row in bundle["history"]["messages"]], ["private role"])
        other = (await self.post("/bootstrap", user_id="desktop-other", character_pack_id="other")).json()
        self.assertEqual(other["session"]["session_id"], "desktop-other")
        self.assertEqual(other["latest_final_json"]["speech"], "other final")
        self.assertEqual([row["content"] for row in other["history"]["messages"]], ["other role"])

    async def test_auth_scope_invalid_pagination_and_retired_routes(self):
        prefix = "/api/bots/one"
        for method, path in (("POST", "/workbench/bootstrap"), ("GET", "/workbench/history")):
            response = await self.client.request(method, prefix + path, params=self.identity, json=self.identity)
            self.assertEqual(response.status_code, 401)
            other = DesktopConversationAuth(AdminWriteAuth(token="fixture", require_token=True,
                allow_loopback_without_token=False), route_prefix="/api/bots/other")
            response = await self.client.request(method, prefix + path, params=self.identity, json=self.identity,
                headers={"X-Akane-Desktop-Chat-Token": other.issue()["token"]})
            self.assertEqual(response.status_code, 401)
        for path, method in (("/sessions", "GET"), ("/sessions/messages", "GET"),
                             ("/sessions/ensure", "POST"), ("/sessions/rename", "POST")):
            response = await self.client.request(method, prefix + path, headers=self.headers)
            self.assertEqual(response.status_code, 404)
        self.assertEqual((await self.post("/bootstrap", character_pack_id="")).status_code, 400)
        self.assertEqual((await self.get("/history", before=0)).status_code, 422)
        self.assertEqual((await self.get("/history", limit=121)).status_code, 422)
        self.assertEqual((await self.get("/history", view="unknown")).status_code, 400)
        agent = (await self.post("/sessions", name="worker", request_id="worker")).json()["agent_id"]
        self.assertEqual((await self.get("/history", view="conversation", agent_id=agent)).status_code, 400)
        self.message("scoped")
        for values in ({"real_user_id": "other"}, {"user_id": "other"}, {"character_pack_id": "other"}):
            self.assertEqual((await self.get("/history", view="conversation", **values)).json()["messages"], [])

    async def test_conflicting_character_is_not_rebound(self):
        await self.post("/bootstrap")
        response = await self.post("/bootstrap", character_pack_id="other")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "session_character_mismatch")
        self.assertEqual(self.engine.store.get_session("owner", "desktop")["character_pack_id"], "cecilia")
