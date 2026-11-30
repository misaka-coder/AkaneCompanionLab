"""New answer display references preserve authoritative evidence and frozen history."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.memcore_integration.projection.renderers import (
    build_assistant_history_projection_adapter, configure_assistant_history_projection, question_answer_data,
)
from companion_v01.questions.service import QuestionService
from companion_v01.store import MemoryStore
from companion_v01.tools.protocol.references import object_reference, resolve_object_reference


class QuestionModelReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.records = MemoryStore(root / "host.db")
        self.questions = QuestionService(store=self.records)
        self.references = HostJobStore(root / "jobs.db")
        self.manager = MemcoreManager(backend="memcore", storage_path=root / "memory.db",
            visible_scope="conversation", enable_flavor=False, shadow_compare=False,
            llm=object(), embedding_provider=None, retrieval_mode="navigation")
        self.manager.reference_store = self.references
        self.addCleanup(self.manager.close)
        self.coords = dict(profile_user_id="owner", session_id="desktop-private", character_pack_id="cecilia")

    def answer_record(self, coords=None, *, source_id="question-answer-source"):
        coords = self.coords if coords is None else coords
        question = self.questions.publish(prompt="请选择输出方式", kind="single", options=[
            {"option_id": "short", "label": "完整选择标签"}, {"option_id": "table", "label": "表格"}],
            allow_custom=True, **coords)["question"]
        accepted = self.questions.answer(question["question_id"], question["revision"], ["short"],
            "真实自定义答案；不更改证据中的 UUID", "answer_0123456789abcdef0123456789abcdef", "desktop:master", **coords)
        record = self.records.add_message(**coords, role="user", content=accepted["event_text"],
            source_id=source_id, timestamp=100)
        record["source_message_id"] = accepted["source_id"]
        record["channel"] = "desktop"
        return question, accepted, record

    def open_answer(self, coords=None):
        coords = self.coords if coords is None else coords
        question, accepted, record = self.answer_record(coords)
        opened = self.manager.begin_input_turn(record, **coords,
            actor_stable_id="desktop:master", actor_display_name="主人")
        self.assertTrue(opened["ok"], opened)
        system = self.manager._get_system(**coords)
        entry = next(entry for entry in system.store.list_prompt_visible_entries(namespace=system.namespace)
                     if entry.source_id == record["source_id"])
        return question, accepted, record, opened, system, entry

    def test_new_answer_surface_and_frozen_provider_projection_match_without_raw_mutation(self):
        question, accepted, record, opened, system, entry = self.open_answer()
        reference = object_reference(self.references, kind="question", identifier=question["question_id"], coordinates=self.coords)
        self.assertEqual(entry.trace_metadata["question_answer_reference"], reference)
        self.assertEqual(entry.payload["text"], accepted["event_text"])
        self.assertEqual(entry.payload["message_id"], accepted["source_id"])
        self.assertEqual(entry.semantic_text, accepted["event_text"])
        self.assertEqual(entry.namespace.actor.stable_id, "desktop:master")
        self.assertEqual(entry.source_id, record["source_id"])
        self.assertEqual(resolve_object_reference(self.references, kind="question", reference=reference,
                                                 coordinates=self.coords), question["question_id"])
        for profile in ("openai_chat", "anthropic_messages", "openai_responses"):
            with self.subTest(profile=profile):
                current = system._projection.context_surface_payload(entry, provider_profile=profile)
                projected = system._projection.project_entries([entry], provider_profile=profile)[0]
                text = json.dumps(current, ensure_ascii=False)
                self.assertIn(reference, text)
                self.assertIn("完整选择标签", text)
                self.assertIn("真实自定义答案", text)
                self.assertIn("desktop:master", text)
                self.assertNotIn(question["question_id"], text)
                self.assertNotIn(accepted["answer"]["answer_id"], text)
                self.assertEqual(projected.source_ids, (record["source_id"],))
                self.assertEqual(current["content"], projected.payload["content"])
        surface = self.manager.build_context_surface(**self.coords, provider_profile="openai_chat",
            current_source_id=record["source_id"])
        self.assertTrue(surface["ok"], surface)
        self.assertIn(reference, json.dumps(surface["current_message"], ensure_ascii=False))
        self.assertNotIn(question["question_id"], json.dumps(surface["current_message"], ensure_ascii=False))
        # Repeat reads retain exact bytes and do not change source evidence.
        again = self.manager.build_context_surface(**self.coords, provider_profile="openai_chat",
            current_source_id=record["source_id"])
        self.assertEqual(again["current_message"], surface["current_message"])
        self.assertEqual(self.records.get_message_by_source_id(record["source_id"])["content"], accepted["event_text"])

    def test_preexisting_unmarked_answer_retains_its_original_projection(self):
        question, accepted, record, opened, system, entry = self.open_answer()
        legacy = replace(entry, trace_metadata={})
        original = build_assistant_history_projection_adapter(renderer_registry=system.renderer_registry,
                                                              timezone=system.timezone)
        for profile in ("openai_chat", "anthropic_messages", "openai_responses"):
            payload = original.context_surface_payload(legacy, provider_profile=profile)
            self.assertIn(question["question_id"], json.dumps(payload, ensure_ascii=False))
            self.assertIn(accepted["answer"]["answer_id"], json.dumps(payload, ensure_ascii=False))
        self.assertEqual(legacy.payload, entry.payload)

    def test_child_scope_uses_the_question_domain_coordinates(self):
        coords = dict(profile_user_id="subagent_0123", session_id="subagent_0123", character_pack_id="")
        question, accepted, record, opened, system, entry = self.open_answer(coords)
        reference = entry.trace_metadata["question_answer_reference"]
        self.assertEqual(resolve_object_reference(self.references, kind="question", reference=reference,
                                                 coordinates=coords), question["question_id"])
        with self.assertRaisesRegex(ValueError, "question_reference_unknown"):
            resolve_object_reference(self.references, kind="question", reference=reference, coordinates=self.coords)

    def test_new_automatic_memory_cards_share_navigation_mapping_and_keep_frozen_cards(self):
        from companion_v01.tools.protocol.memory_references import MemoryModelReferences
        question, accepted, record, opened, system, entry = self.open_answer()
        refs = MemoryModelReferences(self.references, coordinates=self.coords)
        for profile in ("openai_chat", "anthropic_messages", "openai_responses"):
            with self.subTest(profile=profile):
                old_id = f"existing_episode_{profile}_0123456789abcdef"
                system.store.add_summary(namespace=system.namespace, record={
                    "summary_id": old_id, "timestamp": 1, "diary_summary": "原来冻结的阶段卡片"})
                configure_assistant_history_projection(system)
                before = self.manager.build_context_surface(**self.coords, provider_profile=profile,
                    current_source_id=record["source_id"])
                self.assertTrue(before["ok"], before)
                self.assertIn(old_id, json.dumps(before["history_messages"], ensure_ascii=False))
                configure_assistant_history_projection(system, reference_store=self.references, coordinates=self.coords)
                for kind, field, new_id in (("memory.episode_summary", "summary_id", f"new_episode_{profile}"),
                                             ("memory.semantic_summary", "semantic_id", f"new_semantic_{profile}")):
                    source_record = {field: new_id, "timestamp": 2, "diary_summary": "新阶段正文",
                                     "semantic_summary": "新长期正文", "source_ids": [entry.source_id]}
                    add = system.store.add_summary if field == "summary_id" else system.store.add_semantic_summary
                    stored = add(namespace=system.namespace, record=source_record)
                    original_record = json.loads(json.dumps(stored))
                    projected = system._projection.project_memory_record(stored,
                        provider_profile=profile, source_id=new_id)
                    reference = refs.memory_id(new_id)
                    self.assertIn(reference, json.dumps(projected.payload, ensure_ascii=False))
                    self.assertEqual(projected.source_ids, (new_id,))
                    self.assertEqual(stored[field], new_id)
                    self.assertEqual(stored, original_record)
                    self.assertEqual(source_record["source_ids"], [entry.source_id])
                    self.assertEqual(refs.resolve_call({"memory_id": reference}, tool="open_memory")["memory_id"], new_id)
                after = self.manager.build_context_surface(**self.coords, provider_profile=profile,
                    current_source_id=record["source_id"])
                self.assertTrue(after["ok"], after)
                for message in before["history_messages"]:
                    self.assertIn(message, after["history_messages"])
                text = json.dumps(after["history_messages"], ensure_ascii=False)
                self.assertIn(old_id, text)
                self.assertNotIn(f"new_episode_{profile}", text)
                self.assertNotIn(f"new_semantic_{profile}", text)

    def test_observed_answer_keeps_ordinary_user_projection(self):
        question, accepted, record = self.answer_record()
        record["observed_only"] = True
        system = self.manager._get_system(**self.coords)
        item = self.manager._build_timeline_input(record=record, role="user", observed=True, turn_role=None)
        self.assertNotIn("question_answer_reference", item.trace_metadata)

    def test_unstructured_or_malformed_answers_are_not_inferred(self):
        question, accepted, record = self.answer_record()
        for text in ("普通问题与回答", accepted["event_text"] + "\nadditional text",
                     accepted["event_text"].replace('"selected": [', '"selected": "invalid", "discarded": [')):
            with self.subTest(text=text):
                self.assertIsNone(question_answer_data(text))
                self.assertEqual(self.manager._question_answer_reference({**record, "content": text}), {})


if __name__ == "__main__":
    unittest.main()
