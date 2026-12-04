"""Tests for built-in tool:agent_room, dynamic active-room native exposure, and delta note calibration."""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope, TurnRequest
from companion_v01.agent.loop.room_deltas import _DELIVERY_NOTE
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.collaboration.models import Principal
from companion_v01.collaboration.routing import RoomWakeRoute
from companion_v01.collaboration.service import CollaborationService
from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.prompts.context.tool_context import ToolContext
from companion_v01.store.core import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.definitions.rooms import AGENT_ROOM_TOOL_SPEC
from companion_v01.tools.exposure.initial import initial_exposure_mode
from companion_v01.tools.exposure.modules import build_default_modules
from companion_v01.tools.exposure.projection import freeze_for_projection
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.exposure.session_preferences import update_session_preferences
from companion_v01.tools.handlers.rooms import AgentRoomToolHandler
from companion_v01.tools.scheduling.parameters import DIRECT_TASK_TOOLS


class _FakeMemCoreSnapshotManager:
    retrieval_mode = "hybrid"

    def __init__(self) -> None:
        self.snapshots: dict[tuple[str, int], dict] = {}

    def resolve_tool_exposure_snapshot(self, *, snapshot, scope, compaction_generation, **_kwargs):
        key = (scope, int(compaction_generation))
        if key not in self.snapshots:
            self.snapshots[key] = json.loads(json.dumps(snapshot))
            status = "created"
        else:
            status = "reused"
        return {
            "ok": True,
            "status": status,
            "compaction_generation": int(compaction_generation),
            "publication_source_id": f"src_{compaction_generation}",
            "snapshot": json.loads(json.dumps(self.snapshots[key])),
        }


class _ToolTestEngine:
    def __init__(self, base_dir: Path, *, shared_private: bool = False) -> None:
        self.base_dir = base_dir
        self.capability_config_base_dir = base_dir / "config"
        self.capability_config_base_dir.mkdir(parents=True, exist_ok=True)
        self.store = MemoryStore(base_dir)
        self.job_store = HostJobStore(self.store.db_path)
        self.host_subagent_jobs = type("Jobs", (), {"store": self.job_store})()
        self.refs = ConversationReferenceAuthority(base_dir / "conv_ref.key", instance_id="bot-1")
        self.collaboration = CollaborationService(
            self.store.db_path,
            bot_id="bot-1",
            engine=self,
            store=self.store.collaboration_store,
            reference_resolver=self.refs.resolve,
        )
        self.owner_private_policy = OwnerPrivateSessionPolicy(
            store=self.store,
            references=self.refs,
            manager=None,
            enabled=shared_private,
            master_qq="10001" if shared_private else "",
        )
        self.registry = CapabilityRegistry()
        self.tool_handlers = {"agent_room": AgentRoomToolHandler(engine=self)}
        self.memcore_manager = _FakeMemCoreSnapshotManager()

    def _resolve_client_protocol_context(self, payload):
        mode = ClientMode(payload.get("client_mode") or "desktop_pet")
        return ClientProtocolContext(effective_mode=mode, requested_mode=mode)

    def _resolve_turn_speaker_identity(self, _client, character):
        return {"assistant_name": "塞西莉亚" if character == "cecilia" else character}

    def _resolve_capability_selection(
        self,
        *,
        client_context,
        profile_user_id,
        session_id,
        domain_profile_id="companion",
        intent_text="",
        authorization_profile_user_id="",
        character_pack_id="",
        prompt_skill_sample=None,
    ):
        return resolve_capability_selection(
            self,
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
            domain_profile_id=domain_profile_id,
            intent_text=intent_text,
            authorization_profile_user_id=authorization_profile_user_id,
            character_pack_id=character_pack_id,
            prompt_skill_sample=prompt_skill_sample,
        )


def _seed_subagent(job_store: HostJobStore, agent_id: str, label: str = "架构助手") -> None:
    res = job_store.create(
        owner=HostJobOwner("master", "desk-1"),
        capability_source="subagent_session",
        capability_id="register_subagent",
        idempotency_key=f"seed:{agent_id}",
        argument_fingerprint=agent_id,
        payload={"child_session_id": agent_id, "label": label, "working_directory": "."},
        character_pack_id="cecilia",
        channel="desktop_pet",
        delivery_target="",
        completion_mode="silent",
        memory_mode="current_turn",
    )
    assert res["ok"], res


class AgentRoomToolAndExposureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = _ToolTestEngine(Path(self.tmp.name))
        self.handler = self.engine.tool_handlers["agent_room"]
        self.desktop_ref = self.engine.refs.issue_desktop(
            profile_user_id="master",
            session_id="desk-1",
            character_pack_id="cecilia",
            owner_private=True,
        )
        self.qq_ref = self.engine.refs.issue_qq(
            profile_user_id="master",
            session_id="master",
            character_pack_id="cecilia",
            user_id=10001,
        )
        self.agent_id = "subagent_" + "a" * 32
        _seed_subagent(self.engine.job_store, self.agent_id, "前端专家")
        self.human = Principal("bot-1", "master", "desk-1", "cecilia", "human")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _role_ctx(self, inv: str = "inv-1", *, client_mode: str = "desktop_pet", ref: str | None = None,
                  extra_req: dict | None = None) -> ToolExecutionContext:
        req_ctx = {"_memory_desktop_ref": self.desktop_ref if ref is None else ref}
        if extra_req:
            req_ctx.update(extra_req)
        return ToolExecutionContext(
            profile_user_id="master",
            session_id="desk-1",
            now_ts=1700000000,
            visual_payload={},
            character_pack_id="cecilia",
            current_user_source_id="src-1",
            client_mode=client_mode,
            request_context=req_ctx,
            invocation_id=inv,
        )

    def _subagent_ctx(self, inv: str = "inv-sub-1") -> ToolExecutionContext:
        scope = AgentSessionScope(
            agent_id=self.agent_id,
            label="前端专家",
            parent_profile_user_id="master",
            parent_session_id="desk-1",
            parent_character_pack_id="cecilia",
            conversation_ref=self.desktop_ref,
            run_id="job_run_1",
        )
        return ToolExecutionContext(
            profile_user_id="master",
            session_id="desk-1",
            now_ts=1700000000,
            visual_payload={},
            character_pack_id="cecilia",
            current_user_source_id="src-sub-1",
            client_mode="desktop_pet",
            request_context={},
            invocation_id=inv,
            agent_session=scope,
        )

    def test_canonical_spec_registration_and_delta_note_calibration(self):
        self.assertIs(TOOL_SPEC_BY_TYPE["agent_room"], AGENT_ROOM_TOOL_SPEC)
        self.assertIn("agent_room", DIRECT_TASK_TOOLS)
        self.assertEqual(initial_exposure_mode("agent_room"), "on_demand")
        room_modules = [m for m in build_default_modules() if "agent_room" in m.tools]
        self.assertEqual(len(room_modules), 1)
        self.assertEqual(room_modules[0].modes, (ClientMode.DESKTOP_PET,))
        self.assertEqual(self.handler.capability_status(client_mode="desktop_pet")["offered"], True)
        self.assertEqual(self.handler.capability_status(client_mode="qq_text")["offered"], False)
        # Verify calibrated _DELIVERY_NOTE removes over-broad quoting ban and points to agent_room(action="post").
        self.assertNotIn("Do not quote private room contents", _DELIVERY_NOTE)
        self.assertIn('agent_room', _DELIVERY_NOTE)
        self.assertIn('post', _DELIVERY_NOTE)

    def test_post_normalization_keeps_optional_reply_omitted_and_is_idempotent(self):
        call = {"type": "agent_room", "action": "post", "room_id": "room_fixture", "body": "fixture"}
        for extra in ({}, {"finish_turn": True}, {"mentions": ["rmember_fixture"]}, {"reply_to_seq": 2}):
            with self.subTest(extra=extra):
                normalized = self.handler.normalize_call({**call, **extra})
                self.assertIsNotNone(normalized)
                self.assertEqual(self.handler.normalize_call(normalized), normalized)
                self.assertEqual("reply_to_seq" in normalized, "reply_to_seq" in extra)
        self.assertIsNotNone(self.handler.argument_error({**call, "reply_to_seq": None}))

    def test_member_posts_broadcast_without_synthetic_mentions(self):
        def call(action, key, **args):
            result = self.handler.execute(call={"type": "agent_room", "action": action, **args}, context=self._role_ctx(key)).capability_result
            self.assertFalse(result.is_error, result.reason)
            return result.value
        room = call("create", "group", title="handoff", participants=["human", self.agent_id])["room_id"]
        members = call("info", "members", room_id=room)["members"]
        human = next(m['membership_id'] for m in members if m['participant_ref']=='human')
        child = next(m['membership_id'] for m in members if m['participant_ref']==self.agent_id)
        def send(key, **args):
            return call('post', key, room_id=room, body='note', **args).get('wakes', [])
        self.assertEqual(send('default'), [])
        self.assertEqual([w['membership_id'] for w in send('broadcast', wake_policy='all')], [child])
        self.assertEqual([(w['membership_id'], w['status']) for w in send('mention', wake_policy='all', mentions=[human])], [(human,'not_requested')])
        self.assertEqual([w['membership_id'] for w in send('mention-wins', wake_policy='sync', mentions=[child])], [child])
        self.assertIsNotNone(self.handler.argument_error({'type':'agent_room','action':'post','body':'hi','wake_policy':'wrong'}))

    def test_all_11_actions_validation_finish_turn_and_qq_fail_closed(self):
        # Argument validation checks
        self.assertTrue(self.handler.argument_error({"type": "agent_room", "action": "read", "room_id": "r1",
                                                     "cursor": "c", "after_seq": 0}))
        self.assertTrue(self.handler.argument_error({"type": "agent_room", "action": "list", "finish_turn": True}))
        self.assertTrue(self.handler.argument_error({"type": "agent_room", "action": "post", "room_id": "r1", "body": "   "}))
        self.assertTrue(self.handler.argument_error({"type": "agent_room", "action": "wake", "room_id": "r1"}))

        # QQ fail-closed rejection (both qq_text mode and leaked qq_ref)
        qq_res = self.handler.execute(
            call={"type": "agent_room", "action": "list"},
            context=self._role_ctx("inv-qq", client_mode="qq_text", ref=""),
        )
        self.assertTrue(qq_res.capability_result.is_error)
        self.assertEqual(qq_res.capability_result.reason, "collaboration_desktop_only")

        qq_leak = self.handler.execute(
            call={"type": "agent_room", "action": "list"},
            context=self._role_ctx("inv-qq-2", extra_req={"_memory_qq_ref": self.qq_ref}),
        )
        self.assertTrue(qq_leak.capability_result.is_error)
        self.assertEqual(qq_leak.capability_result.reason, "collaboration_desktop_only")

        # 1. create (by parent_model)
        created = self.handler.execute(
            call={"type": "agent_room", "action": "create", "title": "协作讨论室", "announcement": "初始公告",
                  "participants": ["human"]},
            context=self._role_ctx("inv-create"),
        )
        self.assertFalse(created.capability_result.is_error)
        room_id = created.capability_result.value["room_id"]
        rev = created.capability_result.value["revision"]

        # 2. list
        listed = self.handler.execute(call={"type": "agent_room", "action": "list"}, context=self._role_ctx("inv-list"))
        self.assertEqual([r["room_id"] for r in listed.capability_result.value["rooms"]], [room_id])

        # 3. set_announcement
        ann = self.handler.execute(
            call={"type": "agent_room", "action": "set_announcement", "room_id": room_id,
                  "expected_revision": rev, "announcement": "更新后的公告"},
            context=self._role_ctx("inv-ann"),
        )
        self.assertFalse(ann.capability_result.is_error)
        rev = ann.capability_result.value["revision"]

        # 4. invite subagent
        inv_res = self.handler.execute(
            call={"type": "agent_room", "action": "invite", "room_id": room_id,
                  "expected_revision": rev, "participants": [self.agent_id]},
            context=self._role_ctx("inv-invite"),
        )
        self.assertFalse(inv_res.capability_result.is_error)
        rev = inv_res.capability_result.value["revision"]

        # 5. info
        info = self.handler.execute(call={"type": "agent_room", "action": "info", "room_id": room_id},
                                    context=self._role_ctx("inv-info"))
        members = info.capability_result.value["members"]
        sub_member = next(m for m in members if m["participant_ref"] == self.agent_id)
        role_member = next(m for m in members if m["participant_ref"] == "parent_model")

        # 6. wake (serial)
        wake_res = self.handler.execute(
            call={"type": "agent_room", "action": "wake", "room_id": room_id,
                  "membership_ids": [sub_member["membership_id"], role_member["membership_id"]],
                  "order": "serial", "body": "请依次汇报"},
            context=self._role_ctx("inv-wake"),
        )
        self.assertFalse(wake_res.capability_result.is_error)
        wake_receipts = wake_res.capability_result.value["wakes"]
        self.assertEqual(wake_receipts[0]["status"], "pending")
        self.assertEqual(wake_receipts[1]["status"], "skipped_self")

        # 7. post with finish_turn=True (subagent replies to role)
        post_res = self.handler.execute(
            call={"type": "agent_room", "action": "post", "room_id": room_id,
                  "body": "架构方案已就绪", "mentions": [role_member["membership_id"]], "finish_turn": True},
            context=self._subagent_ctx("inv-post"),
        )
        self.assertFalse(post_res.capability_result.is_error)
        self.assertFalse(post_res.followup.requires_model)
        self.assertEqual(post_res.followup.reason, "direct_completion_allowed")
        self.assertEqual(post_res.capability_result.value["wakes"][0]["status"], "pending")

        # 8. read
        read_res = self.handler.execute(
            call={"type": "agent_room", "action": "read", "room_id": room_id, "after_seq": 0},
            context=self._role_ctx("inv-read"),
        )
        bodies = [e["body"] for e in read_res.capability_result.value["events"] if "body" in e]
        self.assertEqual(bodies, ["架构方案已就绪"])

        # 9. remove subagent
        info2 = self.handler.execute(call={"type": "agent_room", "action": "info", "room_id": room_id},
                                     context=self._role_ctx("inv-info-2"))
        rev = info2.capability_result.value["room"]["revision"]
        rem_res = self.handler.execute(
            call={"type": "agent_room", "action": "remove", "room_id": room_id,
                  "expected_revision": rev, "membership_id": sub_member["membership_id"]},
            context=self._role_ctx("inv-rem"),
        )
        self.assertFalse(rem_res.capability_result.is_error)
        rev = rem_res.capability_result.value["revision"]

        # 10. archive -> then post with finish_turn=True must FAIL and REQUIRE model follow-up
        arch_res = self.handler.execute(
            call={"type": "agent_room", "action": "archive", "room_id": room_id, "expected_revision": rev},
            context=self._role_ctx("inv-arch"),
        )
        self.assertFalse(arch_res.capability_result.is_error)
        failed_post = self.handler.execute(
            call={"type": "agent_room", "action": "post", "room_id": room_id,
                  "body": "归档后不应成功", "finish_turn": True},
            context=self._role_ctx("inv-post-fail"),
        )
        self.assertTrue(failed_post.capability_result.is_error)
        self.assertIn(failed_post.capability_result.reason, {"room_closed", "room_not_found"})
        # Error always returns for follow-up even when finish_turn=True!
        self.assertTrue(failed_post.followup.requires_model)

        # 11. dissolve (new room)
        created2 = self.handler.execute(
            call={"type": "agent_room", "action": "create", "title": "临时房间"},
            context=self._role_ctx("inv-create-2"),
        )
        room2 = created2.capability_result.value["room_id"]
        diss_res = self.handler.execute(
            call={"type": "agent_room", "action": "dissolve", "room_id": room2,
                  "expected_revision": created2.capability_result.value["revision"]},
            context=self._role_ctx("inv-diss"),
        )
        self.assertFalse(diss_res.capability_result.is_error)

    def test_dynamic_exposure_on_demand_active_room_promotion_and_override_precedence(self):
        client_ctx = ClientProtocolContext(effective_mode=ClientMode.DESKTOP_PET, requested_mode=ClientMode.DESKTOP_PET)
        env = type("Env", (), {
            "client_context": client_ctx,
            "domain_profile": type("Dom", (), {"id": "companion"})(),
            "tool_capability_available": True,
        })()

        def make_request(*, room_wake: dict | None = None, payload_extra: dict | None = None):
            payload = {"_memory_desktop_ref": self.desktop_ref}
            if room_wake is not None:
                payload["_room_wake"] = room_wake
            if payload_extra:
                payload.update(payload_extra)
            req = TurnRequest(
                mode="desktop_pet",
                payload=payload,
                client_context=client_ctx,
                user_message="你好",
                now_ts=1700000000,
                date_label="2026-11-28",
                time_of_day="晚上",
                prompt_scope="desktop",
                turn_control_id="ctrl-1",
                plugin_external_event=None,
            )
            # Attach attributes read by ToolContextController.resolve_current_selection
            return type("ReqProxy", (), {
                "payload": req.payload,
                "client_context": req.client_context,
                "user_message": req.user_message,
                "profile_user_id": "master",
                "session_id": "desk-1",
                "character_pack_id": "cecilia",
                "authorization_profile_user_id": "master",
                "agent_config": None,
                "request_projection_state": {},
                "tool_coordinates": {"profile_user_id": "master", "session_id": "desk-1", "character_pack_id": "cecilia"},
            })()

        # 1. No active rooms -> default on_demand (NOT in schema_tool_names)
        req1 = make_request()
        sel1 = ToolContext.resolve_current_selection(self.engine, req1, env)
        self.assertEqual(sel1.exposure_modes["agent_room"], "on_demand")
        self.assertNotIn("agent_room", sel1.schema_tool_names)
        # Freeze Turn 1 baseline snapshot in compaction_generation=0
        frozen1, _, _ = freeze_for_projection(
            self.engine, sel1, {"compaction_generation": 0},
            plugin_blocks=(), profile_user_id="master", session_id="desk-1",
            character_pack_id="cecilia", client_mode="desktop_pet",
            domain_profile_id="companion", authorization_profile_user_id="master",
        )
        self.assertNotIn("agent_room", frozen1.schema_tool_names)

        # 2. Room wake promotes to resident even before membership query
        req_wake = make_request(room_wake={"wake_id": "rwake_1", "room_id": "room_1"})
        sel_wake = ToolContext.resolve_current_selection(self.engine, req_wake, env)
        self.assertEqual(sel_wake.exposure_modes["agent_room"], "resident")
        self.assertIn("agent_room", sel_wake.schema_tool_names)

        # 3. Join an active room -> new turn auto-promotes to resident AND breaks through Turn 1's on_demand snapshot!
        self.engine.collaboration.create_room(
            self.human, request_id="r-create", title="核心讨论", participants=["parent_model"],
        )
        req2 = make_request()
        sel2 = ToolContext.resolve_current_selection(self.engine, req2, env)
        self.assertEqual(sel2.exposure_modes["agent_room"], "resident")
        self.assertIn("agent_room", sel2.schema_tool_names)
        frozen2, _, _ = freeze_for_projection(
            self.engine, sel2, {"compaction_generation": 0},
            plugin_blocks=(), profile_user_id="master", session_id="desk-1",
            character_pack_id="cecilia", client_mode="desktop_pet",
            domain_profile_id="companion", authorization_profile_user_id="master",
            auto_promoted_tools=("agent_room",),
        )
        self.assertIn("agent_room", frozen2.schema_tool_names)
        self.assertEqual(frozen2.exposure_modes["agent_room"], "resident")
        # Turn 1's already-frozen selection object was NEVER mutated mid-turn!
        self.assertNotIn("agent_room", frozen1.schema_tool_names)

        # 4. Explicit manage_tool_exposure override wins over active-room auto-promotion!
        update_session_preferences(
            base_dir=self.engine.capability_config_base_dir,
            profile_user_id="master",
            memory_coordinates={"profile_user_id": "master", "session_id": "desk-1", "character_pack_id": "cecilia"},
            action="set",
            capability_ids=["tool:agent_room"],
            mode="catalog_only",
        )
        sel3 = ToolContext.resolve_current_selection(self.engine, make_request(), env)
        self.assertEqual(sel3.exposure_modes["agent_room"], "catalog_only")
        self.assertNotIn("agent_room", sel3.schema_tool_names)

    def test_owner_private_shared_desktop_works_while_qq_stays_blocked(self):
        shared_engine = _ToolTestEngine(Path(self.tmp.name) / "shared", shared_private=True)
        handler = shared_engine.tool_handlers["agent_room"]
        desk_ref = shared_engine.refs.issue_desktop(
            profile_user_id="master", session_id="desk-main", character_pack_id="cecilia", owner_private=True,
        )
        human = Principal("bot-1", "master", "desk-main", "cecilia", "human")
        room = shared_engine.collaboration.create_room(
            human, request_id="r1", title="共享记忆测试", participants=["parent_model"],
        )["room_id"]
        # Even when MemCore coordinates use the shared owner_private alias, desktop signed ref resolves physical desktop!
        ctx = ToolExecutionContext(
            profile_user_id="owner_private_alias",
            session_id="owner_private_session",
            now_ts=1700000000,
            visual_payload={},
            character_pack_id="cecilia",
            current_user_source_id="src-shared-1",
            client_mode="desktop_pet",
            request_context={"_memory_desktop_ref": desk_ref},
            invocation_id="inv-shared-1",
        )
        res = handler.execute(call={"type": "agent_room", "action": "list"}, context=ctx)
        self.assertFalse(res.capability_result.is_error)
        self.assertEqual([r["room_id"] for r in res.capability_result.value["rooms"]], ["room1"])
        self.assertNotIn(room, res.followup_context)

    def test_alias_stability_migration_scope_and_idempotency(self):
        service = self.engine.collaboration
        def tool(action, context=None, **args):
            return self.handler.execute(call={"type": "agent_room", "action": action, **args},
                                        context=context or self._role_ctx()).capability_result
        for i in range(3):
            service.create_room(self.human, title="同名", participants=[] if i == 1 else ["parent_model"],
                                request_id=f"create-{i}")
        physical = service.list_rooms(self.human)["rooms"]
        first = physical[-1]["room_id"]
        # Simulate an old installation, with no aliases or trigger, then reopen the DB.
        with service.store.write() as conn:
            conn.executescript("DROP TRIGGER assign_room_short_number; DROP TABLE room_aliases;")
        MemoryStore(Path(self.tmp.name))
        self.assertEqual({r["room_id"] for r in tool("list").value["rooms"]}, {"room1", "room3"})
        receipt = tool("post", room_id="room1", body="a", request_id="one")
        self.assertEqual(set(receipt.value), {"room_id", "seq", "ok", "status"})
        self.assertTrue(tool("post", room_id=first, body="a", request_id="one").value["duplicate"])
        self.assertEqual(tool("list").value["rooms"][0]["room_id"], "room1")
        self.assertEqual(tool("info", room_id="room2").reason, "room_not_found")
        self.assertEqual(tool("post", room_id="room2", body="x").reason, "room_not_found")
        self.assertEqual(tool("archive", room_id="room3", expected_revision=1).reason, "room_management_forbidden")
        MemoryStore(Path(self.tmp.name))
        self.assertEqual(tool("info", room_id=first).value["room"]["room_id"], "room1")
        # Same public number in a different desktop space denotes only its local room.
        other = Principal("bot-1", "master", "another", "cecilia", "human")
        service.create_room(other, title="other", request_id="other", participants=["parent_model"])
        ref = self.engine.refs.issue_desktop(profile_user_id="master", session_id="another",
                                             character_pack_id="cecilia", owner_private=True)
        self.assertEqual(tool("info", self._role_ctx(ref=ref), room_id="room1").value["room"]["title"], "other")
        self.assertEqual(tool("info", self._role_ctx(ref=ref), room_id=first).reason, "room_not_found")

    def test_absent_wake_or_forged_wake_fails_closed_even_when_only_one_visible_room(self):
        room = self.engine.collaboration.create_room(self.human, request_id="single", title="one",
                                                      participants=["parent_model"])["room_id"]
        for extra in ({}, {"_room_wake": {"room_id": room}, "_room_wake_route": {"room_id": room},
                           "message": f"event.room.wake {room}"}):
            res = self.handler.execute(call={"type": "agent_room", "action": "post", "body": "no", "finish_turn": True},
                                       context=self._role_ctx(extra_req=extra))
            self.assertEqual(res.capability_result.reason, "room_target_required")
            self.assertIn("list", res.followup_context)
            self.assertTrue(res.followup.requires_model)
        self.assertEqual(self.engine.collaboration.list_rooms(self.human)["rooms"][0]["revision"], 1)

    def test_distinct_wakes_never_credit_another_post_and_legacy_mixed_run_needs_a_target(self):
        service = self.engine.collaboration
        def create(key):
            room = service.create_room(self.human, request_id=key, title="同名", participants=[self.agent_id])["room_id"]
            m = next(row["membership_id"] for row in service.get_room(self.human, room)["members"]
                     if row["participant_ref"] == self.agent_id)
            return room, m
        def wake(room, m, key, job):
            intent = service.wake_members(self.human, room, membership_ids=[m], request_id=key)["wakes"][0]["wake_id"]
            with service.store.write() as conn:
                conn.execute("UPDATE room_wakes SET state='admitted', job_or_item_id=? WHERE intent_id=?", (job, intent))
            return intent
        room, m = create("a")
        other, m2 = create("b")
        ctx = self._subagent_ctx()
        run_id = ctx.agent_session.run_id
        first = wake(room, m, "w1", run_id)
        second = wake(room, m, "w2", "job-other")
        cross = wake(other, m2, "w3", run_id)  # historical coalesced admission
        ctx = replace(ctx, request_context={"_room_wake_route": RoomWakeRoute(room, first, run_id)})
        def post(key, **args):
            return self.handler.execute(call={"type": "agent_room", "action": "post", "request_id": key,
                                              "body": key, **args}, context=ctx).capability_result
        self.assertEqual(post("ambiguous").reason, "room_wake_binding_ambiguous")
        self.assertEqual(post("cross", room_id="room2").value["room_id"], "room2")
        self.assertEqual(post("this", room_id="room1").value["room_id"], "room1")
        with service.store.read() as conn:
            flags = dict(conn.execute("SELECT intent_id, posted FROM room_wakes"))
        self.assertEqual(flags, {first: 1, second: 0, cross: 0})
        # Closing and rejoining may restore write permission, but not the old wake.
        service.remove_member(self.human, room, m, request_id="remove", expected_revision=service.get_room(self.human, room)["room"]["revision"])
        service.invite_members(self.human, room, participants=[self.agent_id], request_id="rejoin",
                               expected_revision=service.get_room(self.human, room)["room"]["revision"])
        self.assertEqual(post("stale").reason, "room_wake_binding_expired")
        self.assertEqual(post("explicit", room_id="room1").value["room_id"], "room1")


if __name__ == "__main__":
    unittest.main()
