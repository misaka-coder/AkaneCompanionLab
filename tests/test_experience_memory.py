"""Explicit memories survive tool cards, measured history compaction and restart."""

from __future__ import annotations

import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch

from memcore.runtime import MemCoreRuntime

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.exposure.session_preferences import update_session_preferences
from companion_v01.tools.handlers.memory_notes import RememberExperienceToolHandler
from tests.memcore_historical_projection_fixture import capture_test_chat_snapshot


class SummaryModel:
    def __init__(self):
        self.calls = []
        self.during = None

    def call_memcore_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.during:
            during, self.during = self.during, None
            during()
        if '"tool_card_handoff"' in kwargs["system_prompt"]:
            return {"tool_card_handoff": "已查阅字幕；需要原文时从工具结果卡片回读。"}
        return {"diary_summary": "读过樱花视频字幕，和网友讨论电车建模，想下次继续。",
            "importance": 0.5, "key_events": ["讨论电车建模"], "core_facts": [],
            "memory_title": "樱花电车", "catalog_hint": "樱花、电车、建模", "topic_headings": ["电车建模"]}


class ExperienceMemoryTests(unittest.TestCase):
    scope = dict(profile_user_id="owner", session_id="private", character_pack_id="cecilia")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = MemoryStore(self.root / "host")
        self.llm = SummaryModel()
        self.manager = self.make_manager()
        self.handler = RememberExperienceToolHandler(manager=self.manager)
        self.turn = self.begin("one")
        self.content = "今天读了樱花电车的字幕，和网友讨论建模，很有意思，下次继续看。"

    def make_manager(self, *, hybrid=False):
        runtime = MemCoreRuntime()
        self.addCleanup(runtime.close)
        class Embedding:
            name, version, dimension = "hashed", "test", 8
            def embed_text(self, text): return [1.0] + [0.0] * 7
        manager = MemcoreManager(backend="memcore", storage_path=self.root / "memcore.db",
            visible_scope="conversation", enable_flavor=False, shadow_compare=False, llm=self.llm,
            embedding_provider=Embedding() if hybrid else None, retrieval_mode="hybrid" if hybrid else "navigation",
            runtime=runtime)
        self.addCleanup(manager.close)
        self.assertTrue(manager.available, manager.status())
        manager.note_store = self.store
        manager._memory_config.compaction_request_mode = "independent"
        return manager

    def begin(self, name, *, scope=None):
        result = self.manager.begin_input_turn({"source_id": "user-" + name, "content": "逛站看电车 " + name,
                                               "timestamp": 100}, **(scope or self.scope))
        self.assertTrue(result["ok"], result)
        return result["turn_id"]

    def submit(self, *, turn=None, context=None):
        context = context or ToolExecutionContext(**self.scope, now_ts=101, visual_payload={}, invocation_id="call-note",
            client_mode="qq_text", request_context={"_host_origin_turn_id": turn or self.turn})
        return self.handler.execute(call={"type": "remember_experience", "content": self.content,
                                         "sources": ["https://www.bilibili.com/video/BV1xx411c7mD"]}, context=context)

    def finish(self, *, turn=None, final=True, content="逛完啦。"):
        return self.manager.complete_input_turn(**self.scope, turn_id=turn or self.turn,
            assistant_record={"source_id": "final-" + (turn or self.turn), "content": content if final else "", "timestamp": 102},
            memory_metadata=None, append_final=final)

    def seed_legacy_activity_note(self, activity, turn, *, invocation_id="activity-note"):
        """An already accepted pre-upgrade outbox entry, not a new tool call."""
        coordinates = activity.memory_coordinates
        identity = json.dumps([coordinates["profile_user_id"], coordinates["session_id"],
            coordinates["character_pack_id"], turn, invocation_id], ensure_ascii=False)
        source_id = "experience:" + hashlib.sha256(identity.encode()).hexdigest()
        payload = json.dumps({"content": self.content,
            "sources": ["https://www.bilibili.com/video/BV1xx411c7mD"],
            "author": {"character_pack_id": "cecilia", "agent_id": activity.agent_id,
                       "channel": "qq_text", "activity_kind": "bilibili"},
            "target_coordinates": self.scope}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self.store._connect() as db:
            db.execute("INSERT INTO memory_note_outbox "
                "(source_id,profile_user_id,session_id,character_pack_id,turn_id,payload,payload_hash,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)", (source_id, coordinates["profile_user_id"], coordinates["session_id"],
                coordinates["character_pack_id"], turn, payload, hashlib.sha256(payload.encode()).hexdigest(), 101))

    def entries(self, *, scope=None):
        system = self.manager._get_system(**(scope or self.scope))
        return [entry for bundle in system.store.list_compaction_bundles(namespace=system.namespace) for entry in bundle.entries]

    def test_short_durable_receipt_then_note_after_final_and_not_repeated(self):
        before = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        first, second = self.submit(), self.submit()
        self.assertEqual(json.loads(first.followup_context), {"status": "accepted"})
        self.assertEqual(second.followup_context, first.followup_context)
        self.assertNotIn("樱花电车的字幕", first.followup_context)
        after = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertEqual(before, after)
        self.assertEqual(len(self.store.pending_memory_notes(**self.scope)), 1)
        self.assertTrue(self.finish()["ok"])
        entries = self.entries()
        self.assertEqual([entry.kind for entry in entries], ["message.user", "message.assistant", "memory.experience"])
        note = entries[-1]
        self.assertEqual(note.payload["sources"], ["https://www.bilibili.com/video/BV1xx411c7mD"])
        self.assertEqual(str(note.retrieval_visibility), "default")
        self.assertEqual(str(note.origin), "assistant")
        self.assertEqual(self.manager.publish_experience_notes(**self.scope)["published"], 0)
        with self.store._connect() as db:
            self.assertEqual(db.execute("SELECT payload FROM memory_note_outbox").fetchone()[0], "")

    def test_silent_terminal_still_publishes_note(self):
        self.submit()
        self.assertTrue(self.finish(final=False)["ok"])
        self.assertEqual([entry.kind for entry in self.entries()], ["message.user", "memory.experience"])

    def test_aborted_turn_keeps_note_and_true_outcome(self):
        self.submit()
        result = self.manager.abort_input_turn(**self.scope, turn_id=self.turn, reason="cancelled_by_owner")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.entries()[-1].payload["turn_outcome"], "aborted")

    def test_publish_failure_preserves_pending_body_and_does_not_block_final(self):
        self.submit()
        system = self.manager._get_system(**self.scope)
        with patch.object(system, "append_standalone_entry", side_effect=OSError("disk temporarily unavailable")):
            result = self.finish()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["notes"]["pending"], 1)
        self.assertIn(self.content, str(self.store.pending_memory_notes(**self.scope)))
        self.assertEqual(self.manager.publish_experience_notes(**self.scope)["published"], 1)
        self.assertEqual(len([entry for entry in self.entries() if entry.kind == "memory.experience"]), 1)

    def test_append_then_receipt_failure_is_idempotent(self):
        self.submit()
        with patch.object(self.store, "settle_memory_note", side_effect=OSError("host receipt disk failure")):
            self.assertTrue(self.finish()["ok"])
        self.assertEqual(self.manager.publish_experience_notes(**self.scope)["published"], 1)
        self.assertEqual(len([entry for entry in self.entries() if entry.kind == "memory.experience"]), 1)

    def test_restart_recovers_orphan_and_publishes_accepted_note(self):
        self.submit()
        self.manager.close()
        self.manager = self.make_manager()
        self.manager.recover_experience_notes()
        self.assertEqual(self.entries()[-1].kind, "memory.experience")
        self.assertEqual(self.entries()[-1].payload["turn_outcome"], "aborted")
        self.assertEqual(self.store.pending_memory_notes(**self.scope), [])

    def test_working_agent_uses_its_namespace_and_never_writes_parent(self):
        child = AgentSessionScope("subagent_" + "a" * 32, "读书", "owner", "private", "cecilia")
        turn = self.begin("child", scope=child.memory_coordinates)
        context = ToolExecutionContext(**self.scope, now_ts=101, visual_payload={}, invocation_id="call-note",
            agent_session=child, request_context={"_host_origin_turn_id": turn})
        self.submit(context=context)
        self.manager.abort_input_turn(**child.memory_coordinates, turn_id=turn, reason="test")
        self.assertNotIn("memory.experience", [entry.kind for entry in self.entries()])
        note = self.entries(scope=child.memory_coordinates)[-1]
        self.assertEqual(note.kind, "memory.experience")
        self.assertEqual(note.payload["author"]["agent_id"], child.agent_id)

    def test_invalid_context_and_conflicting_retries_fail_without_false_success(self):
        context = ToolExecutionContext(**self.scope, now_ts=101, visual_payload={})
        result = self.submit(context=context)
        self.assertIn("memory_note_turn_context_required", result.followup_context)
        self.submit()
        self.content = "another body behind the same invocation"
        self.assertIn("memory_note_source_conflict", self.submit().followup_context)

    def test_legacy_activity_silent_note_reaches_character_without_copying_its_tool_history(self):
        activity = AgentSessionScope("subagent_" + "b" * 32, "塞西莉亚 · B站", "owner", "private", "cecilia",
                                     activity_kind="bilibili")
        turn = self.begin("activity", scope=activity.memory_coordinates)
        before = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.seed_legacy_activity_note(activity, turn)
        self.assertEqual(before, self.manager.build_context_projection(provider_profile="openai_chat", **self.scope))
        self.assertNotIn("memory.experience", [entry.kind for entry in self.entries()])
        result = self.manager.complete_input_turn(**activity.memory_coordinates, turn_id=turn,
            assistant_record=None, memory_metadata=None, append_final=False)
        self.assertTrue(result["ok"], result)
        notes = [entry for entry in self.entries() if entry.kind == "memory.experience"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].payload["author"]["activity_kind"], "bilibili")
        self.assertEqual(notes[0].payload["origin_memory_coordinates"], activity.memory_coordinates)
        self.assertEqual(str(notes[0].retrieval_policy), "auto")
        self.assertNotIn("memory.experience", [entry.kind for entry in self.entries(scope=activity.memory_coordinates)])
        self.assertEqual(self.manager.publish_experience_notes(**activity.memory_coordinates)["published"], 0)

    def test_legacy_activity_target_failure_then_restart_publishes_once_to_character(self):
        activity = AgentSessionScope("subagent_" + "c" * 32, "塞西莉亚 · B站", "owner", "private", "cecilia",
                                     activity_kind="bilibili")
        turn = self.begin("activity-recovery", scope=activity.memory_coordinates)
        self.seed_legacy_activity_note(activity, turn)
        parent = self.manager._get_system(**self.scope)
        with patch.object(parent, "append_standalone_entry", side_effect=OSError("temporarily unavailable")):
            self.manager.abort_input_turn(**activity.memory_coordinates, turn_id=turn, reason="owner_cancelled")
        pending = self.store.pending_memory_notes(**activity.memory_coordinates)
        self.assertEqual(pending[0]["payload"]["target_coordinates"], self.scope)
        self.manager.close()
        self.manager = self.make_manager()
        self.manager.recover_experience_notes()
        notes = [entry for entry in self.entries() if entry.kind == "memory.experience"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].payload["turn_outcome"], "aborted")
        self.assertEqual(self.store.pending_memory_notes(**activity.memory_coordinates), [])

    def test_legacy_activity_publication_preserves_the_open_character_request_prefix(self):
        self.manager.record_tool_batch(**self.scope, turn_id=self.turn, exchanges=[{
            "tool_name": "read_file", "tool_call_id": "call-main", "tool_input": {"path": "notes.md"},
            "result": "主聊天已读取的正文", "timestamp": 100, "result_status": "success"}])
        before = self.manager.build_context_surface(provider_profile="openai_chat", current_source_id="user-one", **self.scope)
        self.assertTrue(before["ok"], before)
        activity = AgentSessionScope("subagent_" + "d" * 32, "塞西莉亚 · B站", "owner", "private", "cecilia",
                                     activity_kind="bilibili")
        turn = self.begin("activity-while-main-running", scope=activity.memory_coordinates)
        self.seed_legacy_activity_note(activity, turn, invocation_id="concurrent-note")
        self.manager.complete_input_turn(**activity.memory_coordinates, turn_id=turn,
            assistant_record=None, memory_metadata=None, append_final=False)
        after = self.manager.build_context_surface(provider_profile="openai_chat", current_source_id="user-one", **self.scope)
        self.assertTrue(after["ok"], after)
        def messages(surface):
            return [*surface["history_messages"], surface["current_message"], *surface["active_turn_messages"]]
        old = messages(before)
        self.assertGreaterEqual(len(old), 3)
        self.assertEqual(messages(after)[:len(old)], old)
        self.assertIn(self.content, str(messages(after)[len(old):]))
        self.assertEqual(self.manager._get_system(**self.scope).get_turn(self.turn).status.value, "open")

    def test_concurrent_append_during_normal_compaction_survives(self):
        self.submit()
        self.assertTrue(self.finish(content="樱花视频里讨论了电车的建模细节。" * 60)["ok"])
        for label in ("retained-a", "retained-b"):
            self.assertTrue(self.finish(turn=self.begin(label))["ok"])
        system = self.manager._get_system(**self.scope)

        def append():
            later = self.begin("later")
            self.content = "后来又收到网友的回复，下次聊交通信号。"
            self.submit(turn=later)
            self.assertTrue(self.finish(turn=later)["ok"])

        capture_test_chat_snapshot(system, input_tokens=system.config.tool_card_input_token_trigger)
        self.llm.during = append
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(result["stats"]["compaction_stage"], "history")
        self.assertTrue(self.llm.calls)
        self.assertIn("经历笔记", str(self.llm.calls))
        projection = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertTrue(projection["ok"], projection)
        self.assertIn("交通信号", str(projection["payloads"]))
        self.assertIn("retained-a", str(projection["payloads"]))
        self.assertIn("retained-b", str(projection["payloads"]))
        self.assertEqual(self.store.pending_memory_notes(**self.scope), [])

    def test_tool_trace_folds_while_independent_experience_remains(self):
        body = "长字幕和平台元数据" * 3000
        recorded = self.manager.record_tool_batch(**self.scope, turn_id=self.turn, exchanges=[{
            "tool_name": "bilibili_read", "tool_call_id": "call-read", "tool_input": {"bvid": "BV1xx411c7mD"},
            "result": body, "timestamp": 100, "result_status": "success"}])
        self.assertTrue(recorded["ok"], recorded)
        self.submit()
        self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        result = self.manager.complete_input_turn(**self.scope, turn_id=self.turn,
            assistant_record={"source_id": "final-card", "content": "看完字幕啦。", "timestamp": 102}, memory_metadata=None,
            provider_profile="openai_chat", provider_projection={"role": "assistant", "content": "看完字幕啦。"})
        self.assertTrue(result["ok"], result)
        system = self.manager._get_system(**self.scope)
        before = capture_test_chat_snapshot(system)
        self.assertIn(body, str(before.messages))
        self.assertNotIn("[compact_reloadable]", str(before.messages))
        idle = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(idle["stats"]["reason"], "awaiting_chat_input_usage", idle)
        self.assertTrue(system.report_chat_input_usage(before, system.config.tool_card_input_token_trigger))
        compacted = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(compacted["stats"]["compaction_stage"], "tool_cards", compacted)
        self.assertEqual(compacted["stats"]["status"], "compacted", compacted)
        self.assertEqual(compacted["stats"]["summary_request_mode"], "independent", compacted)
        self.assertEqual(len(self.llm.calls), 1)
        projection = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        card = next(item["content"] for item in projection["payloads"] if item.get("tool_call_id") == "call-read")
        source = recorded["exchanges"][0]["tool_result_source_id"]
        self.assertIn("[compact_reloadable]", card)
        self.assertIn(f"source_id: {source}", card)
        self.assertIn(self.content, str(projection["payloads"]))
        self.assertNotIn(body, str(projection["payloads"]))

    def test_default_retrieval_can_find_note_without_explicit_trace_query(self):
        self.manager.close()
        self.manager = self.make_manager(hybrid=True)
        self.handler = RememberExperienceToolHandler(manager=self.manager)
        self.turn = self.begin("hybrid")
        self.submit()
        self.finish()
        result = self.manager.retrieve_memory(**self.scope, query="樱花电车建模", external_target=True)
        self.assertTrue(result["ok"], result)
        self.assertIn("樱花电车", str(result.get("snippets")), result)


class WorkingAgentNoteTests(unittest.TestCase):
    from tests.test_subagent_engine import SubagentEngineTests as _Fixture
    setUp = _Fixture.setUp

    def configure_native_note_tool(self):
        manager = self.engine.memcore_manager
        manager.note_store = self.engine.store
        self.engine.tool_handlers["remember_experience"] = RememberExperienceToolHandler(manager=manager)
        # The test scripts a direct native call. Declare the tool for this child
        # through the real presentation path; allowed_tools only grants eligibility.
        self.engine.capability_config_base_dir = self.root
        child = self.request.child_session_id
        saved = update_session_preferences(
            base_dir=self.root, profile_user_id=self.request.parent_profile_user_id,
            memory_coordinates={"profile_user_id": child, "session_id": child, "character_pack_id": ""},
            action="set", capability_ids=["remember_experience"], mode="resident",
        )
        self.assertTrue(saved["ok"], saved)
        return manager

    def test_native_tool_reuses_shared_loop_with_short_ack_and_terminal_note(self):
        from tests.test_subagent_engine import response
        from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, NATIVE_TOOL_CALL_FIELD, TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD

        manager = self.configure_native_note_tool()
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "remember_experience", "content": "我对电车的木座椅很感兴趣，下次继续研究。",
            "sources": ["https://www.bilibili.com/video/BV1xx411c7mD"], TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "call-note-native"}}), response({"text": "记下来了。"})]
        request = replace(self.request, allowed_tools=("remember_experience",))
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        first, second = self.engine.llm.requests
        self.assertEqual(first["system_prompt"], second["system_prompt"])
        history = second["post_user_turns"]
        self.assertEqual(history[-1]["tool_call_id"], "call-note-native")
        self.assertEqual(json.loads(history[-1]["content"]), {"status": "accepted"})
        scope = dict(profile_user_id=request.child_session_id, session_id=request.child_session_id, character_pack_id="")
        system = manager._get_system(**scope)
        notes = [entry for bundle in system.store.list_compaction_bundles(namespace=system.namespace)
                 for entry in bundle.entries if entry.kind == "memory.experience"]
        self.assertEqual(len(notes), 1)
        self.assertIn("木座椅", notes[0].semantic_text)
        self.assertEqual(manager.note_store.pending_memory_notes(**scope), [])

    def test_silent_finish_uses_shared_protocol_and_still_publishes_note(self):
        from tests.test_subagent_engine import response
        from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, NATIVE_TOOL_CALL_FIELD, TOOL_INVOCATION_ID_FIELD, TOOL_SOURCE_FIELD

        manager = self.configure_native_note_tool()
        self.engine.llm.responses = [response({NATIVE_TOOL_CALL_FIELD: {
            "type": "remember_experience", "content": "静默读完了字幕，记下一个有意思的电车话题。", "finish_turn": True,
            TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "call-silent-note"}})]
        result = self.driver(replace(self.request, allowed_tools=("remember_experience",)), cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(result.reply_text, "")
        self.assertEqual(len(self.engine.llm.requests), 1)
        scope = dict(profile_user_id=self.request.child_session_id, session_id=self.request.child_session_id, character_pack_id="")
        system = manager._get_system(**scope)
        notes = [entry for bundle in system.store.list_compaction_bundles(namespace=system.namespace)
                 for entry in bundle.entries if entry.kind == "memory.experience"]
        self.assertEqual(len(notes), 1)
        self.assertIn("静默读完了字幕", notes[0].semantic_text)


if __name__ == "__main__":
    unittest.main()
