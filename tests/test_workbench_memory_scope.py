"""Exercise desktop Journal HTTP auth and real conversation authorization in isolation."""
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from companion_v01.channels.desktop.workbench.memory_scope import JournalReadError, journal_context
from companion_v01.channels.desktop.workbench.memory_requests import resolve_requested_memories
from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.memcore_integration.retrieval.access import MemoryReadPolicy
from companion_v01.memcore_integration.retrieval.navigation import MemcoreTimelineToolService
from tests.test_memcore_retention_anchor_slice import _manager
from tests import test_workbench_sessions as fixtures


class WorkbenchMemoryScopeTests(IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    get = fixtures.WorkbenchSessionTests.get
    post = fixtures.WorkbenchSessionTests.post

    async def asyncSetUp(self):
        await fixtures.WorkbenchSessionTests.asyncSetUp(self)
        self.identity["real_user_id"] = "master"
        self.scope = self.workbench.scope(self.identity)
        self.cross_enabled = True
        self.private_policy = OwnerPrivateSessionPolicy(enabled=True, master_qq="12345", references=self.refs,
                                                        manager=None, store=self.engine.store)
        self.policy = MemoryReadPolicy(store=self.engine.store, bot_id="one", master_qq="12345",
            enabled=lambda: self.cross_enabled, resolve_origin=self.refs.resolve, key=b"f" * 32,
            private_policy=self.private_policy)
        self.engine.memory_read_policy = self.policy
        self.engine.memcore_manager = SimpleNamespace(enabled=True, available=True)
        for group, character, metadata in ((100, "cecilia", {"client_mode": "qq_text"}),
            (200, "cecilia", {}), (300, "other", {"client_mode": "qq_text"})):
            identity = f"qq_group_shared_{group}"
            self.engine.store.add_message(profile_user_id=identity, session_id=identity, character_pack_id=character,
                role="user", content="fixture", memory_metadata=metadata, index_in_vector=False)

    async def test_role_lists_real_private_alias_and_only_authorized_groups(self):
        result = await self.get("/memory/conversations", _memory_qq_ref="ignored")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), {"ok": True, "status": "ready", "items": [
            {"conversation": "current", "display_name": "主人私聊", "current": True},
            {"conversation": "group:100", "display_name": "QQ群 100", "current": False},
        ]})
        context = journal_context(self.workbench, self.scope, "")
        target, _, error = self.policy.prepare(context=context, call={"conversation": "current"}, tool="browse_memory")
        self.assertIsNone(error)
        self.assertEqual((target.profile_user_id, target.session_id), ("master", "master"))
        self.assertEqual(len((await self.get("/memory/conversations", real_user_id="owner")).json()["items"]), 1)
        self.cross_enabled = False
        self.assertEqual(len((await self.get("/memory/conversations")).json()["items"]), 1)
        for profile, session in (("qq_group_shared_100", "qq_group_shared_100"), ("qq_123", "qq_pri_123")):
            self.assertEqual((await self.get("/memory/conversations", user_id=session, real_user_id=profile)).status_code, 400)
        self.engine.memcore_manager.enabled = False
        self.assertEqual((await self.get("/memory/conversations")).json(), {"ok": True, "status": "unavailable", "items": []})

    async def test_agent_has_current_only_and_isolated_identity(self):
        response = await self.post("/sessions", name="Archive Agent", request_id="journal-agent")
        agent = response.json()["agent_id"]
        result = await self.get("/memory/conversations", agent_id=agent)
        self.assertEqual(result.json(), {"ok": True, "status": "ready", "items": [
            {"conversation": "current", "display_name": "Archive Agent", "current": True},
        ]})
        context = journal_context(self.workbench, self.scope, agent)
        self.assertEqual(context.request_context, {})
        self.assertEqual(context.memory_coordinates, {"profile_user_id": agent, "session_id": agent, "character_pack_id": ""})
        self.assertEqual((await self.get("/memory/cards", agent_id=agent, conversation="group:100")).status_code, 403)
        for conversation in ("master", "group:100"):
            result = await self.get("/memory/cards", agent_id=agent, conversation=conversation, match_scope="summary", q="x")
            self.assertEqual((result.status_code, result.json()), (403, {"detail": "conversation_forbidden"}))
        self.assertEqual((await self.get("/memory/conversations", agent_id=agent, user_id="another")).status_code, 404)

    async def test_summary_scope_validation_and_master_authorization(self):
        invalid = await self.get("/memory/cards", match_scope="unknown")
        self.assertEqual((invalid.status_code, invalid.json(), invalid.headers["cache-control"]),
                         (400, {"detail": "invalid_match_scope"}, "no-store"))
        manager = _manager(self.enterContext(TemporaryDirectory()))
        self.addCleanup(manager.close)
        service = MemcoreTimelineToolService(legacy_service=None, memcore_manager=manager)
        master = manager._get_system(profile_user_id="master", session_id="master", character_pack_id="cecilia",
                                     warm_index=False)
        master.store.add_summary(namespace=master.namespace, record={"summary_id": "master-summary",
            "timestamp": 200, "memory_title": "Bookmark test", "diary_summary": "Test summary"})
        with patch.object(self.engine, "_build_memory_timeline_tool_service", return_value=service, create=True), \
             patch.object(self.policy, "prepare", wraps=self.policy.prepare) as prepare:
            for conversation in ("current", "master", "group:100"):
                result = await self.get("/memory/cards", conversation=conversation, match_scope="summary", q="bookmark")
                self.assertEqual(result.status_code, 200, result.json())
                self.assertEqual(result.json()["conversation"], conversation)
                self.assertEqual([card["memory_id"] for card in result.json()["cards"]],
                                 ["master-summary"] if conversation != "group:100" else [])
            self.assertEqual(prepare.call_count, 3)
            self.assertEqual(resolve_requested_memories(self.workbench, self.scope, "", [{
                "conversation": "master", "memory_id": "master-summary"}])[0]["title"], "Bookmark test")
            self.assertEqual((await self.get("/memory/cards", conversation="master", match_scope="full")).status_code, 400)
            self.assertEqual((await self.get("/memory/cards", conversation="group:200", match_scope="summary")).status_code, 403)

    async def test_four_exact_get_routes_use_auth_no_store_and_forward_only_named_options(self):
        prefix = "/api/bots/one/workbench/memory/"
        selector = {"agent_id": "fixture", "conversation": "group:100", "memory_id": "ecard", "cursor": "fixture"}
        with patch("companion_v01.routes.workbench.read_cards", return_value={"ok": True}) as cards, \
             patch("companion_v01.routes.workbench.read_card", return_value={"ok": True}) as card, \
             patch("companion_v01.routes.workbench.read_sources", return_value={"ok": True}) as sources:
            for path in ("conversations", "cards", "card", "sources"):
                rejected = await self.client.get(prefix + path, params={**self.identity, **selector})
                self.assertIn(rejected.status_code, (401, 403))
                self.assertEqual((await self.client.post(prefix + path, json=self.identity, headers=self.headers)).status_code, 405)
                response = await self.get("/memory/" + path, **(selector if path != "conversations" else {}))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(cards.call_args.kwargs, {"conversation": "group:100", "node_type": None,
                "date_from": None, "date_to": None, "q": None, "page_size": None, "cursor": "fixture", "match_scope": "full"})
            self.assertEqual(card.call_args.kwargs, {"conversation": "group:100", "memory_id": "ecard"})
            self.assertEqual(sources.call_args.kwargs, {"conversation": "group:100", "memory_id": "ecard",
                "page_size": None, "cursor": "fixture"})
            cards.side_effect = JournalReadError(403, "conversation_forbidden")
            forbidden = await self.get("/memory/cards")
            self.assertEqual((forbidden.status_code, forbidden.json(), forbidden.headers["cache-control"]),
                             (403, {"detail": "conversation_forbidden"}, "no-store"))

        base = "http://test"
        for method, path in (("POST", prefix + "cards"), ("GET", prefix + "internal"), ("GET", prefix + "cards/extra"),
                             ("GET", prefix.replace("/one/", "/two/") + "cards")):
            request = SimpleNamespace(method=method, url=SimpleNamespace(path=path, scheme="http"),
                headers=self.client.build_request(method, base + path, headers=self.headers).headers, scope={}, client=None)
            self.assertFalse(self.auth.authorize(request).ok)
