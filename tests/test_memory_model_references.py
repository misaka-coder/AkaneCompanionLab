"""Real MemCore/policy navigation with persistent, model-only short references."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest

from companion_v01.conversation.private.scope import OwnerPrivateSessionPolicy
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.memory import BrowseMemoryToolHandler, OpenMemoryToolHandler, ReadMemoryTimelineToolHandler, ListMemoryConversationsToolHandler
from companion_v01.tools.handlers.memory_results import execute_retrieve_memory_tool
from companion_v01.tools.protocol.memory_references import MemoryModelReferences
from tests import test_memcore_sources_batch as fixtures


class MemoryModelReferenceTests(unittest.TestCase):
    context = fixtures.MemcoreSourcesBatchSmokeTests.context
    seed = fixtures.MemcoreSourcesBatchSmokeTests.seed

    def setUp(self):
        fixtures.MemcoreSourcesBatchSmokeTests.setUp(self)
        self.store = HostJobStore(Path(self.temporary.name) / "references.db")
        self.handlers = {cls.tool_type: cls(timeline_service=self.service, read_policy_provider=lambda: self.policy)
                         for cls in (BrowseMemoryToolHandler, OpenMemoryToolHandler, ReadMemoryTimelineToolHandler)}
        self.handlers["list_memory_conversations"] = ListMemoryConversationsToolHandler(read_policy_provider=lambda: self.policy)
        for handler in self.handlers.values():
            handler.reference_store = self.store

    def execute(self, tool, *, context=None, **arguments):
        handler = self.handlers[tool]
        call = handler.normalize_call({"type": tool, **arguments})
        return handler.execute(call=call, context=context or self.origin)

    @staticmethod
    def data(result):
        return json.loads(result.followup_context.splitlines()[1])

    def test_browse_match_sources_timeline_and_reopen(self):
        identifier = "episode-" + "abcdef0123456789" * 4
        self.seed(identifier, repeat=2)
        browse = self.execute("browse_memory", conversation="group:200", keywords=["原话"])
        card = self.data(browse)["cards"][0]
        self.assertEqual(card["memory_id"], "memory1")
        self.assertRegex(card["match_ref"], r"^match[1-9][0-9]*$")
        matched = self.execute("open_memory", match_ref=card["match_ref"])
        self.assertEqual(self.data(matched)["conversation"], "group:200")
        self.assertIn("的原话", matched.followup_context)
        opened = self.execute("open_memory", memory_id=card["memory_id"], view="sources", page_size=1)
        self.assertEqual(self.data(opened)["conversation"], "group:200")
        self.assertEqual(opened.trace_receipt["returned_memory_ids"], [identifier])
        self.assertRegex(opened.followup_envelope.continuation["cursor"], r"^page[1-9][0-9]*$")
        source = re.search(r'\[source_id="(source[1-9][0-9]*)"', opened.followup_context).group(1)
        # The original utterance contains the original ID; it is not rewritten.
        self.assertIn(identifier + "-raw-0 的原话", opened.followup_context)
        self.assertNotIn('[source_id="' + identifier, opened.followup_context)
        self.handlers["open_memory"].reference_store = HostJobStore(Path(self.temporary.name) / "references.db")
        continued = self.execute("open_memory", **opened.followup_envelope.continuation)
        self.assertEqual(self.data(continued)["conversation"], "group:200")
        timeline = self.execute("read_memory_timeline", anchor_source_id=source, before_turns=0, after_turns=0)
        self.assertEqual(self.data(timeline)["conversation"], "group:200")
        self.assertIn("的原话", timeline.followup_context)
        again = self.execute("browse_memory", conversation="group:200", keywords=["原话"])
        self.assertEqual(self.data(again)["cards"][0]["memory_id"], card["memory_id"])

    def test_batch_source_pages_keep_each_independent_continuation(self):
        self.seed("first")
        self.seed("second")
        browse = self.execute("browse_memory", conversation="group:200", keywords=["原话"])
        ids = [card["memory_id"] for card in self.data(browse)["cards"]]
        opened = self.execute("open_memory", memory_ids=ids, view="sources", page_size=1)
        data = self.data(opened)
        self.assertFalse(opened.followup_envelope.complete)
        for item in data["result"]["items"]:
            cursor = item["result"]["next_cursor"]
            self.assertRegex(cursor, r"^page[1-9][0-9]*$")
            continued = self.execute("open_memory", cursor=cursor)
            self.assertEqual(self.data(continued)["conversation"], "group:200")
        self.assertNotIn("mrc1.", opened.followup_context)
        self.assertNotIn("memory-v1:", opened.followup_context)
        self.assertNotIn("[memory_id=first]", opened.followup_context)
        self.assertNotIn("[memory_id=second]", opened.followup_context)

    def test_origins_are_distinct_and_policy_remains_authoritative(self):
        refs = MemoryModelReferences(self.store, self.origin)
        first = refs.memory_id("same-long-id", conversation="group:200")
        second = refs.memory_id("same-long-id", conversation="group:300")
        self.assertNotEqual(first, second)
        mixed = self.execute("open_memory", memory_ids=[first, second])
        self.assertIn("memory_ids_span_multiple_conversations", mixed.followup_context)
        conflict = self.execute("open_memory", memory_id=first, conversation="group:300")
        self.assertIn("memory_conversation_conflict", conflict.followup_context)
        other = replace(self.origin, character_pack_id="other")
        unknown = self.execute("open_memory", context=other, memory_id=first)
        self.assertIn("memory_reference_unknown", unknown.followup_context)
        self.cross_enabled = False
        denied = self.execute("open_memory", memory_id=first)
        self.assertIn("cross_conversation_disabled", denied.followup_context)

    def test_plain_long_ids_old_mem_kind_and_ordinary_errors(self):
        self.seed("plain-old-id")
        opened = self.execute("open_memory", conversation="group:200", memory_id="plain-old-id", view="card")
        self.assertEqual(self.data(opened)["memory_id"], "memory1")
        wrong_tool = self.execute("read_memory_timeline", cursor=MemoryModelReferences(self.store, self.origin).reference(
            "native", kind="page", tool="browse_memory", conversation="group:200"))
        self.assertIn("memory_reference_tool_mismatch", wrong_tool.followup_context)
        missing = self.execute("open_memory", memory_id="memory999")
        self.assertIn("memory_reference_unknown", missing.followup_context)
        wrong_kind = self.execute("open_memory", memory_id="source1")
        self.assertIn("memory_reference_kind_mismatch", wrong_kind.followup_context)
        refs = MemoryModelReferences(self.store, self.origin)
        arbitrary = {"view": "content", "result": {"memory_id": "user-json", "cursor": "user-cursor"},
                     "text": "source_id=plain-old-id memory_id=plain-old-id"}
        self.assertEqual(refs.present(arbitrary, tool="open_memory"), arbitrary)
        raw = {"receipt": {"request_hash": "internal"}, "result_hash": "internal", "source_descriptor": {"namespace": "private"},
               "view": "content", "result": {"result_hash": "literal user evidence"}}
        self.assertEqual(refs.present(raw, tool="open_memory"), {"view": "content", "result": raw["result"]})

    def test_conversation_directory_cursor_and_catalog_page(self):
        directory = self.execute("list_memory_conversations", limit=1)
        cursor = directory.followup_envelope.continuation["cursor"]
        self.assertRegex(cursor, r"^page[1-9][0-9]*$")
        self.assertNotIn("mrc1.", directory.followup_context)
        continued = self.execute("list_memory_conversations", cursor=cursor, limit=1)
        self.assertTrue(self.data(continued)["ok"])
        self.seed("one")
        self.seed("two")
        first = self.execute("browse_memory", conversation="group:200", keywords=["原话"], page_size=1)
        self.assertFalse(first.followup_envelope.complete)
        second = self.execute("browse_memory", **first.followup_envelope.continuation)
        self.assertEqual(self.data(second)["conversation"], "group:200")
        self.assertNotEqual(self.data(first)["cards"][0]["memory_id"], self.data(second)["cards"][0]["memory_id"])

    def test_private_physical_context_and_canonical_auto_card_share_reference(self):
        private = OwnerPrivateSessionPolicy(enabled=True, master_qq="12345", references=self.authority,
                                            manager=self.manager, store=self.policy.store)
        self.policy.private_policy = private
        desktop = {"user_id": "physical-desktop", "real_user_id": "master", "character_pack_id": "char-a", "client_mode": "desktop_pet"}
        private.stamp_desktop(desktop, owner_authenticated=True, character="char-a")
        context = ToolExecutionContext("master", "physical-desktop", 100, {}, character_pack_id="char-a",
            client_mode="desktop_pet", request_context=desktop)
        coordinates = dict(profile_user_id="master", session_id="master", character_pack_id="char-a")
        with private.scope(desktop, character="char-a"):
            system = self.manager._get_system(**context.memory_coordinates)
            self.assertEqual(system.namespace.conversation_id, "master")
            system.store.add_message(namespace=system.namespace, source_id="private-raw", role="user", content="私人原话", timestamp=100)
            system.store.add_summary(namespace=system.namespace, record={"summary_id": "private-card", "timestamp": 100,
                "memory_title": "私人主题", "diary_summary": "私人摘要", "source_ids": ["private-raw"]})
            auto = MemoryModelReferences(self.store, coordinates=coordinates).memory_id("private-card")
            browse = self.execute("browse_memory", context=context, keywords=["私人"])
            card = self.data(browse)["cards"][0]
            self.assertEqual(card["memory_id"], auto)
            opened = self.execute("open_memory", context=context, memory_id=auto, view="sources")
            self.assertEqual(self.data(opened)["conversation"], "master")
            self.assertIn("私人原话", opened.followup_context)
        group = MemoryModelReferences(self.store, self.origin)
        self.assertEqual(group.memory_id("same", conversation="current"), group.memory_id("same", conversation="group:100"))

    def test_explicit_retrieve_uses_short_node_and_source_without_changing_receipt(self):
        self.manager.append_standalone_message({"source_id": "retrieve-raw", "content": "检索验证的原话。",
            "timestamp": 1_777_700_000, "memory_metadata": {"retrieval_priority": "high"}}, role="user", **self.scope)
        self.system.store.add_summary(namespace=self.system.namespace, record={"summary_id": "retrieve-card", "timestamp": 1_777_700_001,
            "memory_title": "检索验证", "diary_summary": "原话摘要", "source_ids": ["retrieve-raw"]})
        card = self.data(self.execute("browse_memory", conversation="group:200", keywords=["原话"]))["cards"][0]
        engine = SimpleNamespace(job_store=self.store, store=self.policy.store, memcore_manager=self.manager, memory_read_policy=self.policy)
        result = execute_retrieve_memory_tool(engine, context=self.origin,
            call={"query": "原话", "within_memory_id": card["memory_id"], "source_layers": ["raw"]})
        self.assertIn("memory_id=" + card["memory_id"], result.followup_context)
        navigation = json.loads(result.followup_context.splitlines()[1])["navigation"]
        self.assertTrue(navigation, result.followup_context)
        self.assertRegex(navigation[0]["source_id"], r"^source[1-9][0-9]*$")
        self.assertNotIn("turn_id", navigation[0])
        self.assertEqual(result.state_updates["memory_retrieval"]["tool_call"]["within_memory_id"], "retrieve-card")
        self.assertTrue(all(not value.startswith("source") for value in result.trace_receipt["returned_source_ids"]))

    def test_memory_horizon_map_projects_short_memory_handles_and_opens_content_and_sources(self):
        self.manager.reference_store = self.store
        target = self.manager._get_system(
            profile_user_id="qq_group_shared_100",
            session_id="qq_group_shared_100",
            character_pack_id="char-a",
        )
        old_raw = "map-raw-oldest"
        old_ep = "map-ep-oldest"
        old_sem = "sem-oldest-64char-internal-id-0001"
        target.store.add_message(
            namespace=target.namespace,
            source_id=old_raw,
            role="user",
            content="九月初一起定下书桌配色与手账方案的原话",
            timestamp=1_760_000_000,
        )
        target.store.add_summary(
            namespace=target.namespace,
            record={
                "summary_id": old_ep,
                "diary_summary": "九月初讨论书桌配色的阶段摘要",
                "memory_title": "书桌配色讨论",
                "catalog_hint": "记录书桌暖色调和毛玻璃风格约定",
                "source_ids": [old_raw],
                "timestamp": 1_760_000_100,
                "is_semanticized": 1,
                "semantic_id": old_sem,
            },
        )
        target.store.mark_messages_summarized([old_raw], old_ep)

        visible_limit = int(target.config.semantic_visible_limit)
        total_semantics = visible_limit + 1
        for idx in range(total_semantics):
            is_oldest = idx == 0
            sid = old_sem if is_oldest else f"sem-recent-internal-id-{idx:04d}"
            ts = 1_760_000_200 + idx * 86_400
            target.store.add_semantic_summary(
                namespace=target.namespace,
                record={
                    "semantic_id": sid,
                    "timestamp": ts,
                    "last_reinforced_ts": ts,
                    "period_start_ts": ts - 3600,
                    "period_end_ts": ts,
                    "importance": 0.9,
                    "semantic_summary": f"第 {idx} 段长期记忆正文",
                    "memory_title": "最初的书桌约定" if is_oldest else f"近期长期主题 {idx}",
                    "catalog_hint": "记录九月初书桌配色与协作习惯" if is_oldest else f"记录近期第 {idx} 阶段进展",
                    "memory_metadata": {"entity_anchors": ["书桌", "塞西莉亚"] if is_oldest else [f"主题{idx}"]},
                    "source_summary_ids": [old_ep] if is_oldest else [],
                },
            )

        surface = self.manager.build_context_surface(
            profile_user_id="qq_group_shared_100",
            session_id="qq_group_shared_100",
            character_pack_id="char-a",
            provider_profile="openai_chat",
        )
        history_messages = surface["history_messages"]
        self.assertTrue(history_messages)
        overview = str(history_messages[0].get("content") or "")
        self.assertIn("【记忆总览】", overview)
        self.assertIn("【更早长期记忆地图（按时间正序）】", overview)
        self.assertIn("最初的书桌约定", overview)
        self.assertIn("记录九月初书桌配色与协作习惯", overview)
        self.assertNotIn(old_sem, overview)
        for idx in range(1, total_semantics):
            self.assertNotIn(f"sem-recent-internal-id-{idx:04d}", overview)

        match = re.search(r"- (memory[1-9][0-9]*) \| .*最初的书桌约定", overview)
        self.assertIsNotNone(match, overview)
        mapped_handle = match.group(1)

        browse = self.execute(
            "browse_memory",
            keywords=["书桌"],
            node_types=["semantic"],
        )
        browsed_handles = [card["memory_id"] for card in self.data(browse)["cards"]]
        self.assertIn(mapped_handle, browsed_handles)

        opened_content = self.execute("open_memory", memory_id=mapped_handle, view="content")
        self.assertEqual(self.data(opened_content)["memory_id"], mapped_handle)
        self.assertEqual(self.data(opened_content)["result"]["card"]["memory_id"], mapped_handle)
        self.assertIn("第 0 段长期记忆正文", opened_content.followup_context)
        self.assertIn(f'memory_id: "{mapped_handle}"', opened_content.followup_context)
        self.assertNotIn(old_sem, opened_content.followup_context)

        opened_batch_cards = self.execute("open_memory", memory_ids=[mapped_handle], view="card")
        batch_cards_data = self.data(opened_batch_cards)
        self.assertEqual(batch_cards_data["result"]["items"][0]["memory_id"], mapped_handle)
        self.assertEqual(
            batch_cards_data["result"]["items"][0]["result"]["catalog_hint"],
            "记录九月初书桌配色与协作习惯",
        )
        self.assertNotIn("【本页证据正文】", opened_batch_cards.followup_context)
        self.assertNotIn("reason=", opened_batch_cards.followup_context)
        self.assertNotIn(old_sem, opened_batch_cards.followup_context)

        opened_batch_content = self.execute("open_memory", memory_ids=[mapped_handle], view="content")
        self.assertIn(f"[memory_id={mapped_handle} status=ok]", opened_batch_content.followup_context)
        self.assertIn(f'memory_id: "{mapped_handle}"', opened_batch_content.followup_context)
        self.assertNotIn(old_sem, opened_batch_content.followup_context)

        opened_sources = self.execute("open_memory", memory_id=mapped_handle, view="sources")
        sources_payload = self.data(opened_sources)
        self.assertEqual(sources_payload["memory_id"], mapped_handle)
        child_card = sources_payload["result"]["sources"][0]
        self.assertEqual(child_card["memory_title"], "书桌配色讨论")
        self.assertEqual(child_card["catalog_hint"], "记录书桌暖色调和毛玻璃风格约定")
        self.assertRegex(child_card["memory_id"], r"^memory[1-9][0-9]*$")
        self.assertNotIn(old_ep, opened_sources.followup_context)

        opened_raw = self.execute("open_memory", memory_id=child_card["memory_id"], view="sources")
        self.assertIn("九月初一起定下书桌配色与手账方案的原话", opened_raw.followup_context)

        other = replace(self.origin, character_pack_id="other")
        rejected = self.execute("open_memory", context=other, memory_id=mapped_handle, view="content")
        self.assertIn("memory_reference_unknown", rejected.followup_context)
