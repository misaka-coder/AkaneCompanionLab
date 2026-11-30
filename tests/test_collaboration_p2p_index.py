"""Exercise the desktop P2P projection beside real Jobs and signed ingress."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from companion_v01.agent.subagents.jobs import HostSubagentJobRuntime
from companion_v01.collaboration import p2p_index as p2p
from companion_v01.collaboration.models import desktop_space_key
from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope, AgentMessageService
from companion_v01.conversation.intents import HostTurnResult
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from tests.test_agent_messages import _Engine, _HoldingBackgroundTasks, _providers


class P2PIndexTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix="akane-p2p-test-")))
        self.path = root / "memory.db"
        self.store = HostJobStore(self.path, clock=lambda: 1570000000.0)
        self.authority = ConversationReferenceAuthority(root / "refs.key", instance_id="bot-a")
        self.index = p2p.P2PIndex(self.path, bot_id="bot-a", reference_resolver=self.authority.resolve)
        with self.index._connect(write=True) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            conn.executescript(p2p.P2P_DDL)
        self.engine = _Engine(self.store)
        self.runtime = HostSubagentJobRuntime(store=self.store, providers=_providers(lambda *_: None),
            provider_name="in_process", background_tasks=_HoldingBackgroundTasks(), completion_publisher=None)
        self.service = AgentMessageService(engine=self.engine, subagent_jobs=self.runtime, p2p_index=self.index)
        self.scope = self.scope_for()
        self.space = self.space_for(self.scope)
        self.child = self.register("default", self.scope, label="原名")

    def scope_for(self, profile="master", session="desktop-1", character="cecilia", *, channel="desktop_pet"):
        kwargs = dict(profile_user_id=profile, session_id=session, character_pack_id=character)
        if channel == "desktop_pet":
            actor = "desktop:" + profile
            reference = self.authority.issue_desktop(**kwargs, owner_private=(profile == "master"))
        else:
            actor = "qq:10001"
            reference = self.authority.issue_qq(**kwargs, user_id=10001)
        return AgentMessageScope(**kwargs, channel=channel, actor_stable_id=actor, conversation_ref=reference)

    @staticmethod
    def space_for(scope):
        return desktop_space_key("bot-a", scope.profile_user_id, scope.session_id, scope.character_pack_id)

    @staticmethod
    def owner(scope):
        return HostJobOwner(scope.profile_user_id, scope.session_id)

    def register(self, key, scope, *, label="伙伴"):
        result = self.runtime.register(owner=self.owner(scope), label=label, character_pack_id=scope.character_pack_id,
            channel=scope.channel, actor_id=scope.actor_stable_id, idempotency_key=key, conversation_ref=scope.conversation_ref,
            working_directory=str(self.path.parent))
        self.assertTrue(result["ok"], result)
        return result["agent_id"]

    def make_request(self, msg, *, body=None, scope=None, sender="parent_model", sender_id="parent_model", **kwargs):
        options = dict(recipient="subagent", recipient_agent_id=self.child)
        options.update(kwargs)
        return AgentMessageRequest(message_id=msg, sender=sender, sender_id=sender_id, scope=scope or self.scope,
            body=body if body is not None else msg, **options)

    def send(self, msg, **kwargs):
        result = self.service.send(self.make_request(msg, **kwargs))
        self.assertTrue(result["ok"], result)
        return result

    def ask_parent(self, msg, *, received=None, **kwargs):
        with patch.object(self.service, "submit_host_turn", return_value=HostTurnResult(True, "queued", item_id="turn-1")):
            return self.send(msg, sender="subagent", sender_id=self.child, recipient_agent_id="",
                recipient="parent_model" if received is None else "", reply_to=received or "", **kwargs)

    def messages(self, **kwargs):
        return self.index.list_messages(self.space, **kwargs)["messages"]

    def test_live_direction_independent_thread_full_body_and_durable_status(self):
        body = "原文第一行\n" + "例" * 10000 + "\n保留最后一行"
        first = self.send("initial", body=body)
        duplicate = self.send("initial", body=body)
        self.assertTrue(duplicate["duplicate"])
        answer = self.ask_parent("answer", received="initial")
        self.assertEqual(answer, {"ok": True, "status": "accepted", "message_id": "answer", "item_id": "turn-1",
                                  "queue_status": "queued"})
        history = self.messages()
        initial, reply = history
        self.assertEqual(initial["body"], body)
        self.assertIsNone(initial["job_status"])
        self.assertEqual(initial["state_source"], "indexed")
        self.assertEqual(self.index.get_message(self.space, initial["message_ref"])["job_status"], "queued")
        self.assertEqual(initial["state"], "accepted")
        self.assertFalse(initial["in_history"])
        self.assertIsNone(reply["job_status"])
        self.assertEqual(reply["reply_to"], initial["message_ref"])
        self.assertEqual(reply["queue_status_at_admission"], "queued")
        self.assertEqual(reply["thread_ref"], initial["thread_ref"])
        self.assertEqual(initial["recipient_label_at_send"], "原名")
        self.assertEqual(reply["sender_label_at_send"], "原名")
        threads = self.index.list_threads(self.space)["threads"]
        self.assertEqual(threads, [{"thread_ref": reply["thread_ref"], "lo_party": "parent_model", "hi_party": self.child,
                                    "last_id": reply["id"], "message_count": 2, "snippet": "answer"}])
        self.store.mark_subagent_input_recorded(first["job_id"], owner=self.owner(self.scope))
        self.assertTrue(self.service.record_parent_message("answer", owner=self.owner(self.scope))["ok"])
        for message in self.messages():
            self.assertEqual(message["state"], "accepted")
            self.assertFalse(message["in_history"])
            detail = self.index.get_message(self.space, message["message_ref"])
            self.assertEqual(detail["body"], message["body"])
            self.assertEqual(detail["reply_to"], message["reply_to"])
            self.assertEqual(detail["state"], "recorded")
            self.assertEqual(detail["state_source"], "job")
            self.assertEqual(detail["state_revision"], 2)
            self.assertTrue(detail["in_history"])
        receipt = self.service.read(message_id="initial", scope=self.scope)
        self.assertTrue(receipt["accepted"])
        self.assertTrue(receipt["in_history"])
        self.assertEqual(receipt["reply"]["messages"][0]["body"], "answer")

    def test_mailbox_successor_movement_does_not_count_as_history(self):
        first = self.send("start")
        second = self.send("mailbox")
        self.assertEqual(second["status"], "steered")
        self.assertEqual(first["job_id"], second["job_id"])
        owner = self.owner(self.scope)
        self.assertTrue(self.store.seal_subagent_inputs(first["job_id"], owner=owner, defer_pending=True))
        item = self.store.get(first["job_id"], owner=owner).checkpoint["inputs"][0]
        self.assertTrue(item["consumed"])
        mailbox = self.index.get_message(self.space, self.messages()[-1]["message_ref"])
        self.assertFalse(mailbox["in_history"])
        self.assertEqual(mailbox["job_status"], "queued")
        self.store.mark_subagent_input_recorded(item["deferred_job_id"], owner=owner)
        self.assertEqual(self.index.get_message(self.space, mailbox["message_ref"])["state"], "recorded")

        # A successor with the same SQL coordinates but a mismatched signed
        # origin is not evidence of delivery in this desktop space.
        qq_ref = self.scope_for(channel="qq_text").conversation_ref
        with self.index._connect(write=True) as conn:
            conn.execute("UPDATE host_jobs SET delivery_target=? WHERE job_id=?", (qq_ref, item["deferred_job_id"]))
        missing = self.index.get_message(self.space, mailbox["message_ref"])
        self.assertEqual(missing["state"], "unknown")
        self.assertIsNone(missing["in_history"])
        self.assertIsNone(missing["job_status"])

    def test_desktop_signed_scope_role_bot_and_parties(self):
        second_scope = self.scope_for(character="role-b")
        second_child = self.register("role-b", second_scope)
        # The same real actor and physical session can have a separate role.
        self.send("reuse-id", disposition="memory_only")
        self.send("reuse-id", scope=second_scope, recipient_agent_id=second_child, disposition="memory_only")
        self.send("wrong-ref", scope=replace(self.scope, conversation_ref=second_scope.conversation_ref),
                  disposition="memory_only")
        qq_scope = self.scope_for(channel="qq_text")
        qq_child = self.register("qq", qq_scope)
        self.send("qq-text", scope=qq_scope, recipient_agent_id=qq_child, disposition="memory_only")
        self.send("desktop-human", sender="human", sender_id="desktop:master", disposition="memory_only")
        self.send("desktop-host", sender="host", sender_id="host.test", disposition="memory_only")
        [visible] = self.messages()
        second_space = self.space_for(second_scope)
        [other] = self.index.list_messages(second_space)["messages"]
        self.assertNotEqual(visible["message_ref"], other["message_ref"])
        self.assertIsNone(self.index.get_message(self.space, other["message_ref"]))
        self.assertEqual(self.messages(thread_ref=other["thread_ref"]), [])
        for space in (self.space_for(self.scope_for(session="new")), self.space_for(self.scope_for(profile="different")),
                      desktop_space_key("bot-b", "master", "desktop-1", "cecilia")):
            self.assertEqual(self.index.list_threads(space)["threads"], [])
        self.assertEqual(visible["state"], "recorded")
        self.assertEqual(self.index.get_message(self.space, visible["message_ref"])["state_source"], "indexed")
        self.assertEqual(self.runtime.background_tasks.calls, [])
        self.assertFalse(self.service.read(message_id="reuse-id", scope=self.scope)["ok"])

    def test_duplicate_writes_and_keyset_pagination(self):
        second = self.register("peer", self.scope)
        request = self.make_request("duplicates", sender="subagent", sender_id=self.child, recipient_agent_id=second,
                                    disposition="memory_only")
        event = self.service.event(request)
        result = {"ok": True, "status": "recorded"}
        with ThreadPoolExecutor(max_workers=4) as executor:
            writes = list(executor.map(lambda _: self.index.record_accepted(request, event, result), range(12)))
        self.assertEqual(writes.count(True), 1)
        self.send("B", disposition="memory_only")
        self.send("C", disposition="memory_only")
        self.send("D", disposition="memory_only")
        latest = self.index.list_messages(self.space, limit=2)
        self.assertEqual([item["body"] for item in latest["messages"]], ["C", "D"])
        previous = self.index.list_messages(self.space, limit=2, before_id=latest["next_before_id"])
        self.assertEqual([item["body"] for item in previous["messages"]], ["duplicates", "B"])
        self.assertIsNone(previous["next_before_id"])
        forward = self.index.list_messages(self.space, limit=1, after_id=previous["next_after_id"])
        self.assertEqual([item["body"] for item in forward["messages"]], ["C"])
        self.assertTrue(forward["has_more"])
        self.assertEqual([item["body"] for item in self.messages(thread_ref=latest["messages"][0]["thread_ref"], after_id=0)],
                         ["B", "C", "D"])
        page = self.index.list_threads(self.space, limit=1)
        self.assertEqual(page["threads"][0]["message_count"], 3)
        other_page = self.index.list_threads(self.space, cursor=page["next_cursor"], limit=1)
        self.assertEqual(other_page["threads"][0]["message_count"], 1)
        with self.assertRaisesRegex(ValueError, "p2p_cursor_invalid"):
            self.index.list_threads(self.space_for(self.scope_for(session="other")), cursor=page["next_cursor"])
        with self.assertRaisesRegex(ValueError, "p2p_range_invalid"):
            self.index.list_messages(self.space, before_id=8, after_id=0)
        with self.assertRaisesRegex(ValueError, "p2p_range_invalid"):
            self.index.list_messages(self.space, before_id=1 << 63)

    def test_manual_backfill_requires_positive_evidence_and_fixed_upper_bound(self):
        self.service.bind_p2p_index(None)
        actual = self.send("legacy-start")
        appended = self.send("legacy-appended")
        self.assertEqual(appended["status"], "steered")
        self.ask_parent("legacy-recorded")
        self.ask_parent("legacy-unconfirmed")
        self.assertTrue(self.service.record_parent_message("legacy-recorded", owner=self.owner(self.scope))["ok"])
        with patch.object(self.service, "submit_host_turn", return_value=None):
            rejected = self.service.send(self.make_request("legacy-rejected", sender="subagent", sender_id=self.child,
                                         recipient="parent_model", recipient_agent_id=""))
        self.assertFalse(rejected["ok"])
        qq_scope = self.scope_for(channel="qq_text")
        qq_child = self.register("qq", qq_scope)
        self.send("actual-qq", scope=qq_scope, recipient_agent_id=qq_child)
        # A desktop channel label plus a different signed role is not enough.
        bad_role = self.scope_for(character="backfill-role-b")
        self.send("wrong-signed-role", scope=replace(self.scope, conversation_ref=bad_role.conversation_ref),
                  recipient_agent_id=self.child)
        bad = self.make_request("event-only", body="forged projection")
        self.store.append_subagent_input(actual["job_id"], owner=self.owner(self.scope), source_id="caller-supplied-key",
            task=bad.body, message={"message_id": bad.message_id, "sender_kind": bad.sender, "sender_id": bad.sender_id,
                                   "reply_to": "", "origin": "dialogue", "input_record": {"_agent_event": self.service.event(bad)}},
            next_run={"delivery_target": self.scope.conversation_ref})
        with self.index._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_message_backfill_state").fetchone()[0], 0)
        self.assertEqual(self.messages(), [])
        first = self.index.backfill_batch(limit=1)
        self.assertEqual(first["scanned_jobs"], 1)
        self.assertEqual(first["status"], "running")
        later = self.register("late", self.scope)
        self.send("post-window", recipient_agent_id=later)
        progress = first
        for _ in range(10):
            if progress["status"] == "completed":
                break
            progress = self.index.backfill_batch(limit=1)
            self.assertEqual(progress["upper_sequence"], first["upper_sequence"])
        self.assertEqual(progress["status"], "completed")
        self.assertEqual(progress["last_sequence"], first["upper_sequence"])
        self.assertFalse(progress["coverage_complete"])
        self.assertGreaterEqual(progress["coverage_gaps"], 3)
        visible = {item["body"]: item for item in self.messages()}
        self.assertEqual(set(visible), {"legacy-start", "legacy-appended", "legacy-recorded"})
        self.assertIsNone(visible["legacy-recorded"]["accepted_at"])
        self.assertEqual(visible["legacy-start"]["accepted_at"], 1570000000)
        self.assertEqual(visible["legacy-recorded"]["state"], "recorded")
        self.assertEqual(self.index.backfill_batch(limit=100)["indexed_messages"], 0)
        self.assertTrue(self.service.record_parent_message("legacy-unconfirmed", owner=self.owner(self.scope))["ok"])
        restarted = self.index.backfill_batch(limit=100, restart=True)
        self.assertEqual(restarted["generation"], first["generation"] + 1)
        self.assertEqual(restarted["indexed_messages"], 2)
        self.assertEqual(self.index.list_threads(self.space)["threads"][1]["message_count"], 4)
        self.assertEqual(self.index.list_messages(self.space_for(bad_role))["messages"], [])

    def test_backfill_skips_malformed_and_conflicting_mailbox_facts_without_stalling(self):
        self.service.bind_p2p_index(None)
        admitted = self.send("valid")
        self.send("wrong-client")
        self.send("wrong-sender")
        self.send("invalid-body")
        with self.index._connect(write=True) as conn:
            checkpoint = json.loads(conn.execute("SELECT checkpoint_json FROM host_jobs WHERE job_id=?",
                                                  (admitted["job_id"],)).fetchone()[0])
            first, middle, last = checkpoint["inputs"]
            first["next_run"]["payload"]["execution_context"]["client_mode"] = "qq_text"
            middle["message"]["sender_kind"] = ["parent_model"]
            last["task"] = "\udc00"
            last["message"]["input_record"]["_agent_event"]["data"]["body"] = "\udc00"
            conn.execute("UPDATE host_jobs SET checkpoint_json=? WHERE job_id=?",
                         (json.dumps(checkpoint, ensure_ascii=True), admitted["job_id"]))
        report = self.index.backfill_batch()
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["coverage_gaps"], 3)
        self.assertEqual([item["body"] for item in self.messages()], ["valid"])

    def test_projection_failure_rolls_back_without_changing_original_receipt(self):
        with self.index._connect(write=True) as conn:
            conn.execute("CREATE TRIGGER abort_projection BEFORE INSERT ON agent_message_threads "
                         "BEGIN SELECT RAISE(ABORT, 'forced test failure'); END")
        with self.assertLogs("akane.agent_messages", level="WARNING") as logs:
            receipt = self.send("job-accepted")
        self.assertIn("IntegrityError", logs.output[0])
        self.assertNotIn("forced test failure", logs.output[0])
        self.assertEqual(receipt["status"], "accepted")
        self.assertTrue(self.service.read(message_id="job-accepted", scope=self.scope)["accepted"])
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.index.list_threads(self.space)["threads"], [])
        with self.index._connect(write=True) as conn:
            conn.execute("DROP TRIGGER abort_projection")
        self.assertEqual(self.index.backfill_batch()["indexed_messages"], 1)
        self.assertEqual(self.messages()[0]["body"], "job-accepted")

    def test_sql_plans_are_keyset_and_source_points(self):
        thread_filter = "p2pt_" + "1" * 64
        checks = [
            (p2p._THREAD_SQL + " AND t.last_id<? ORDER BY t.last_id DESC LIMIT ?", (self.space, 10, 2),
             "idx_agent_message_threads_recent"),
            (*self.index._message_page_query(self.space, None, 10, None, 2), "idx_agent_message_space_recent"),
            (*self.index._message_page_query(self.space, thread_filter, None, 10, 2), "idx_agent_message_thread_recent"),
            (p2p._DETAIL_SQL, (self.space, "p2pm_" + "1" * 64), "(space_key=? AND message_ref=?)"),
            (p2p._SOURCE_JOB_SQL, ("job_" + "1" * 32,), "(job_id=?)"),
            (p2p._BACKFILL_SQL, (0, 10000, 10), "USING INTEGER PRIMARY KEY (rowid>? AND rowid<?)"),
        ]
        with self.index._connect() as conn:
            for sql, params, expected in checks:
                plan = "\n".join(row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params))
                self.assertIn(expected, plan)
                self.assertNotIn("SCAN", plan)
                self.assertNotIn("TEMP B-TREE", plan)

    def test_lists_never_touch_jobs_and_detail_checks_the_exact_source(self):
        admitted = self.send("source-receipt")
        self.store.mark_subagent_input_recorded(admitted["job_id"], owner=self.owner(self.scope))
        connect = self.index._connect
        sql = []

        @contextmanager
        def trace(*args, **kwargs):
            with connect(*args, **kwargs) as conn:
                conn.set_trace_callback(sql.append)
                yield conn

        with patch.object(self.index, "_connect", side_effect=trace):
            [thread] = self.index.list_threads(self.space)["threads"]
            [latest] = self.messages()
            [by_thread] = self.messages(thread_ref=thread["thread_ref"], after_id=0)
            self.assertEqual(by_thread, latest)
            self.assertEqual((latest["state"], latest["state_source"], latest["job_status"], latest["in_history"]),
                             ("accepted", "indexed", None, False))
            self.assertTrue(sql)
            self.assertFalse(any("host_jobs" in statement.lower() for statement in sql), sql)
            sql.clear()
            detail = self.index.get_message(self.space, latest["message_ref"])
            self.assertEqual((detail["state"], detail["state_source"], detail["job_status"], detail["in_history"]),
                             ("recorded", "job", "queued", True))
            source_lookups = [statement for statement in sql if "host_jobs" in statement.lower()]
            self.assertEqual(len(source_lookups), 1, sql)
            self.assertIn("WHERE job_id='" + admitted["job_id"] + "'", source_lookups[0])


if __name__ == "__main__":
    unittest.main()
