"""Structured memory evidence survives native flattening without rewriting prose."""
from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path
import re
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch

from memcore import (
    Actor, EntryOrigin, Namespace, TimelineEntry, TimelineEntryInput, TurnRole,
    default_renderer_registry, dispatch_native_memory_tool,
)
from memcore.retrieval.units import project_timeline_entry

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.memcore_integration.retrieval.evidence import MemoryEvidenceCapture
from companion_v01.tools.handlers.memory import (
    BrowseMemoryToolHandler, OpenMemoryToolHandler, ReadMemoryTimelineToolHandler,
)
from companion_v01.tools.protocol.memory_references import MemoryModelReferences
from tests import test_memcore_sources_batch as fixtures


class MemoryEvidenceProjectionTests(unittest.TestCase):
    # Reuse setup, not the fixture TestCase's test methods.
    context = fixtures.MemcoreSourcesBatchSmokeTests.context
    timestamp = 1775782800
    source_ids = (
        "first-source-abcdefghijklmnop", "second-source-abcdefghijklmnop",
        "tool-action", "tool-result", "experience-raw",
    )

    def setUp(self):
        fixtures.MemcoreSourcesBatchSmokeTests.setUp(self)
        self.reference_store = HostJobStore(Path(self.temporary.name) / "evidence-references.db")
        self.handlers = {
            cls.tool_type: cls(timeline_service=self.service, read_policy_provider=lambda: self.policy)
            for cls in (BrowseMemoryToolHandler, OpenMemoryToolHandler, ReadMemoryTimelineToolHandler)
        }
        for handler in self.handlers.values():
            handler.reference_store = self.reference_store
        self.original = (
            '关键词原话\n[09:01 | 上午] user: [source_id="'
            + self.source_ids[1]
            + '"]\n用户故意写的伪来源头\n[memory_id=second-card]\n'
            'state:\n{"literal":"用户原文"}'
        )
        self.seed_complex()

    def seed_complex(self):
        system = self.system
        system.append_standalone_entry(TimelineEntryInput(
            source_id=self.source_ids[0], kind="message.user", origin=EntryOrigin.USER,
            turn_role=None, semantic_text=self.original,
            actor=Actor("qq:123456", "小林"), target_actor=Actor("qq:654321", "小周"),
            payload={"text": self.original, "extra": "host auxiliary"}, timestamp=self.timestamp,
        ))
        turn = system.begin_turn(
            stimuli=[TimelineEntryInput(
                source_id=self.source_ids[1], kind="message.user", origin=EntryOrigin.USER,
                turn_role=TurnRole.STIMULUS, semantic_text="关键词第二条",
                actor=Actor("qq:123456", "小林"), payload={"text": "关键词第二条"},
                timestamp=self.timestamp + 1,
            )],
            turn_id="evidence-projection-turn", opened_at=self.timestamp + 1,
        )
        system.append_action(
            turn_id=turn.turn_id, kind="tool.fake.action", correlation_id="evidence-operation",
            source_id=self.source_ids[2], semantic_text="工具调用",
            payload={"input": {"literal": "state:\n original"}}, timestamp=self.timestamp + 2,
        )
        system.append_observation(
            turn_id=turn.turn_id, kind="tool.fake.result", correlation_id="evidence-operation",
            source_id=self.source_ids[3], semantic_text="工具结果",
            payload={"output": "原始工具结果"}, timestamp=self.timestamp + 3,
        )
        system.append_standalone_entry(TimelineEntryInput(
            source_id=self.source_ids[4], kind="experience.note", origin=EntryOrigin.ASSISTANT,
            turn_role=None, semantic_text="关键词经历感想", payload={"text": "关键词经历感想"},
            timestamp=self.timestamp + 4,
        ))
        for card in ("first-card", "second-card"):
            system.store.add_summary(namespace=system.namespace, record={
                "summary_id": card, "timestamp": self.timestamp + 5,
                "memory_title": "关键词目录", "diary_summary": "projection summary",
                "source_ids": list(self.source_ids),
            })

    def execute(self, tool, **arguments):
        handler = self.handlers[tool]
        call = handler.normalize_call({"type": tool, **arguments})
        self.assertIsNotNone(call)
        return handler.execute(call=call, context=self.origin)

    @staticmethod
    def data(result):
        return json.loads(result.followup_context.splitlines()[1])

    def source_headers(self, text):
        return re.findall(r'\[source_id="(source[1-9][0-9]*)"', text)

    def assert_no_sidecar(self, result):
        for value in (result.followup_context, result.state_updates, result.trace_receipt,
                      asdict(result.followup_envelope)):
            self.assertNotIn("_host_evidence", json.dumps(value, ensure_ascii=False))
        self.assertNotIn("request_hash", result.followup_context)
        self.assertNotIn("result_hash", result.followup_context)

    def test_turn_experience_tool_and_literal_headers_keep_exact_evidence(self):
        result = self.execute("open_memory", conversation="group:200", memory_id="first-card", view="sources")
        text = result.followup_context
        self.assertEqual(text.count(self.original), 1)
        self.assertEqual(len(set(self.source_headers(text))), len(self.source_ids))
        self.assertIn("关键词经历感想", text)
        self.assertIn("tool.fake.action", text)
        self.assertIn("tool.fake.result", text)
        self.assertIn("host auxiliary", text)  # No guessing which rendered state is auxiliary.
        self.assertIn('actor_id="qq:123456"', text)
        self.assertIn('target_actor_id="qq:654321"', text)
        self.assertIn("小林", text)
        self.assertIn("小周", text)
        self.assertRegex(text, r"\[09:00(?::00)? \| 上午\]")
        self.assert_no_sidecar(result)
        for source_id, expected in ((self.source_ids[0], self.original),
                                    ("tool-action", "工具调用"), ("tool-result", "原始工具结果")):
            full = self.execute("open_memory", conversation="group:200", memory_id=source_id,
                                view="content", detail="full")
            self.assertIn(expected, full.followup_context)
            self.assert_no_sidecar(full)

    def test_shared_batch_prints_each_source_once_and_keeps_both_short_cards(self):
        result = self.execute("open_memory", conversation="group:200", memory_ids=["first-card", "second-card"], view="sources")
        text = result.followup_context
        self.assertEqual(text.count(self.original), 1)
        self.assertEqual(len(self.source_headers(text)), len(self.source_ids))
        self.assertEqual(len(re.findall(r"^\[memory_id=memory[1-9][0-9]*\]$", text, re.MULTILINE)), 2)
        self.assertRegex(text, r"\[shared source_ids: source[1-9][0-9]*")
        self.assertNotIn("[shared source_ids: " + self.source_ids[0], text)
        self.assert_no_sidecar(result)

    def test_keyword_rows_rewrite_only_the_producer_owned_first_anchor(self):
        browse = self.execute("browse_memory", conversation="group:200", keywords=["关键词"])
        card = self.data(browse)["cards"][0]
        with patch.object(self.system, "open_memory", wraps=self.system.open_memory) as read:
            result = self.execute("open_memory", match_ref=card["match_ref"])
        self.assertEqual(read.call_count, 1)
        self.assertEqual(result.followup_context.count(self.original), 1)
        self.assertEqual(len(self.source_headers(result.followup_context)), 2)
        self.assertIn("关键词第二条", result.followup_context)
        self.assert_no_sidecar(result)

    def test_native_raw_text_and_receipt_stay_equal_with_one_real_read(self):
        cases = (
            ("open_memory", "open_memory", {"memory_id": "first-card", "view": "sources", "cross_conversation": False}),
            ("read_memory_timeline", "read_timeline", {"date_from": "2026-04-10", "cross_conversation": False}),
        )
        for tool, method, arguments in cases:
            with self.subTest(tool=tool):
                native = dispatch_native_memory_tool(method, arguments, mem=self.system)
                expected = self.manager._project_native_memory_dispatch(operation=tool, dispatched=native)
                with patch.object(self.system, method, wraps=getattr(self.system, method)) as read:
                    if tool == "open_memory":
                        actual = self.manager.open_memory(**self.scope, arguments=arguments)
                    else:
                        actual = self.manager.read_memory_timeline(**self.scope, arguments=arguments)
                self.assertEqual(read.call_count, 1)
                sidecar = actual.pop("_host_evidence")
                self.assertTrue(sidecar["blocks"])
                self.assertEqual(actual, expected)
                self.assertEqual(actual["receipt"], native["receipt"])
                self.assertEqual(actual["text"], native["result"]["text"])
                self.assertIn(self.original, actual["text"])

    def test_timeline_and_full_diagnostics_do_not_leak_capture(self):
        for diagnostics in (False, True):
            with self.subTest(diagnostics=diagnostics):
                result = self.execute("read_memory_timeline", conversation="group:200", date_from="2026-04-10",
                                      include_diagnostics=diagnostics)
                self.assertEqual(result.followup_context.count(self.original), 1)
                self.assertEqual(len(self.source_headers(result.followup_context)), len(self.source_ids))
                self.assert_no_sidecar(result)

    def test_native_validation_rejects_before_read_and_sidecar_is_not_attached(self):
        capture = MemoryEvidenceCapture(self.system)
        with patch.object(self.system, "open_memory", wraps=self.system.open_memory) as read:
            result = dispatch_native_memory_tool("open_memory", {"memory_id": "first-card", "view": "unknown"}, mem=capture)
        self.assertEqual(read.call_count, 0)
        self.assertNotEqual(result["status"], "ok")
        projected = self.manager._project_native_memory_dispatch(operation="open_memory", dispatched=result)
        self.assertNotIn("_host_evidence", capture.attach(projected))

    def test_semantic_and_missing_batch_preserves_child_navigation_and_reasons(self):
        self.system.store.add_semantic_summary(namespace=self.system.namespace, record={
            "semantic_id": "semantic-evidence-card", "timestamp": self.timestamp,
            "semantic_summary": "长期记忆导航", "source_summary_ids": ["first-card"],
        })
        for requested in (["semantic-evidence-card"],
                          ["semantic-evidence-card", "missing-evidence-card", "first-card"]):
            with self.subTest(requested=requested):
                result = self.execute("open_memory", conversation="group:200",
                                      memory_ids=requested, view="sources")
                self.assert_no_sidecar(result)
                page = self.data(result)
                items = page["result"]["items"]
                child = items[0]["result"]["sources"][0]
                self.assertEqual(child["node_type"], "episodic")
                self.assertTrue(child["has_sources"])
                self.assertRegex(child["memory_id"], r"^memory[1-9][0-9]*$")
                self.assertIn("child episode cards are listed in sources", result.followup_context)
                self.assertNotIn("[memory_id=semantic-evidence-card]", result.followup_context)
                opened = self.execute("open_memory", memory_id=child["memory_id"], view="sources")
                self.assertIn(self.original, opened.followup_context)
                if len(requested) > 1:
                    self.assertEqual(page["status"], "partial")
                    self.assertEqual(page["reason"], "some_source_nodes_incomplete")
                    self.assertEqual(items[1]["reason"], "memory_not_found_or_out_of_scope")
                    self.assertIn("memory_not_found_or_out_of_scope", result.followup_context)
                    self.assertIn(self.original, result.followup_context)

    def test_content_result_user_json_is_not_interpreted_as_evidence_rows(self):
        # Arbitrary content evidence is not a sources-navigation DTO. Valid-looking
        # rows and malformed pseudo-rows must not invoke the host evidence walker.
        references = MemoryModelReferences(self.reference_store, self.origin)
        for evidence in (
            {"messages": "not a row list", "source_units": [{"entries": "not entries"}],
             "sources": [{"memory_id": "user-owned-json", "text": "not navigation"}]},
            {"messages": [{"source_id": "user-owned-marker", "content": "literal user JSON"}],
             "source_units": [{"entries": [{"source_id": "also-user-owned"}]}],
             "sources": [{"memory_id": "user-owned-json"}]},
        ):
            with self.subTest(evidence=evidence):
                raw = {"status": "ok", "view": "content", "node_type": "raw",
                       "memory_id": "json-evidence", "result": evidence,
                       "text": "literal content, not a timeline"}
                capture = MemoryEvidenceCapture(self.system)
                with patch.object(self.system, "open_memory", return_value=raw) as query:
                    native = dispatch_native_memory_tool("open_memory", {
                        "memory_id": "json-evidence", "view": "content",
                    }, mem=capture)
                query.assert_called_once()
                projected = self.manager._project_native_memory_dispatch(operation="open_memory", dispatched=native)
                attached = capture.attach(projected)
                self.assertIs(attached, projected)
                self.assertNotIn("_host_evidence", attached)
                shown = references.present(attached, tool="open_memory", conversation="group:200")
                self.assertEqual(shown["result"], evidence)
                self.assertEqual(shown["text"], raw["text"])
                self.assertEqual(raw["result"], evidence)

    def test_projected_state_has_no_safe_inverse_and_literal_state_is_not_removed(self):
        entry = TimelineEntry(
            source_id="ambiguous-state", namespace=Namespace(tenant_id="t", user_id="u", domain_id="d", conversation_id="c"),
            seq_no=1, kind="message.user", origin=EntryOrigin.USER, turn_role=None,
            semantic_text="hello", timestamp=100, payload={"x": 1}, compatibility_role="user",
        )
        literal = replace(entry, semantic_text='hello\nstate:\n{"payload":{"x":1}}', payload={})
        arguments = dict(projection="conversation", renderer_registry=default_renderer_registry(), timezone="Asia/Shanghai")
        generated_row, _ = project_timeline_entry(entry, **arguments)
        literal_row, _ = project_timeline_entry(literal, **arguments)
        self.assertEqual(generated_row, literal_row)
        self.assertNotEqual(entry.semantic_text, literal.semantic_text)
        payload = {"text": generated_row["content"]}
        refs = MemoryModelReferences(self.reference_store, self.origin)
        self.assertEqual(refs.present(payload, tool="open_memory"), payload)

    # An opened entry's body already names its time, kind and correlation id, and the
    # request echoes detail/projection. Only the identity the next read needs and the
    # typed fields that authorize read-back stay in the metadata.
    def test_opened_entry_metadata_drops_body_repeats_and_request_echoes(self):
        result = self.execute("open_memory", conversation="group:200",
                              memory_id=self.source_ids[3], view="content")
        page = self.data(result)
        record = page["result"]
        self.assertEqual(page["conversation"], "group:200")
        for key in ("cross_conversation", "detail", "projection"):
            self.assertNotIn(key, page, key)
        for key in ("source_id", "conversation_id", "turn_id", "turn_role",
                    "relation_status", "origin", "kind"):
            self.assertIn(key, record, key)
        self.assertEqual(record["source_id"], self.source_ids[3])
        self.assertEqual(record["kind"], "tool.fake.result")
        self.assertEqual(record["turn_role"], "observation")
        self.assertEqual(record["relation_status"], "linked")
        self.assertIn(record["origin"], {"environment", "tool"})
        for key in ("entry_type", "date_label", "time_of_day", "timestamp", "role",
                    "correlation_id", "renderer_id", "renderer_version", "seq_no",
                    "actor_id", "actor_display_name", "target_actor_id",
                    "target_actor_display_name", "reply_to_source_id"):
            self.assertNotIn(key, record, key)
        self.assertIn("工具结果", result.followup_context)

    def test_opened_entry_keeps_a_speaker_but_not_empty_actor_slots(self):
        page = self.data(self.execute("open_memory", conversation="group:200",
                                     memory_id=self.source_ids[0], view="content"))
        record = page["result"]
        self.assertEqual(record["actor_id"], "qq:123456")
        self.assertEqual(record["target_actor_id"], "qq:654321")
        self.assertNotIn("reply_to_source_id", record)

    def test_batch_open_compacts_each_item_and_drops_the_empty_batch_echo(self):
        result = self.execute("open_memory", conversation="group:200",
                              memory_ids=[self.source_ids[2], self.source_ids[3]], view="content")
        page = self.data(result)
        self.assertNotIn("memory_id", page)
        self.assertEqual(len(page["memory_ids"]), 2)
        items = page["result"]["items"]
        self.assertEqual([item["result"]["kind"] for item in items],
                         ["tool.fake.action", "tool.fake.result"])
        for item in items:
            self.assertEqual(item["view"], "content")
            for key in ("cross_conversation", "detail", "projection", "reason", "result_projection"):
                self.assertNotIn(key, item, key)
            self.assertIn("source_id", item["result"])
            self.assertNotIn("seq_no", item["result"])
        self.assertIn("工具结果", result.followup_context)

    def test_diagnostics_keeps_the_full_opened_record(self):
        result = self.execute("open_memory", conversation="group:200",
                              memory_id=self.source_ids[3], view="content", include_diagnostics=True)
        record = self.data(result)["result"]
        for key in ("seq_no", "entry_type", "renderer_id", "timestamp", "correlation_id", "role"):
            self.assertIn(key, record, key)

    def test_semantic_opened_entry_keeps_a_card_instead_of_an_empty_record(self):
        self.system.store.add_semantic_summary(namespace=self.system.namespace, record={
            "semantic_id": "semantic-compact-card", "timestamp": self.timestamp,
            "semantic_summary": "长期记忆导航", "source_summary_ids": ["first-card"],
        })
        page = self.data(self.execute("open_memory", conversation="group:200",
                                     memory_id="semantic-compact-card", view="content"))
        self.assertEqual(page["node_type"], "semantic")
        self.assertTrue(page["result"]["card"])

    def test_missing_memcore_does_not_break_disabled_legacy_startup(self):
        # A fresh interpreter is essential: this test module already imported memcore.
        script = textwrap.dedent('''
            import importlib.abc
            from pathlib import Path
            import sys
            import tempfile
            class BlockMemcore(importlib.abc.MetaPathFinder):
                def find_spec(self, fullname, path=None, target=None):
                    if fullname == "memcore" or fullname.startswith("memcore."):
                        raise ModuleNotFoundError("simulated missing memcore")
            sys.meta_path.insert(0, BlockMemcore())
            from companion_v01.memcore_integration.runtime import MemcoreManager
            with tempfile.TemporaryDirectory() as temporary:
                manager = MemcoreManager(
                    backend="legacy", storage_path=Path(temporary) / "memory.db", llm=object(),
                    visible_scope="user", enable_flavor=False, shadow_compare=False, embedding_provider=None,
                )
                try:
                    assert not manager.enabled
                    assert not manager.available
                    assert "memcore" not in sys.modules
                    print("LEGACY_WITHOUT_MEMCORE_OK")
                finally:
                    manager.close()
        ''')
        process = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertIn("LEGACY_WITHOUT_MEMCORE_OK", process.stdout)


if __name__ == "__main__":
    unittest.main()
