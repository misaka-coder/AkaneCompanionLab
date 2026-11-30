"""Journal projection against a temporary native MemCore store only."""
import tempfile
import unittest
from unittest.mock import patch

import config

from companion_v01.memcore_integration.retrieval.navigation import MemcoreTimelineToolService
from tests.test_memcore_retention_anchor_slice import _manager


class JournalProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.manager = _manager(temp)
        self.addCleanup(self.manager.close)
        self.service = MemcoreTimelineToolService(memcore_manager=self.manager)
        self.coords = dict(profile_user_id="fixture", session_id="local", character_pack_id="test")
        self.system = self.manager._get_system(**self.coords, warm_index=False)
        self.core = self.manager._memcore_module
        self.enterContext(patch.object(config, "MEMORY_BACKEND", "memcore"))
        self.enterContext(patch.object(config, "FIXTURE_API_KEY", "synthetic-deployment-secret", create=True))

    def open(self, memory_id="episode", *, journal=True, view="content", **options):
        return self.service.open_memory(**self.coords, journal=journal, arguments={"memory_id": memory_id, "view": view, **options})

    def summary(self, ids=(), *, system=None, name="episode"):
        system = system or self.system
        return system.store.add_summary(namespace=system.namespace, record={
            "summary_id": name, "timestamp": 300, "diary_summary": "Fixture summary", "source_ids": list(ids),
            "memory_metadata": {"mood_tags": ["温暖", "synthetic-deployment-secret"], "entity_anchors": ["not a mood"]},
        })

    def test_mood_is_from_scoped_summary_and_only_exposed_to_explicit_journal(self):
        self.summary()
        self.assertEqual(self.open()["journal_mood_tags"], ["温暖", "[redacted]"])
        ordinary = self.open(journal=False)
        self.assertNotIn("journal_mood_tags", ordinary)
        other = self.manager._get_system(**{**self.coords, "session_id": "other"}, warm_index=False)
        self.summary(system=other, name="private-episode")
        denied = self.open("private-episode")
        self.assertNotIn("journal_mood_tags", denied)
        self.assertNotEqual(denied["status"], "ok")

    def test_selected_dialogue_preserves_literal_state_line_but_excludes_metadata_and_non_dialogue(self):
        text = "真实原话\nstate:\n这行确实属于正文\nAuthorization: Bearer synthetic-header-token"
        def entry(source_id, kind, origin, turn_role=None, semantic_text="not dialogue"):
            return self.core.TimelineEntryInput(source_id=source_id, kind=kind, origin=origin, turn_role=turn_role,
                timestamp=100, semantic_text=semantic_text, payload={"private_note": "PAYLOAD-SENTINEL"},
                trace_metadata={"trace_note": "TRACE-SENTINEL"})

        turn = self.system.begin_turn(stimuli=[entry("user-1", "message.user", "user", "stimulus", text)])
        done = self.system.complete_turn(turn_id=turn.turn_id, source_id="answer-1", semantic_text="正常回答",
                                         timestamp=101, provider_output_raw="正常回答")
        self.assertTrue(done.completed)
        self.system.store.add_message(namespace=self.system.namespace, source_id="other-utterance", timestamp=102,
                                      role="user", content="not selected")
        self.summary(["user-1", "answer-1"])
        options = dict(view="sources", page_size=1)
        journal = self.open(**options)
        self.assertTrue(journal["ok"], journal.get("reason"))
        self.assertNotIn("_host_evidence", journal)
        self.assertEqual(journal["journal_dialogues"], {
            "user-1": "真实原话\nstate:\n这行确实属于正文\nAuthorization: Bearer [redacted]", "answer-1": "正常回答",
        })
        ordinary = self.open(journal=False, **options)
        self.assertNotIn("journal_dialogues", ordinary)
        self.assertIn("_host_evidence", ordinary)
        self.assertEqual(journal["result"], ordinary["result"])

    def test_continuation_projects_only_current_native_page(self):
        for n in range(2):
            self.system.store.add_message(namespace=self.system.namespace, source_id=f"raw-{n}",
                timestamp=100 + n, role="user", content=f"dialogue {n}")
        self.summary(["raw-0", "raw-1"])
        first = self.open(view="sources", page_size=1)
        self.assertEqual(first["journal_dialogues"], {"raw-0": "dialogue 0"})
        second = self.service.open_memory(**self.coords, journal=True,
                                          arguments={"cursor": first["result"]["next_cursor"]})
        self.assertEqual(second["journal_dialogues"], {"raw-1": "dialogue 1"})

    def test_native_kind_origin_role_and_phase_must_agree(self):
        from companion_v01.memcore_integration.retrieval.journal_projection import _is_dialogue

        self.assertTrue(_is_dialogue("message.user", "user", "user", "stimulus"))
        for row in (("message.user", "environment", "user", "stimulus"),
                    ("message.user", "user", "assistant", "stimulus"),
                    ("message.assistant", "assistant", "assistant", "action"),
                    ("message.assistant.intermediate", "assistant", "assistant", "intermediate"),
                    ("tool.observation", "environment", "assistant", "observation")):
            with self.subTest(row=row):
                self.assertFalse(_is_dialogue(*row))
