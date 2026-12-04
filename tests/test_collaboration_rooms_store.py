from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.collaboration.models import CollaborationError
from companion_v01.collaboration.participants import NEXT_WORKING_REF_SQL, WORKING_PARTICIPANT_SQL
from companion_v01.collaboration.service import CollaborationService
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.store import MemoryStore
from companion_v01.store.collaboration import ROOM_EVENTS_SQL, ROOM_INBOX_SQL


class RoomsStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        # Upgrade a pre-feature database in place; opening it is not a backfill.
        path = base / "akane_memory_v01.db"
        conn = sqlite3.connect(path)
        try:
            conn.execute("CREATE TABLE previous_release (value TEXT)")
            conn.execute("INSERT INTO previous_release VALUES ('retained')")
            conn.commit()
        finally:
            conn.close()
        self.store = MemoryStore(base)
        self.jobs = HostJobStore(self.store.db_path)
        self.refs = ConversationReferenceAuthority(base / "ref.key", instance_id="test")
        self.service = CollaborationService(path, bot_id="one", store=self.store.collaboration_store,
                                             reference_resolver=self.refs.resolve)
        self.human = self.service.desktop_principal(SimpleNamespace(profile="master", session="desk", character="cecilia"))
        self.role = replace(self.human, participant_ref="parent_model")

    def _create(self, request_id="new", **kwargs):
        params = {"title": "整理提案", "participants": ["parent_model"], **kwargs}
        return self.service.create_room(self.human, request_id=request_id, **params)

    def _member(self, room):
        return self.service.get_room(self.human, room)["members"][1]["membership_id"]

    def _call_error(self, code, why, call, *args, **kwargs):
        with self.assertRaises(CollaborationError) as error:
            call(*args, **kwargs)
        self.assertEqual((error.exception.status_code, error.exception.reason), (code, why))

    def test_legacy_db_idempotency_cas_archive_and_no_idle_side_effects(self):
        first = self._create()
        self.assertTrue(self._create()["duplicate"])
        self.assertEqual(self._create()["room_id"], first["room_id"])
        self._call_error(409, "request_id_conflict", self._create, title="不同内容")
        room = first["room_id"]
        self._call_error(403, "room_management_forbidden", self.service.set_announcement,
                         self.role, room, request_id="not-owner", expected_revision=1, announcement="不能改")
        changed = self.service.set_announcement(self.human, room, request_id="edit", expected_revision=1,
                                                announcement="先讨论，之后再实现")
        self._call_error(409, "room_revision_conflict", self.service.dissolve_room, self.human, room,
                         request_id="old", expected_revision=1)
        post = self.service.post_message(self.human, room, request_id="post", body="开会了",
                                         mentions=[self._member(room)])
        self.assertEqual(len(post["wakes"]), 1)
        self.assertEqual(post["wakes"][0]["membership_id"], self._member(room))
        self.assertEqual(post["wakes"][0]["status"], "pending")
        self.assertTrue(str(post["wakes"][0]["wake_id"]).startswith("rwake_"))
        self.assertLess(changed["seq"], post["seq"])
        archive = self.service.archive_room(self.human, room, request_id="archive", expected_revision=post["revision"])
        self.assertEqual(self.service.list_rooms(self.human)["rooms"], [])
        self.assertEqual(self.service.list_rooms(self.human, include_archived=True)["rooms"][0]["status"], "archived")
        self._call_error(409, "room_closed", self.service.post_message, self.human, room,
                         request_id="too-late", body="不应写入")
        self.assertEqual(self.service.read_messages(self.human, room)["high_water_seq"], archive["seq"])
        terminal, = self.service.collect_room_deltas(self.role)
        self.assertTrue(terminal.terminal)
        self.assertEqual([event["kind"] for event in terminal.events], ["archived"])
        self.assertEqual(self.service.ack_room_deltas(self.role, [terminal]), 1)
        self.assertEqual(self.service.collect_room_deltas(self.role), [])
        with self.store.collaboration_store.read() as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(conn.execute("SELECT value FROM previous_release").fetchone()[0], "retained")
            self.assertIsNone(conn.execute("SELECT 1 FROM host_jobs LIMIT 1").fetchone())
            wake_row = conn.execute("SELECT state, reason FROM room_wakes WHERE intent_id=?",
                                    (post["wakes"][0]["wake_id"],)).fetchone()
            self.assertEqual((wake_row["state"], wake_row["reason"]), ("cancelled", "room_closed"))
            self.assertEqual(conn.execute("SELECT last_delivered_seq, close_ack FROM room_memberships "
                                          "WHERE membership_id=?", (terminal.membership_id,)).fetchone()[:], (1, 1))
        MemoryStore(self.store.base_dir)  # Reopen without resetting the application or any watermarks.
        self.assertEqual(self.service.ack_room_deltas(self.role, [terminal]), 0)

    def test_remove_rejoin_new_epoch_no_gap_even_with_stale_delivery_and_cursor(self):
        first = self._create()
        room = first["room_id"]
        member = self._member(room)
        stale = self.service.post_message(self.human, room, request_id="old-a", body="旧的积压正文")
        old_cursor = self.service.read_messages(self.role, room, limit=1)["next_cursor"]
        offered = self.service.collect_room_deltas(self.role)
        closed = self.service.remove_member(self.human, room, member, request_id="remove",
                                            expected_revision=stale["revision"])
        self.assertEqual(self.service.ack_room_deltas(self.role, offered), 0)
        self._call_error(404, "room_not_found", self.service.read_messages, self.role, room)
        gap = self.service.post_message(self.human, room, request_id="gap", body="离群期间绝不透露")
        self.assertEqual(gap['wakes'], [])
        self.service.invite_members(self.human, room, request_id="rejoin", expected_revision=gap["revision"],
                                    participants=["parent_model"])
        self.assertNotEqual(member, self._member(room))
        after = self.service.post_message(self.human, room, request_id="new-a", body="再次加入后")
        self.assertEqual([w['membership_id'] for w in after['wakes']], [self._member(room)])
        self._call_error(409, "room_membership_changed", self.service.read_messages, self.role, room, cursor=old_cursor)
        self._call_error(404, "room_reply_target_not_found", self.service.post_message, self.role, room,
                         request_id="bad-quote", body="引用离群正文", reply_to_seq=gap["seq"])
        deltas = self.service.collect_room_deltas(self.role)
        self.assertEqual([d.terminal for d in deltas], [True, False])
        self.assertEqual(deltas[0].through_seq, closed["seq"])
        self.assertEqual(deltas[1].through_seq, after["seq"])
        self.assertEqual([event["kind"] for d in deltas for event in d.events],
                         ["member_left", "member_joined", "message"])
        self.assertEqual([event["body"] for event in self.service.read_messages(self.role, room)["events"]],
                         ["", "再次加入后"])
        self.assertEqual(self.service.ack_room_deltas(self.role, deltas), 2)
        self.assertEqual(self.service.ack_room_deltas(self.role, deltas), 0)
        self.assertEqual(self.service.collect_room_deltas(self.role), [])

    def test_sync_retains_later_delivery_and_failed_broadcast_does_not_append(self):
        room = self._create()['room_id']
        sent = self.service.post_message(self.human, room, request_id='note', body='收工后再看', wake_policy='sync')
        self.assertEqual(sent['wakes'], [])
        self._call_error(404, 'room_member_not_found', self.service.post_message, self.human, room,
                         request_id='missing', body='错误点名不可退回全组', mentions=['missing'], wake_policy='all')
        later, = self.service.collect_room_deltas(self.role)
        self.assertEqual([e['body'] for e in later.events if e['kind']=='message'], ['收工后再看'])
        self.assertEqual(later.through_seq, sent['seq'])
        self.assertEqual(self.service.list_wakes(self.human, room)['wakes'], [])

    def test_quote_attribution_uses_viewer_epoch_not_page_start_or_authors_epoch(self):
        from companion_v01.collaboration.presentation import model_room_event
        room = self._create(participants=[])['room_id']
        old = self.service.post_message(self.human, room, request_id='old', body='before joining')
        self.service.invite_members(self.human, room, request_id='join', expected_revision=old['revision'], participants=['parent_model'])
        first = self.service.post_message(self.human, room, request_id='first', body='X'*160, reply_to_seq=old['seq'])
        second = self.service.post_message(self.human, room, request_id='next', body='new', reply_to_seq=first['seq'], mentions=[self._member(room)])
        view = self.service.read_messages(self.role, room, after_seq=old['seq'])['events']
        self.assertNotIn('reply_preview', view[-2])
        self.assertEqual(model_room_event(view[-2])['reply_to'], {'seq': old['seq']})
        last = self.service.read_messages(self.role, room, after_seq=first['seq'])['events'][0]
        self.assertEqual(last['seq'], second['seq'])
        self.assertEqual(model_room_event(last)['reply_to'], {'seq': first['seq'], 'sender': view[-2]['sender_label'], 'excerpt': 'X'*120+'…'})
        self.assertEqual(model_room_event(last)['mentions'], [self.service.get_room(self.human, room)['members'][1]['display_name']])
        delta = self.service.collect_room_deltas(self.role)[0]
        self.assertNotIn('reply_preview', delta.events[-2])
        self.assertEqual(delta.events[-1]['reply_preview'], last['reply_preview'])

    def test_fixed_pagination_snapshot_and_scope(self):
        room = self._create()["room_id"]
        first = self.service.read_messages(self.human, room, limit=1)
        event = self.service.post_message(self.human, room, request_id="late", body="不能出现在旧快照")
        second = self.service.read_messages(self.human, room, cursor=first["next_cursor"])
        self.assertEqual(second["next_after_seq"], first["high_water_seq"])
        self.assertEqual([row["kind"] for row in second["events"]], ["member_joined"])
        third = self.service.read_messages(self.human, room, after_seq=second["next_after_seq"])
        self.assertEqual([row["seq"] for row in third["events"]], [event["seq"]])
        cursor = first["next_cursor"]
        self._call_error(422, "invalid_cursor", self.service.read_messages, self.human, room,
                         cursor=("Y" if cursor[0] == "X" else "X") + cursor[1:])
        self._call_error(422, "conflicting_message_selectors", self.service.read_messages, self.human, room,
                         cursor=first["next_cursor"], after_seq=0)
        for principal in (replace(self.human, session_id="another-desk"),
                          replace(self.human, character_pack_id="another-role")):
            self._call_error(404, "room_not_found", self.service.get_room, principal, room)
        self._call_error(403, "desktop_owner_required", self.service.get_room,
                         replace(self.human, profile_user_id="guest"), room)
        other_bot = CollaborationService(self.store.db_path, bot_id="two")
        self._call_error(404, "room_not_found", other_bot.get_room, replace(self.human, bot_id="two"), room)

    def test_wal_concurrent_post_and_removal_or_dissolution(self):
        # Two owners use the same ledger through different service instances, not a process mutex.
        other = CollaborationService(self.store.db_path, bot_id="one")
        for operation in ("remove", "dissolve"):
            with self.subTest(operation=operation):
                created = self._create(request_id=f"new-{operation}")
                room = created["room_id"]
                membership = self._member(room)
                start = Barrier(2)

                def close(expected):
                    args = {"request_id": f"close-{operation}", "expected_revision": expected}
                    if operation == "remove":
                        return other.remove_member(self.human, room, membership, **args)
                    return other.dissolve_room(self.human, room, **args)

                def race(call):
                    start.wait(timeout=10)
                    try:
                        return call()
                    except CollaborationError as error:
                        return error.reason

                with ThreadPoolExecutor(max_workers=2) as pool:
                    writer = pool.submit(race, lambda: self.service.post_message(
                        self.role, room, request_id=f"send-{operation}", body="使用真实别名间隔"))
                    closer = pool.submit(race, lambda: close(created["revision"]))
                    post, terminal = writer.result(10), closer.result(10)
                if terminal == "room_revision_conflict":
                    self.assertEqual(post["seq"], created["seq"] + 1)
                    terminal = close(post["revision"])
                else:
                    self.assertEqual(post, "room_not_found")
                observed = [d for d in self.service.collect_room_deltas(self.role) if d.room_id == room]
                self.assertEqual(len(observed), 1)
                self.assertTrue(observed[0].terminal)
                self.assertEqual([e["seq"] for e in observed[0].events], [terminal["seq"]])
                self.assertEqual([e["seq"] for e in self.service.read_messages(self.human, room)["events"]],
                                 list(range(1, terminal["seq"] + 1)))

    def test_working_roster_uses_scoped_heads_and_immutable_sender_labels(self):
        def register(number, *, session="desk", character="cecilia", channel="desktop_pet"):
            agent = "subagent_" + f"{number:032x}"
            result = self.jobs.create(owner=HostJobOwner("master", session), capability_source="subagent_session",
                capability_id="register_subagent", idempotency_key=f"register-{number}", argument_fingerprint=str(number),
                character_pack_id=character, channel=channel, completion_mode="silent", memory_mode="current_turn",
                payload={"child_session_id": agent, "label": "之前的名字", "model": "chat-local"})
            self.assertTrue(result["ok"], result)
            return agent

        visible = register(1)
        blocked = [register(2, session="other"), register(3, character="other"), register(4, channel="qq")]
        page = self.service.list_participants(self.human, limit=1)
        self.assertEqual([p["participant_ref"] for p in page["participants"]], ["parent_model"])
        members = self.service.list_participants(self.human, limit=1, cursor=page["next_cursor"])
        self.assertEqual([p["participant_ref"] for p in members["participants"]], [visible])
        self.assertIsNone(members["next_cursor"])
        for missing in blocked:
            self._call_error(404, "participant_not_found", self._create, request_id=f"add-{missing}", participants=[missing])
        self.assertEqual(self.service.list_rooms(self.human)["rooms"], [])  # Failed create rolls back its first event.

        room = self._create(participants=[visible])["room_id"]
        working = replace(self.human, participant_ref=visible)
        post = self.service.post_message(working, room, request_id="work-post", body="来自工作会话")
        self.jobs.set_agent_view_preference(owner=HostJobOwner("master", "desk"), character_pack_id="cecilia",
            channel="desktop_pet", agent_id=visible, label="改名后", archived=True)
        roster = self.service.get_room(self.human, room)["members"]
        self.assertEqual((roster[1]["display_name"], roster[1]["model"], roster[1]["archived"]),
                         ("改名后", "chat-local", True))
        self.assertNotIn(visible, [p["participant_ref"] for p in self.service.list_participants(self.human)["participants"]])
        self.assertIn(visible, [p["participant_ref"] for p in self.service.list_participants(self.human, include_archived=True)["participants"]])
        event, = self.service.read_messages(self.human, room, after_seq=post["seq"] - 1)["events"]
        self.assertEqual(event["sender_label"], "之前的名字")

    def test_role_and_working_turns_require_a_physical_desktop_reference(self):
        coordinates = dict(profile_user_id="master", session_id="desk", character_pack_id="cecilia")
        reference = self.refs.issue_desktop(**coordinates, owner_private=True)
        bad_ref = self.refs.issue_qq(**coordinates, user_id=1)
        request = SimpleNamespace(client_context=ClientProtocolContext(effective_mode=ClientMode.DESKTOP_PET),
                                  payload={"_memory_desktop_ref": reference})
        turn = SimpleNamespace(request=request, persistence=SimpleNamespace(speculative_voice_candidate=False),
                               identity=SimpleNamespace(**coordinates), agent_session=None)
        self.assertEqual(self.service.principal_for_turn(turn), self.role)
        request.payload["_memory_desktop_ref"] = self.refs.issue_desktop(**coordinates)
        self.assertIsNone(self.service.principal_for_turn(turn))
        request.payload["_memory_desktop_ref"] = reference
        request.client_context = ClientProtocolContext(effective_mode=ClientMode.QQ_TEXT)
        self.assertIsNone(self.service.principal_for_turn(turn))
        request.client_context = ClientProtocolContext(effective_mode=ClientMode.DESKTOP_PET)
        turn.agent_session = SimpleNamespace(activity_kind="", agent_id="subagent_" + "4" * 32,
            parent_profile_user_id="master", parent_session_id="desk", parent_character_pack_id="cecilia",
            conversation_ref=reference)
        self.assertEqual(self.service.principal_for_turn(turn).participant_ref, turn.agent_session.agent_id)
        turn.agent_session.conversation_ref = bad_ref
        self.assertIsNone(self.service.principal_for_turn(turn))

    def test_hot_queries_use_the_expected_index_seeks(self):
        room = self._create()["room_id"]
        with self.store.collaboration_store.read() as conn:
            def plan(sql, args):
                return "\n".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, args))

            inbox = plan(ROOM_INBOX_SQL, {"participant": self.role.key, "space": self.role.space_key, "limit": 24})
            self.assertIn("idx_room_membership_inbox_active (participant_key=?)", inbox)
            self.assertIn("idx_room_membership_inbox_terminal (participant_key=?)", inbox)
            self.assertNotIn("SCAN m", inbox)
            events = plan(ROOM_EVENTS_SQL, (room, 0, 8, 8))
            self.assertIn("USING PRIMARY KEY (room_id=? AND seq>? AND seq<?)", events)
            for sql in (NEXT_WORKING_REF_SQL, WORKING_PARTICIPANT_SQL):
                lookup = plan(sql, ("master", "desk", "cecilia", "subagent_" + "4" * 32))
                self.assertIn("SEARCH host_jobs USING INDEX idx_host_jobs_subagent_lookup", lookup)
                self.assertNotIn("USE TEMP B-TREE", lookup)


if __name__ == "__main__":
    unittest.main()
