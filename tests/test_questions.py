"""Durable question lifecycle, revision races and idempotent human acceptance."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from companion_v01.questions import QuestionService
from companion_v01.questions.service import MAX_QUESTION_TEXT_LENGTH, MAX_OPTIONS, MAX_CUSTOM_LENGTH
from companion_v01.store import MemoryStore


class QuestionServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.store = MemoryStore(self.path)
        self.service = QuestionService(store=self.store)
        self.scope = dict(profile_user_id="owner", session_id="private", character_pack_id="cecilia")

    def publish(self, **values):
        fields = dict(prompt="选择路线", kind="single", options=[
            {"option_id": "first", "label": "路线一"}, {"option_id": "second", "label": "路线二"}])
        return self.service.publish(**{**fields, **values}, **self.scope)["question"]

    def answer(self, question, **values):
        data = dict(question_id=question["question_id"], expected_revision=question["revision"],
                    selected=["first"], custom="", answer_id="answer_one", actor_id="desktop:master")
        return self.service.answer(**{**data, **values}, **self.scope)

    def test_empty_publish_immediate_pending_and_reopen(self):
        self.assertEqual(self.service.list_questions(**self.scope), [])
        question = self.publish(timestamp=100)
        self.assertEqual((question["revision"], question["status"], question["created_at"]), (1, "pending", 100))
        self.assertIsNone(question["answer"])
        reopened = QuestionService(store=MemoryStore(self.path))
        self.assertEqual(reopened.get(question["question_id"], **self.scope), question)
        self.assertEqual(reopened.get_revision(question["question_id"], 1, **self.scope), question)

    def test_answer_persists_human_identity_and_complete_event_without_claiming_consumption(self):
        question = self.publish()
        result = self.answer(question)
        self.assertEqual((result["status"], result["answer"]["status"], result["answer"]["delivery_status"]),
                         ("accepted", "accepted", "pending"))
        self.assertEqual(result["source_id"], "question_answer:answer_one")
        self.assertIn("路线一", result["event_text"])
        self.assertIn("desktop:master", result["event_text"])
        self.assertEqual((result["question"]["status"], result["question"]["revision"]), ("answered", 2))
        reopened = QuestionService(store=MemoryStore(self.path))
        again = reopened.answer(question["question_id"], 1, ["first"], "", "answer_one", "desktop:master", **self.scope)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["event_text"], result["event_text"])
        self.assertEqual(again["answer"], result["answer"])
        self.assertEqual(reopened.get_revision(question["question_id"], 1, **self.scope), question)

    def test_same_answer_id_different_content_revision_actor_or_question_conflicts(self):
        question = self.publish()
        self.assertTrue(self.answer(question)["ok"])
        for values in ({"selected": ["second"]}, {"expected_revision": 2}, {"actor_id": "qq:123"},
                       {"custom": "different"}, {"question_id": self.publish()["question_id"]}):
            with self.subTest(values=values):
                self.assertEqual(self.answer(question, **values)["reason"], "question_answer_id_conflict")

    def test_update_preserves_ids_and_rejects_old_answer(self):
        question = self.publish()
        result = self.service.update(question["question_id"], 1, {"prompt": "新问题"}, **self.scope)
        self.assertEqual(result["question"]["options"], question["options"])
        self.assertEqual(self.answer(question)["status"], "revision_conflict")
        self.assertTrue(self.answer(result["question"])["ok"])
        self.assertEqual(self.service.update(question["question_id"], 2, {"prompt": "late"}, **self.scope)["status"],
                         "revision_conflict")

    def test_withdraw_close_reject_late_answers_and_mutations(self):
        for operation in ("withdraw", "close"):
            with self.subTest(operation=operation):
                question = self.publish()
                result = getattr(self.service, operation)(question["question_id"], 1, **self.scope)
                self.assertIn(result["status"], {"withdrawn", "closed"})
                self.assertEqual(self.answer(question)["status"], "revision_conflict")
                self.assertEqual(self.answer(result["question"])["status"], "terminal")
                self.assertEqual(self.service.update(question["question_id"], 2, {"prompt": "revive"}, **self.scope)["status"], "terminal")

    def test_every_scope_coordinate_isolates_read_write_answer_and_history(self):
        question = self.publish()
        for key in self.scope:
            scope = {**self.scope, key: "other"}
            with self.subTest(key=key):
                self.assertIsNone(self.service.get(question["question_id"], **scope))
                self.assertEqual(self.service.list_questions(**scope), [])
                self.assertIsNone(self.service.get_revision(question["question_id"], 1, **scope))
                self.assertEqual(self.service.answer(question["question_id"], 1, ["first"], "", "x", "human", **scope)["status"], "not_found")
                self.assertEqual(self.service.close(question["question_id"], 1, **scope)["status"], "not_found")
        self.assertEqual(self.service.get(question["question_id"], **self.scope), question)

    def test_multiple_and_custom_and_free_text(self):
        question = self.publish(kind="multiple", allow_custom=True)
        result = self.answer(question, selected=["second", "first"], custom="补充")
        self.assertTrue(result["ok"])
        self.assertTrue(self.answer(question, selected=["first", "second"], custom="补充")["duplicate"])
        self.assertTrue(self.answer(self.publish(allow_custom=True), selected=[], custom="其他", answer_id="custom")["ok"])
        self.assertTrue(self.answer(self.publish(kind="text", options=[]), selected=[], custom="完整回答", answer_id="text")["ok"])

    def test_invalid_answer_variants_leave_pending(self):
        question = self.publish()
        for values in ({"selected": []}, {"selected": ["missing"]}, {"selected": ["first", "first"]},
                       {"selected": ["first", "second"]}, {"custom": "not allowed"}, {"selected": "first"},
                       {"expected_revision": True}, {"answer_id": "bad id"}, {"actor_id": ""},
                       {"custom": "x" * (MAX_CUSTOM_LENGTH + 1)}, {"selected": [1]}, {"selected": [[]]}):
            with self.subTest(values=values):
                result = self.answer(question, **values)
                self.assertFalse(result["ok"])
                self.assertEqual(self.service.get(question["question_id"], **self.scope)["status"], "pending")
        text = self.publish(kind="text", options=[])
        self.assertFalse(self.answer(text, selected=[], custom="")["ok"])
        self.assertFalse(self.answer(text, selected=["first"], custom="text")["ok"])

    def test_invalid_publish_and_update_cannot_bypass_shared_domain(self):
        fields = dict(prompt="x", kind="single", options=[{"option_id": "a", "label": "A"}, {"option_id": "b", "label": "B"}])
        bad = [{"prompt": " "}, {"prompt": "x" * (MAX_QUESTION_TEXT_LENGTH + 1)}, {"kind": []},
               {"options": []}, {"options": [fields["options"][0]] * 2}, {"options": [fields["options"][0]] * (MAX_OPTIONS + 1)},
               {"options": [{"option_id": "a", "label": "a", "extra": True}, fields["options"][1]]},
               {"allow_custom": 1}, {"goal_id": None}, {"kind": "text"}, {"options": None}]
        for values in bad:
            with self.subTest(values=values):
                self.assertFalse(self.service.publish(**{**fields, **values}, **self.scope)["ok"])
        question = self.publish()
        for changes in ({}, {"status": "answered"}, {"revision": 10}, {"options": []}, {"prompt": ""}):
            self.assertFalse(self.service.update(question["question_id"], 1, changes, **self.scope)["ok"])
        self.assertFalse(self.service.publish("text", kind="text", profile_user_id="", session_id="x")["ok"])

    def test_cross_store_answer_race_and_duplicate_network_retry(self):
        question = self.publish()
        barrier = threading.Barrier(2)
        def write(answer_id):
            other = QuestionService(store=MemoryStore(self.path))
            barrier.wait()
            return other.answer(question["question_id"], 1, ["first"], "", answer_id, "human", **self.scope)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, ["network_a", "network_b"]))
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual({r["status"] for r in results}, {"accepted", "revision_conflict"})
        question = self.publish()
        barrier = threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(write, ["same_key", "same_key"]))
        self.assertTrue(all(result["ok"] for result in results))
        self.assertEqual(sum(result["duplicate"] for result in results), 1)

    def test_answer_update_and_withdraw_race_atomic(self):
        for operation in ("update", "withdraw"):
            question = self.publish()
            barrier = threading.Barrier(2)
            def answer():
                barrier.wait()
                return self.answer(question, answer_id="race_" + operation)
            def change():
                barrier.wait()
                if operation == "update":
                    return self.service.update(question["question_id"], 1, {"prompt": "new"}, **self.scope)
                return self.service.withdraw(question["question_id"], 1, **self.scope)
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(answer), pool.submit(change)]
                results = [future.result() for future in futures]
            self.assertEqual(sum(result["ok"] for result in results), 1)
            self.assertEqual(self.service.get(question["question_id"], **self.scope)["revision"], 2)

    def test_revision_snapshot_failure_rolls_back_question_and_answer(self):
        question = self.publish()
        with self.store._connect() as conn:
            conn.execute("CREATE TRIGGER reject_question_revision BEFORE INSERT ON question_revisions "
                         "BEGIN SELECT RAISE(ABORT, 'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.answer(question)
        self.assertEqual(self.service.get(question["question_id"], **self.scope), question)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM question_answers").fetchone()[0], 0)

    def test_pagination_pending_filter_validation_and_reset_retention(self):
        first = self.publish()
        self.service.close(first["question_id"], 1, **self.scope)
        second = self.publish()
        self.assertEqual(self.service.list_questions(limit=1, **self.scope)[0]["question_id"], second["question_id"])
        self.assertEqual(self.service.list_questions(limit=1, offset=1, **self.scope)[0]["question_id"], first["question_id"])
        self.assertEqual(self.service.list_questions(include_terminal=False, **self.scope), [second])
        for values in ({"limit": True}, {"offset": -1}, {"include_terminal": 1}):
            with self.assertRaises(ValueError):
                self.service.list_questions(**values, **self.scope)
        self.store.reset()
        self.assertEqual(len(self.service.list_questions(**self.scope)), 2)


    def test_delivery_receipt_is_durable_separate_from_business_revision_and_no_consumption_claim(self):
        question = self.publish()
        original = self.answer(question)
        marked = self.service.mark_answer_delivery(question["question_id"], "answer_one",
            receipt={"ok": True, "status": "queued", "run_id": "run_real", "secret": "not saved"},
            timestamp=100, **self.scope)
        self.assertTrue(marked["ok"])
        self.assertEqual(marked["question"]["revision"], 2)
        self.assertEqual(marked["answer"]["status"], "accepted")
        self.assertEqual(marked["answer"]["delivery_status"], "accepted")
        self.assertEqual(marked["answer"]["delivery_receipt"]["submission_status"], "queued")
        self.assertNotIn("secret", marked["answer"]["delivery_receipt"])
        self.assertNotIn("consumed", str(marked))
        reopened = QuestionService(store=MemoryStore(self.path))
        current = reopened.get(question["question_id"], **self.scope)
        self.assertEqual(current["answer"], marked["answer"])
        self.assertEqual(reopened.list_questions(**self.scope)[0]["answer"], marked["answer"])
        self.assertEqual(reopened.get_revision(question["question_id"], 2, **self.scope), original["question"])
        retried = self.answer(question)
        self.assertTrue(retried["duplicate"])
        self.assertEqual(retried["answer"], marked["answer"])
        self.assertEqual(retried["event_text"], original["event_text"])

    def test_delivery_failure_unknown_retry_and_accepted_never_downgrades(self):
        question = self.publish()
        self.answer(question)
        def mark(receipt):
            return self.service.mark_answer_delivery(question["question_id"], "answer_one", receipt=receipt, **self.scope)
        failure = mark({"ok": False, "reason": "submit_failed"})
        self.assertEqual(failure["answer"]["delivery_status"], "failed")
        self.assertTrue(mark({"ok": False, "reason": "submit_failed"})["duplicate"])
        self.assertEqual(mark({"status": "unknown", "reason": "outcome_unknown"})["answer"]["delivery_status"], "unknown")
        accepted = mark({"ok": True, "status": "accepted", "run_id": "run_real"})
        late = mark({"ok": False, "reason": "old_timeout"})
        self.assertTrue(late["duplicate"])
        self.assertEqual(late["answer"], accepted["answer"])
        self.assertEqual(late["question"]["revision"], 2)

    def test_delivery_scope_answer_identity_and_scalar_validation(self):
        question = self.publish()
        self.answer(question)
        result = self.service.mark_answer_delivery(question["question_id"], "answer_one", receipt={"ok": True},
            **{**self.scope, "session_id": "other"})
        self.assertEqual(result["status"], "not_found")
        result = self.service.mark_answer_delivery(question["question_id"], "other", receipt={"ok": True}, **self.scope)
        self.assertEqual(result["reason"], "question_answer_not_found")
        for receipt in (None, {"ok": 1}, {"status": []}, {"reason": {"secret": "not scalar"}}):
            self.assertFalse(self.service.mark_answer_delivery(question["question_id"], "answer_one", receipt=receipt,
                **self.scope)["ok"])
        self.assertEqual(self.service.get(question["question_id"], **self.scope)["answer"]["delivery_status"], "pending")

    def test_delivery_concurrent_success_and_failure_cannot_regress(self):
        question = self.publish()
        self.answer(question)
        barrier = threading.Barrier(2)
        def mark(receipt):
            service = QuestionService(store=MemoryStore(self.path))
            barrier.wait()
            return service.mark_answer_delivery(question["question_id"], "answer_one", receipt=receipt, **self.scope)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(mark, [{"ok": True, "run_id": "run_real"}, {"ok": False, "reason": "old_timeout"}]))
        self.assertEqual(self.service.get(question["question_id"], **self.scope)["answer"]["delivery_status"], "accepted")


if __name__ == "__main__":
    unittest.main()
