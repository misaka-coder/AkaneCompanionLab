"""Completion-display retry identity against isolated, real MemCore stores."""
from __future__ import annotations

import copy
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.memcore_integration.runtime import MemcoreManager


class CompletionBoundaryIdempotencyTests(unittest.TestCase):
    scope = dict(profile_user_id="boundary-user", session_id="boundary-session",
                 character_pack_id="fixture")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="akane-boundary-identity-")
        self.addCleanup(temp.cleanup)
        self.manager = MemcoreManager(
            backend="memcore", storage_path=Path(temp.name) / "memory.db",
            visible_scope="conversation", enable_flavor=True, shadow_compare=False,
            llm=SimpleNamespace(), embedding_provider=None, retrieval_mode="navigation",
        )
        self.addCleanup(self.manager.close)
        self.assertTrue(self.manager.available, self.manager._reason)
        opened = self.manager.begin_input_turn(
            {"source_id": "boundary-input", "content": "fixture", "timestamp": 100},
            **self.scope,
        )
        self.assertTrue(opened["ok"], opened)
        self.turn_id = opened["turn_id"]
        self.source_id = "completion:fixture:boundary:" + self.turn_id
        self.event = {"event_type": "task.work.completed", "source": "host.jobs",
                      "fields": {"job_id": "fixture", "completion_event_id": "completion:fixture",
                                 "content": "exact result", "status": "succeeded"}}

    def append(self, *, event=None, **overrides):
        arguments = dict(source_id=self.source_id, turn_id=self.turn_id, **self.scope)
        arguments.update(overrides)
        return self.manager.append_completion_boundary_event(
            self.event if event is None else event, **arguments,
        )

    def entries(self):
        system = self.manager._get_system(**self.scope)
        return system.get_turn_entries(self.turn_id)

    def test_identical_retry_keeps_one_entry_and_first_timestamp(self):
        first = self.append(timestamp=101)
        retry = self.append(timestamp=999)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["status"], "recorded")
        self.assertTrue(retry["ok"], retry)
        self.assertEqual(retry["status"], "already_recorded")
        matches = [entry for entry in self.entries() if entry.source_id == self.source_id]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].timestamp, 101)

    def test_simultaneous_retries_append_once(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.append(timestamp=101), range(4)))
        self.assertTrue(all(result["ok"] for result in results), results)
        self.assertEqual(sum(result["status"] == "recorded" for result in results), 1)
        self.assertEqual(sum(entry.source_id == self.source_id for entry in self.entries()), 1)

    def test_changed_fields_or_turn_conflict_without_mutating_original(self):
        self.assertTrue(self.append()["ok"])
        for field, value in (("content", "different"), ("job_id", "other"), ("extra", "added")):
            event = copy.deepcopy(self.event)
            event["fields"][field] = value
            changed = self.append(event=event)
            self.assertFalse(changed["ok"], changed)
            self.assertEqual(changed["reason"], "completion_boundary_source_id_conflict")
        mismatch = self.append(turn_id="a-different-turn")
        self.assertFalse(mismatch["ok"], mismatch)
        self.assertEqual(mismatch["reason"], "completion_boundary_source_id_conflict")
        self.assertEqual(self.manager._store.get_record_by_source_id(self.source_id)["payload"]["content"],
                         "exact result")

    def test_existing_source_cannot_be_reused_across_any_hard_scope(self):
        self.assertTrue(self.append()["ok"])
        for name in ("profile_user_id", "session_id", "character_pack_id"):
            result = self.append(**{name: "another-owner"})
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["reason"], "source_id_owned_by_other_namespace")

    def test_closed_turn_identical_read_is_allowed_but_new_write_is_not(self):
        self.assertTrue(self.append()["ok"])
        system = self.manager._get_system(**self.scope)
        system.abort_turn(self.turn_id, reason="fixture_done")
        retry = self.append()
        self.assertTrue(retry["ok"], retry)
        self.assertEqual(retry["status"], "already_recorded")
        new = self.append(source_id=self.source_id + ":new")
        self.assertFalse(new["ok"], new)
        self.assertEqual(new["reason"], "turn_not_open")

    def test_general_append_stays_strict_even_for_matching_boundary(self):
        self.assertTrue(self.append()["ok"])
        duplicate = self.manager.append_standalone_event(
            self.event, source_id=self.source_id, turn_id=self.turn_id, **self.scope,
        )
        self.assertFalse(duplicate["ok"], duplicate)
        self.assertEqual(duplicate["reason"], "timeline_entry_source_id_conflict")

    def test_only_host_job_completion_events_are_accepted(self):
        for name, value in (("event_type", "task.other"), ("source", "external"), ("fields", [])):
            event = copy.deepcopy(self.event)
            event[name] = value
            result = self.append(event=event)
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["reason"], "host_job_completion_boundary_required")
        for arguments in ({"turn_id": ""}, {"source_id": ""}):
            self.assertFalse(self.append(**arguments)["ok"])
        self.assertIsNone(self.manager._store.get_record_by_source_id(self.source_id))

    def test_noncompletion_kind_or_role_collision_is_not_idempotent(self):
        collision = {"event_type": "task.other", "source": "host.jobs", "fields": self.event["fields"]}
        written = self.manager.append_standalone_event(
            collision, source_id=self.source_id, turn_id=self.turn_id, **self.scope,
        )
        self.assertTrue(written["ok"], written)
        result = self.append()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "completion_boundary_source_id_conflict")

    def test_lookup_failure_remains_failure_not_already_recorded(self):
        with patch.object(self.manager._store, "get_record_by_source_id",
                          side_effect=RuntimeError("fixture_read_failure")):
            result = self.append()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "fixture_read_failure")
        self.assertIsNone(self.manager._store.get_record_by_source_id(self.source_id))


if __name__ == "__main__":
    unittest.main()
