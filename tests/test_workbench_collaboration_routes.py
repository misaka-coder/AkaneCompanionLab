"""ASGI collaboration contract: real Bot mounting, credentials and scoped SQLite state."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from companion_v01.channels.desktop.auth import DESKTOP_CHAT_HEADER, is_desktop_conversation_path
from companion_v01.host.access_log import is_quiet_polling_access


ROOT = "/workbench/collaboration"
IDENTITY = {"user_id": "desk-one", "character_pack_id": "cecilia"}


class CollaborationIngressPoliciesTests(unittest.TestCase):
    def test_short_token_matches_only_registered_method_path_pairs(self):
        allowed = {
            "/participants": {"GET"}, "/rooms": {"GET", "POST"}, "/rooms/room_1": {"GET"},
            "/rooms/room_1/action": {"POST"}, "/rooms/room_1/members": {"POST"},
            "/rooms/room_1/members/membership_1/remove": {"POST"},
            "/rooms/room_1/messages": {"GET", "POST"},
            "/rooms/room_1/wake": {"POST"},
            "/rooms/room_1/wakes": {"GET"},
            "/rooms/room_1/resources/grant_1/content": {"GET"},
            "/p2p/threads": {"GET"},
            "/p2p/messages": {"GET"}, "/p2p/messages/p2pm_1": {"GET"},
        }
        declined = (
            "", "/rooms/", "/rooms/room_1/action/again", "/rooms/room_1/members/membership_1/remove/extra",
            "/rooms//messages", "/rooms/room_1/wake/extra", "/rooms/room_1/wakes/extra",
            "/rooms/room_1/resources/grant_1/extra", "/p2p/messages/p2pm_1/raw",
        )
        for path in [*allowed, *declined]:
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "WEBSOCKET"):
                with self.subTest(path=path, method=method):
                    self.assertEqual(is_desktop_conversation_path(ROOT + path, method), method in allowed.get(path, ()))

    def test_collaboration_log_filter_only_quiets_high_frequency_get_200(self):
        quiet = ("/rooms", "/rooms/room_1/messages", "/rooms/room_1/wakes", "/p2p/threads")
        visible = ("/participants", "/rooms/room_1", "/rooms/room_1/wake", "/rooms/room_1/messages/extra",
                   "/rooms/room_1/resources/grant_1/content", "/p2p/messages", "/p2p/messages/p2pm_1")
        for bot_prefix in ("", "/api/bots/one"):
            for suffix in quiet:
                path = bot_prefix + ROOT + suffix + "?limit=3"
                with self.subTest(path=path):
                    self.assertTrue(is_quiet_polling_access("GET", path, 200))
                    self.assertFalse(is_quiet_polling_access("POST", path, 200))
                    for status in (204, 304, 401, 403, 404, 409, 422, 500, 503):
                        self.assertFalse(is_quiet_polling_access("GET", path, status))
            for suffix in visible:
                self.assertFalse(is_quiet_polling_access("GET", bot_prefix + ROOT + suffix, 200))


class WorkbenchCollaborationRoutesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.app = FastAPI()
        self.runtime = self.mount("one", default=True)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.admin_headers = {"Authorization": "Bearer desk-admin-one"}
        issued = self.client.post("/api/bots/one/control-center/desktop-chat-session", headers=self.admin_headers)
        self.assertEqual(issued.status_code, 200, issued.text)
        self.headers = {DESKTOP_CHAT_HEADER: issued.json()["token"]}

    def mount(self, bot, *, default=False, available=True):
        from companion_v01.bots.http import build_bot_runtime_routers
        from companion_v01.collaboration.service import CollaborationService
        from companion_v01.host.security.deployment import AdminWriteAuth
        from companion_v01.jobs.store.service import HostJobStore
        from tests.test_multi_bot_desktop_routes import _Runtime, _payload_identity, _query_identity

        runtime = _Runtime(self.directory / bot, bot, bot)
        runtime.admin_write_auth = AdminWriteAuth(token=f"desk-admin-{bot}", require_token=True,
                                                   allow_loopback_without_token=False)
        runtime.engine.job_store = HostJobStore(runtime.engine.store.db_path)
        if available:
            runtime.collaboration = CollaborationService(runtime.engine.store.db_path, bot_id=bot, engine=runtime.engine,
                                                         reference_resolver=runtime.conversation_refs.resolve)
        prefix = f"/api/bots/{bot}"
        for router in build_bot_runtime_routers(runtime=runtime, route_prefix=prefix,
                resolve_identity_from_query=_query_identity, resolve_identity_from_payload=_payload_identity,
                log_event=lambda *args, **kwargs: None):
            self.app.include_router(router, prefix=prefix)
            if default:
                self.app.include_router(router)
        return runtime

    def get(self, suffix, *, bot="one", headers=None, **query):
        prefix = f"/api/bots/{bot}" if bot else ""
        return self.client.get(prefix + ROOT + suffix, params={**IDENTITY, **query},
                               headers=self.headers if headers is None else headers)

    def post(self, suffix, *, bot="one", headers=None, **body):
        prefix = f"/api/bots/{bot}" if bot else ""
        return self.client.post(prefix + ROOT + suffix, json={**IDENTITY, **body},
                                headers=self.headers if headers is None else headers)

    def checked(self, response, status=200, detail=None):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store", response.text)
        if detail is not None:
            self.assertEqual(response.json(), {"detail": detail})
        return response.json()

    def create(self, **fields):
        return self.checked(self.post("/rooms", **{"request_id": "create-one", "title": "协作小组", **fields}))

    def test_bot_scoped_tokens_and_default_alias(self):
        self.mount("two")
        self.mount("unavailable", available=False)
        self.checked(self.get("/rooms", headers={}), 401, "admin_auth_required")
        self.checked(self.get("/rooms", headers=self.admin_headers))
        unauthorized_json = self.client.post("/api/bots/one" + ROOT + "/rooms", content="{",
                                            headers={"Content-Type": "application/json"})
        self.checked(unauthorized_json, 401, "admin_auth_required")

        room_id = self.create()["room_id"]
        self.assertEqual(self.checked(self.get(f"/rooms/{room_id}", bot=""))["room"]["room_id"], room_id)
        self.checked(self.get(f"/rooms/{room_id}", bot="two"), 401, "desktop_chat_auth_required")
        self.checked(self.get(f"/rooms/{room_id}", bot="two", headers={"Authorization": "Bearer desk-admin-two"}),
                     404, "room_not_found")
        self.checked(self.get("/rooms", bot="unavailable", headers={"Authorization": "Bearer desk-admin-unavailable"}),
                     503, "collaboration_unavailable")
        self.checked(self.get(f"/rooms/{room_id}/wakes"), 200)
        self.checked(self.get(f"/rooms/{room_id}/resources/rgrant_missing/content"), 404, "room_artifact_not_found")
        self.checked(self.post(f"/rooms/{room_id}/wake", request_id="wake-bad-order",
                               membership_ids=["m1"], order="bogus"), 422, "invalid_wake_order")

    def test_scope_and_input_errors_are_not_cached_or_reflected(self):
        created = self.create()
        url = f"/rooms/{created['room_id']}"
        self.checked(self.get(url, real_user_id="other"), 403, "desktop_owner_required")
        self.checked(self.get(url, user_id="desk-two"), 404, "room_not_found")
        self.checked(self.get(url, character_pack_id="other-character"), 404, "room_not_found")
        self.checked(self.get("/rooms", space_key="forged"), 422, "collaboration_request_invalid")
        self.checked(self.post("/rooms", request_id="forged", title="x", principal_key="forged"),
                     422, "collaboration_request_invalid")
        self.checked(self.get("/rooms", user_id=""), 422, "collaboration_request_invalid")
        for suffix in ("/rooms", "/participants", url + "/messages", "/p2p/threads", "/p2p/messages"):
            with self.subTest(suffix=suffix):
                self.checked(self.get(suffix, limit=0), 422, "collaboration_request_invalid")
                self.checked(self.get(suffix, limit=101), 422, "collaboration_request_invalid")
        malformed = self.client.post("/api/bots/one" + ROOT + "/rooms", content="{",
                                     headers={**self.headers, "Content-Type": "application/json"})
        self.checked(malformed, 422, "collaboration_request_invalid")
        self.checked(self.get(url + "/messages", after_seq=0, cursor="also-present"),
                     422, "conflicting_message_selectors")
        for field, value in (("attachments", []), ("attachment_ids", None)):
            response = self.post(url + "/messages", request_id="no-attachments", body="正文不应回显", **{field: value})
            self.checked(response, 422, "collaboration_attachments_unavailable")
        self.checked(self.post(url + "/messages", request_id="bad-handle-alias", body="正文",
                               artifact_handles=["latest"]), 422, "invalid_artifact_handle")
        self.checked(self.post(url + "/action", request_id="bad-revision", expected_revision=True, action="archive"),
                     422, "collaboration_request_invalid")
        self.checked(self.post(url + "/action", request_id="no-announcement", expected_revision=created["revision"],
                               action="set_announcement"), 422, "collaboration_announcement_required")

    def test_post_policy_human_defaults_to_all_and_replay_never_rewakes(self):
        room = self.create(participants=["parent_model"])["room_id"]
        url = f"/rooms/{room}/messages"
        def send(key, **params):
            return self.post(url, request_id=key, body="交接", **params)
        post = self.checked(send("handoff"))
        self.assertEqual([w['status'] for w in post['wakes']], ['pending'])
        self.assertEqual(self.checked(send("handoff", wake_policy="all")), {**post, "duplicate": True})
        self.checked(send("handoff", wake_policy="sync"), 409, "request_id_conflict")
        self.assertEqual(self.checked(send("notes", wake_policy="sync"))["wakes"], [])
        self.checked(send("invalid", wake_policy="everyone"), 422, "collaboration_request_invalid")
        messages = [e for e in self.checked(self.get(url))['events'] if e['kind']=='message']
        self.assertEqual([(e['mentions'], e['data']['wake_policy']) for e in messages], [([], 'all'), ([], 'sync')])

    def test_room_messages_and_management_reach_real_domain(self):
        participants = self.checked(self.get("/participants"))["participants"]
        self.assertIn("parent_model", [participant["participant_ref"] for participant in participants])

        created = self.create()
        room_id = created["room_id"]
        url = f"/rooms/{room_id}"
        self.assertEqual(self.create(), {**created, "duplicate": True})
        self.checked(self.post("/rooms", request_id="create-one", title="same key, different title"), 409,
                     "request_id_conflict")

        common = {"expected_revision": created["revision"]}
        self.checked(self.post(url + "/action", request_id="announce", action="set_announcement",
                               announcement="第一次公告", **common))
        self.checked(self.post(url + "/members", request_id="stale-invite", participants=["parent_model"], **common),
                     409, "room_revision_conflict")
        detail = self.checked(self.get(url))
        self.assertEqual(detail["room"]["announcement"], "第一次公告")
        self.checked(self.post(url + "/members", request_id="invite", participants=["parent_model"],
                               expected_revision=detail["room"]["revision"]))

        detail = self.checked(self.get(url))
        member = next(item for item in detail["members"] if item["participant_ref"] == "parent_model")
        write = {"request_id": "same-message", "body": "一条中文消息", "mentions": [member["membership_id"]]}
        posted = self.checked(self.post(url + "/messages", **write))
        self.assertEqual([receipt["status"] for receipt in posted["wakes"]], ["pending"])
        self.assertTrue(str(posted["wakes"][0]["wake_id"]).startswith("rwake_"))
        self.assertEqual(self.checked(self.post(url + "/messages", **write)), {**posted, "duplicate": True})

        # Explicit wake + GET /wakes polling
        woke = self.checked(self.post(url + "/wake", request_id="wake-1",
                                      membership_ids=[member["membership_id"]], order="serial", body="请发言"))
        self.assertEqual([receipt["status"] for receipt in woke["wakes"]], ["pending"])
        wakes_list = self.checked(self.get(url + "/wakes", after_seq=0))
        self.assertEqual(wakes_list["room_id"], room_id)
        self.assertEqual(len(wakes_list["wakes"]), 2)
        self.assertEqual(wakes_list["wakes"][0]["participant_ref"], "parent_model")
        page = self.checked(self.get(url + "/messages", after_seq=0))
        messages = [event for event in page["events"] if event["kind"] == "message"]
        self.assertEqual([(event["body"], event["mentions"]) for event in messages], [(write["body"], write["mentions"])])
        first = self.checked(self.get(url + "/messages", after_seq=0, limit=1))
        self.assertTrue(first["next_cursor"])
        continued = self.checked(self.get(url + "/messages", cursor=first["next_cursor"], limit=1))
        self.assertGreater(continued["events"][0]["seq"], first["events"][0]["seq"])

        detail = self.checked(self.get(url))
        self.checked(self.post(url + f"/members/{member['membership_id']}/remove", request_id="remove",
                               expected_revision=detail["room"]["revision"]))
        detail = self.checked(self.get(url))
        self.assertNotIn("parent_model", [item["participant_ref"] for item in detail["members"]])
        self.checked(self.post(url + "/action", request_id="archive", action="archive",
                               expected_revision=detail["room"]["revision"]))
        self.assertEqual(self.checked(self.get("/rooms"))["rooms"], [])
        archived = self.checked(self.get("/rooms", include_archived=True))["rooms"]
        self.assertEqual([(item["room_id"], item["status"]) for item in archived], [(room_id, "archived")])
        self.checked(self.post(url + "/messages", request_id="after-archive", body="已关闭"), 409, "room_closed")

        other = self.create(request_id="create-two")
        self.checked(self.post(f"/rooms/{other['room_id']}/action", request_id="dissolve", action="dissolve",
                               expected_revision=other["revision"]))

    def test_room_artifact_grant_and_download_route(self):
        from pathlib import Path
        from companion_v01.materials.references.transfer import ArtifactBroker

        with tempfile.TemporaryDirectory() as td:
            sample_file = Path(td) / "room_brief.txt"
            sample_file.write_text("room brief content", encoding="utf-8")
            engine = self.runtime.engine
            orig_resolver = getattr(engine, "resolve_desktop_pet_generated_file", None)
            orig_broker = getattr(engine, "artifact_broker", None)
            engine.artifact_broker = ArtifactBroker(instance_id="test", data_root=Path(td))
            engine.resolve_desktop_pet_generated_file = lambda *, profile_user_id, session_id, target: (
                ({"generated_handle": "gen_brief01", "output_title": "room_brief.txt", "mime_type": "text/plain"}, sample_file)
                if target == "gen_brief01"
                else (orig_resolver(profile_user_id=profile_user_id, session_id=session_id, target=target) if orig_resolver else None)
            )
            try:
                room = self.create(request_id="create-art")
                room_id = room["room_id"]
                posted = self.checked(self.post(
                    f"/rooms/{room_id}/messages",
                    request_id="post-art",
                    body="附件在这里",
                    artifact_handles=["gen_brief01"],
                ))
                self.assertEqual(len(posted["artifacts"]), 1)
                grant_ref = posted["artifacts"][0]["grant_ref"]
                self.assertEqual(posted["artifacts"][0]["name"], "room_brief.txt")
                self.assertNotIn(td, str(posted["artifacts"][0]))

                download = self.get(f"/rooms/{room_id}/resources/{grant_ref}/content")
                self.assertEqual(download.status_code, 200, download.text)
                self.assertEqual(download.headers.get("cache-control"), "no-store")
                self.assertEqual(download.headers.get("x-content-type-options"), "nosniff")
                self.assertIn("sandbox", download.headers.get("content-security-policy", ""))
                self.assertEqual(download.text, "room brief content")

                # Dissolving the room blocks subsequent downloads.
                self.checked(self.post(f"/rooms/{room_id}/action", request_id="diss-art", action="dissolve",
                                       expected_revision=posted["revision"]))
                blocked = self.get(f"/rooms/{room_id}/resources/{grant_ref}/content")
                self.checked(blocked, 403, "room_artifact_forbidden")
            finally:
                if orig_resolver is None:
                    delattr(engine, "resolve_desktop_pet_generated_file")
                else:
                    engine.resolve_desktop_pet_generated_file = orig_resolver
                if orig_broker is None:
                    delattr(engine, "artifact_broker")
                else:
                    engine.artifact_broker = orig_broker

    def test_p2p_index_paging_and_cross_scope_missing_detail(self):
        from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope

        refs = self.runtime.conversation_refs
        index = self.runtime.collaboration.p2p
        ref = refs.issue_desktop(profile_user_id="master", session_id=IDENTITY["user_id"],
                                 character_pack_id=IDENTITY["character_pack_id"], owner_private=True)
        scope = AgentMessageScope("master", IDENTITY["user_id"], IDENTITY["character_pack_id"],
                                  channel="desktop_pet", conversation_ref=ref)
        for count in range(2):
            request = AgentMessageRequest(f"msg_{count:032x}", "parent_model", "parent_model", "subagent",
                f"历史正文{count}", scope, recipient_agent_id="subagent_" + "a" * 32, disposition="memory_only")
            added = index.record_accepted(request, {"event_type": "agent.message", "source": "host.agent_messages", "data": {
                "message_id": request.message_id, "agent_sender": request.sender, "agent_sender_id": request.sender_id,
                "agent_recipient": request.recipient, "agent_recipient_id": request.recipient_agent_id,
                "body": request.body, "reply_to": "", "agent_sender_name": "角色", "agent_recipient_name": "工作会话",
            }}, {"ok": True, "status": "recorded"})
            self.assertTrue(added)

        threads = self.checked(self.get("/p2p/threads"))["threads"]
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0]["message_count"], 2)
        thread_ref = threads[0]["thread_ref"]
        page = self.checked(self.get("/p2p/messages", thread_ref=thread_ref, limit=1))
        self.assertEqual(len(page["messages"]), 1)
        latest = page["messages"][0]
        older = self.checked(self.get("/p2p/messages", thread_ref=thread_ref,
                                     before_id=page["next_before_id"]))["messages"]
        self.assertEqual(len(older), 1)
        self.assertLess(older[0]["id"], latest["id"])
        increment = self.checked(self.get("/p2p/messages", thread_ref=thread_ref, after_id=older[0]["id"]))
        self.assertEqual([item["id"] for item in increment["messages"]], [latest["id"]])

        url = f"/p2p/messages/{latest['message_ref']}"
        self.assertEqual(self.checked(self.get(url))["message"]["body"], "历史正文1")
        self.assertEqual(self.checked(self.get("/p2p/threads", user_id="desk-two"))["threads"], [])
        self.checked(self.get(url, user_id="desk-two"), 404, "p2p_message_not_found")
        self.checked(self.get("/p2p/messages/not-a-ref"), 422, "p2p_message_ref_invalid")
        self.checked(self.get("/p2p/messages", before_id=100, after_id=0), 422, "p2p_range_invalid")


if __name__ == "__main__":
    unittest.main()
