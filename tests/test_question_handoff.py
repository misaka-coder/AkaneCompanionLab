"""Durable answer handoff and attention pagination through the actual HTTP channel."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from companion_v01.questions import QuestionService
from tests import test_workbench_sessions as fixtures


class QuestionHandoffTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    post = fixtures.WorkbenchSessionTests.post
    get = fixtures.WorkbenchSessionTests.get
    wait_for = fixtures.WorkbenchSessionTests.wait_for

    async def asyncSetUp(self):
        await fixtures.WorkbenchSessionTests.asyncSetUp(self)
        self.engine.question_service = QuestionService(store=self.engine.store)
        self.coords = self.workbench.branches.memory_coordinates(self.scope, "")

    def publish(self):
        return self.engine.question_service.publish("请说明", kind="text", **self.coords)["question"]

    def body(self, question, answer_id="stable-answer"):
        return dict(question_id=question["question_id"], expected_revision=question["revision"],
                    selected=[], custom="保留这份答案", answer_id=answer_id)

    async def test_attention_filter_precedes_history_limit_and_pages_all_pending(self):
        old = self.publish()
        for _ in range(25):
            question = self.publish()
            self.engine.question_service.close(question["question_id"], expected_revision=1, **self.coords)
        newest = self.publish()
        first = (await self.get("/questions", limit=1)).json()
        second = (await self.get("/questions", limit=1, offset=first["next_offset"])).json()
        self.assertEqual(first["questions"][0]["question_id"], newest["question_id"])
        self.assertEqual(second["questions"][0]["question_id"], old["question_id"])
        self.assertEqual((await self.get("/questions", offset=second["next_offset"])).json()["questions"], [])
        self.assertEqual((await self.get("/questions", offset=-1)).status_code, 422)

    async def test_saved_answer_failure_survives_reentry_and_retries_same_source(self):
        question = self.publish()
        body = self.body(question)
        # A stopped original queue returns a real rejection after answer persistence.
        with patch.object(self.queue, "_closing", True):
            response = await self.post("/questions/answer", **body)
        self.assertEqual(response.json()["delivery"]["status"], "stopping")
        saved = (await self.get("/questions")).json()["questions"][0]
        self.assertEqual(saved["status"], "answered")
        self.assertEqual(saved["answer"]["delivery_status"], "failed")
        self.assertEqual(saved["answer"]["answer_id"], body["answer_id"])
        self.assertEqual(saved["answer"]["question_revision"], 1)
        self.engine.release.set()
        retried = (await self.post("/questions/answer", **body)).json()
        self.assertTrue(retried["duplicate"])
        self.assertEqual(retried["source_id"], response.json()["source_id"])
        self.assertEqual(retried["answer"]["delivery_status"], "accepted")
        self.assertEqual((await self.get("/questions")).json()["questions"], [])
        with patch.object(self.workbench, "submit", new_callable=AsyncMock) as submit:
            again = (await self.post("/questions/answer", **body)).json()
            submit.assert_not_awaited()
            self.assertEqual(again["answer"]["delivery_status"], "accepted")
        await self.wait_for(lambda: len(self.engine.inputs) == 1)
        self.assertEqual(len(self.engine.inputs), 1)

    async def test_unknown_submit_keeps_saved_answer_and_rejects_changed_retry(self):
        question = self.publish()
        body = self.body(question)
        with patch.object(self.workbench, "submit", new_callable=AsyncMock, side_effect=RuntimeError("private detail")):
            result = (await self.post("/questions/answer", **body)).json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["answer"]["delivery_status"], "unknown")
        self.assertEqual(result["delivery"]["reason"], "RuntimeError")
        self.assertNotIn("private detail", str(result))
        self.assertEqual(len((await self.get("/questions")).json()["questions"]), 1)
        changed = await self.post("/questions/answer", **{**body, "custom": "另一份答案"})
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(changed.json()["reason"], "question_answer_id_conflict")


if __name__ == "__main__":
    unittest.main()
