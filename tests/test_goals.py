from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from companion_v01.goals import GoalService
from companion_v01.goals.service import (
    MAX_CHECKLIST_ITEMS, MAX_CHECKLIST_TEXT_LENGTH, MAX_GOAL_ID_LENGTH, MAX_GOAL_TEXT_LENGTH,
)
from companion_v01.store import MemoryStore


class GoalServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = MemoryStore(Path(self.temp.name))
        self.service = GoalService(store=self.store)
        self.scope = dict(profile_user_id="profile-a", session_id="session-a", character_pack_id="cecilia")

    def create(self, **kwargs):
        return self.service.create("完成跨回合任务", **self.scope, **kwargs)["goal"]

    def update(self, goal, **changes):
        return self.service.update(goal["goal_id"], goal["revision"], changes, **self.scope)

    def test_empty_then_create_and_reopen_preserves_goal_and_revisions(self):
        self.assertIsNone(self.service.get_current(**self.scope))
        self.assertEqual(self.service.list_goals(**self.scope), [])
        goal = self.create(timestamp=20, completion_criteria="有验收结果", next_step="写测试")
        self.assertEqual(goal["revision"], 1)
        self.assertIsNone(goal["checklist"])
        updated = self.update(goal, progress="进行中")["goal"]
        service = GoalService(store=MemoryStore(Path(self.temp.name)))
        self.assertEqual(service.get_current(**self.scope), updated)
        self.assertEqual(service.get(goal["goal_id"], **self.scope), updated)
        self.assertEqual(service.get_revision(goal["goal_id"], 1, **self.scope), goal)
        self.assertEqual(service.get_revision(goal["goal_id"], 2, **self.scope), updated)
        self.assertIsNone(service.get_revision(goal["goal_id"], 3, **self.scope))

    def test_all_scope_coordinates_isolate_reads_writes_and_history(self):
        goal = self.create()
        for name, other in (("profile_user_id", "other"), ("session_id", "other"), ("character_pack_id", "other")):
            with self.subTest(name=name):
                scope = {**self.scope, name: other}
                self.assertIsNone(self.service.get_current(**scope))
                self.assertIsNone(self.service.get(goal["goal_id"], **scope))
                self.assertIsNone(self.service.get_revision(goal["goal_id"], 1, **scope))
                self.assertEqual(self.service.list_goals(**scope), [])
                self.assertEqual(self.service.update(goal["goal_id"], 1, {"progress": "oops"}, **scope)["status"], "not_found")
                self.assertTrue(self.service.create("separate", **scope)["ok"])
        self.assertEqual(self.service.get_current(**self.scope), goal)

    def test_create_conflicts_with_every_nonterminal_status(self):
        goal = self.create()
        for status in ("active", "paused", "blocked"):
            goal = self.update(goal, status=status)["goal"]
            conflict = self.service.create("not allowed", **self.scope)
            self.assertFalse(conflict["ok"])
            self.assertEqual(conflict["status"], "conflict")
            self.assertEqual(conflict["goal"], goal)
        self.assertEqual(len(self.service.list_goals(**self.scope)), 1)

    def test_terminal_is_current_and_cannot_be_changed_or_reopened(self):
        for status in ("complete", "cancelled"):
            with self.subTest(status=status):
                goal = self.create()
                terminal = self.update(goal, status=status)["goal"]
                self.assertEqual(self.service.get_current(**self.scope), terminal)
                for changes in ({"status": "active"}, {"progress": "late"}, {"status": status}):
                    result = self.service.update(goal["goal_id"], terminal["revision"], changes, **self.scope)
                    self.assertEqual(result["status"], "terminal")
                next_goal = self.create(timestamp=1)
                self.assertEqual(self.service.get_current(**self.scope), next_goal)
                self.assertEqual(self.service.get(goal["goal_id"], **self.scope), terminal)
                self.update(next_goal, status="cancelled")

    def test_partial_update_and_null_empty_checklist_semantics(self):
        checklist = [{"text": "验收", "done": True}]
        goal = self.create(checklist=checklist, progress="keep", next_step="keep")
        checklist[0]["text"] = "mutated caller"
        self.assertEqual(goal["checklist"][0]["text"], "验收")
        goal = self.update(goal, blocker="原因", status="blocked")["goal"]
        self.assertEqual(goal["progress"], "keep")
        self.assertEqual(goal["next_step"], "keep")
        self.assertEqual(goal["checklist"], [{"text": "验收", "done": True}])
        self.assertEqual(goal["status"], "blocked")
        goal = self.update(goal, blocker="", progress="", checklist=[])["goal"]
        self.assertEqual(goal["blocker"], "")
        self.assertEqual(goal["checklist"], [])
        goal = self.update(goal, checklist=None, status="paused")["goal"]
        self.assertIsNone(goal["checklist"])
        self.assertEqual(self.update(goal, status="active")["goal"]["status"], "active")

    def test_stale_revision_cannot_override_or_add_history(self):
        goal = self.create()
        latest = self.update(goal, progress="new")["goal"]
        result = self.update(goal, progress="old")
        self.assertEqual(result["status"], "revision_conflict")
        self.assertEqual(result["goal"], latest)
        self.assertIsNone(self.service.get_revision(goal["goal_id"], 3, **self.scope))
        self.assertEqual(self.service.get_revision(goal["goal_id"], 1, **self.scope), goal)

    def test_invalid_updates_are_atomic(self):
        goal = self.create()
        cases = [{}, {"unknown": 1}, {"objective": " "}, {"progress": None},
                 {"status": "completed"}, {"status": True}, {"checklist": "x"},
                 {"checklist": ["x"]}, {"checklist": [{"text": "x", "done": 1}]},
                 {"checklist": [{"text": "", "done": False}]},
                 {"checklist": [{"text": "x", "done": False, "extra": 1}]},
                 {"revision": 99}, {"created_at": 0}, {"progress": "changed", "objective": ""}]
        for changes in cases:
            with self.subTest(changes=changes):
                self.assertEqual(self.service.update(goal["goal_id"], 1, changes, **self.scope)["status"], "invalid")
                self.assertEqual(self.service.get_current(**self.scope), goal)
        for revision in (True, False, 0, -1, "1", 1.0, None, 2**63):
            with self.subTest(revision=revision):
                self.assertEqual(self.service.update(goal["goal_id"], revision, {"progress": "x"}, **self.scope)["status"], "invalid")

    def test_invalid_create_scope_and_timestamp_never_defaults_to_master(self):
        for objective in ("", " ", None, True):
            self.assertEqual(self.service.create(objective, **self.scope)["status"], "invalid")
        for name, value in (("profile_user_id", ""), ("session_id", " "),
                            ("profile_user_id", None), ("character_pack_id", "../bad")):
            scope = {**self.scope, name: value}
            self.assertEqual(self.service.create("x", **scope)["status"], "invalid")
            with self.assertRaises(ValueError):
                self.service.get_current(**scope)
        for timestamp in (True, "10", -1, 1.5, 2**63):
            self.assertEqual(self.service.create("x", timestamp=timestamp, **self.scope)["status"], "invalid")
        with self.assertRaises(TypeError):
            self.service.create("missing coordinates")
        self.assertIsNone(self.service.get_current(**self.scope))
        scope = {**self.scope, "character_pack_id": ""}
        self.assertTrue(self.service.create("legacy empty pack", **scope)["ok"])

    def test_pagination_is_stable_creation_order_not_timestamp_or_updates(self):
        goals = []
        for timestamp in (100, 50, 0):
            goal = self.create(timestamp=timestamp)
            goals.append(self.update(goal, status="complete")["goal"])
        expected = list(reversed(goals))
        self.assertEqual(self.service.list_goals(**self.scope), expected)
        self.assertEqual(self.service.list_goals(limit=1, offset=1, **self.scope), expected[1:2])
        self.assertEqual(self.service.list_goals(offset=10, **self.scope), [])
        for limit in (0, True, 101, -1):
            with self.assertRaises(ValueError):
                self.service.list_goals(limit=limit, **self.scope)
        for offset in (-1, True, 1.5, 2**63):
            with self.assertRaises(ValueError):
                self.service.list_goals(offset=offset, **self.scope)

    def test_domain_size_limits_apply_without_tool_schema(self):
        text = "x" * MAX_GOAL_TEXT_LENGTH
        item = {"text": "x" * MAX_CHECKLIST_TEXT_LENGTH, "done": False}
        goal = self.service.create(text, completion_criteria=text, progress=text, next_step=text,
            checklist=[item] * MAX_CHECKLIST_ITEMS, **self.scope)["goal"]
        for field in ("objective", "completion_criteria", "progress", "next_step", "blocker"):
            self.assertEqual(self.update(goal, **{field: text + "x"})["status"], "invalid")
        self.assertEqual(self.update(goal, checklist=[item] * (MAX_CHECKLIST_ITEMS + 1))["status"], "invalid")
        self.assertEqual(self.update(goal, checklist=[{"text": item["text"] + "x", "done": False}])["status"], "invalid")
        self.assertEqual(self.service.create(text + "x", **self.scope)["status"], "invalid")
        self.assertEqual(self.service.update("g" * (MAX_GOAL_ID_LENGTH + 1), 1,
            {"progress": "x"}, **self.scope)["status"], "invalid")
        self.assertEqual(self.service.get_current(**self.scope), goal)

    def test_profile_and_session_values_are_not_silently_merged(self):
        goal = self.create()
        for field in ("profile_user_id", "session_id"):
            scope = {**self.scope, field: " " + self.scope[field] + " "}
            self.assertIsNone(self.service.get_current(**scope))
            separate = self.service.create("separate", **scope)["goal"]
            self.assertEqual(separate[field], scope[field])
        self.assertEqual(self.service.get_current(**self.scope), goal)

    def test_concurrent_create_across_store_instances_has_one_winner(self):
        services = [GoalService(store=MemoryStore(Path(self.temp.name))) for _ in range(6)]
        barrier = threading.Barrier(len(services))
        def create(service):
            barrier.wait()
            return service.create("concurrent", **self.scope)
        with ThreadPoolExecutor(max_workers=len(services)) as executor:
            results = list(executor.map(create, services))
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual({result["status"] for result in results}, {"created", "conflict"})
        self.assertEqual(len({result["goal"]["goal_id"] for result in results}), 1)
        self.assertEqual(len(self.service.list_goals(**self.scope)), 1)

    def test_concurrent_cas_update_across_store_instances_has_one_winner(self):
        goal = self.create()
        services = [GoalService(store=MemoryStore(Path(self.temp.name))) for _ in range(6)]
        barrier = threading.Barrier(len(services))
        def update(item):
            index, service = item
            barrier.wait()
            return service.update(goal["goal_id"], 1, {"progress": str(index)}, **self.scope)
        with ThreadPoolExecutor(max_workers=len(services)) as executor:
            results = list(executor.map(update, enumerate(services)))
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual({result["status"] for result in results}, {"updated", "revision_conflict"})
        self.assertEqual(self.service.get_current(**self.scope)["revision"], 2)
        self.assertIsNone(self.service.get_revision(goal["goal_id"], 3, **self.scope))

    def test_history_failure_rolls_back_create_and_update(self):
        with self.store._connect() as conn:
            conn.execute("CREATE TRIGGER fail_goal_history BEFORE INSERT ON goal_revisions BEGIN SELECT RAISE(ABORT, 'history_failed'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "history_failed"):
            self.create()
        self.assertIsNone(self.service.get_current(**self.scope))
        with self.store._connect() as conn:
            conn.execute("DROP TRIGGER fail_goal_history")
        goal = self.create()
        with self.store._connect() as conn:
            conn.execute("CREATE TRIGGER fail_goal_history BEFORE INSERT ON goal_revisions BEGIN SELECT RAISE(ABORT, 'history_failed'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "history_failed"):
            self.update(goal, progress="rollback")
        self.assertEqual(self.service.get_current(**self.scope), goal)
        self.assertIsNone(self.service.get_revision(goal["goal_id"], 2, **self.scope))

    def test_reset_keeps_durable_goal_and_history(self):
        goal = self.create()
        self.store.reset()
        self.assertEqual(self.service.get_current(**self.scope), goal)
        self.assertEqual(self.service.get_revision(goal["goal_id"], 1, **self.scope), goal)


if __name__ == "__main__":
    unittest.main()
