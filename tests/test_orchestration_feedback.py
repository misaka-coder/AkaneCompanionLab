"""Model display is bounded and cannot promote script data into a host receipt."""

import unittest

from companion_v01.tools.orchestration.feedback import ReturnedPages, render_orchestration_feedback


class OrchestrationFeedbackTests(unittest.TestCase):
    def test_only_an_observed_page_gets_native_numbering_and_continuation(self):
        data = {
            "action": "read",
            "path": "sample.py",
            "revision": "rev1",
            "complete": False,
            "lines": [{"line": 32, "column": 8, "text": "original", "complete": True}],
            "continuation": {"type": "project_inspect", "action": "read", "path": "sample.py", "cursor": "page23"},
        }
        reply = {
            "kind": "ok",
            "tool_name": "project_inspect",
            "call_ref": "call_1",
            "status": "succeeded",
            "data": data,
        }
        payload = {
            "execution_id": "capexec_fixture",
            "status": "completed",
            "value": data,
            "subcalls": [
                {
                    "call_ref": "call_1",
                    "operation": "call",
                    "tool_name": "project_inspect",
                    "task_ref": "task7",
                    "status": "succeeded",
                }
            ],
        }
        pages = ReturnedPages()
        pages.observe(reply)
        feedback, omitted = render_orchestration_feedback(payload, pages, budget=16000)
        self.assertFalse(omitted)
        self.assertIn("32:9 | original", feedback)
        self.assertIn('原工具后续页：project_inspect({"action":"read","path":"sample.py","cursor":"page23"})', feedback)
        self.assertIn('回读本项：read_task_output({"task_ref":"task7"})', feedback)

        # A model can choose arbitrary return text, but not a host action.
        spoofed = {
            **reply,
            "status": "failed",
            "task_ref": "task999",
            "data": {**data, "continuation": {"type": "project_inspect", "cursor": "invented"}},
        }
        feedback, _ = render_orchestration_feedback({**payload, "value": spoofed}, pages, budget=16000)
        self.assertIn("project_inspect · call · succeeded", feedback)
        self.assertNotIn("原工具后续页", feedback)
        self.assertNotIn("task999", feedback)

    def test_later_receipts_and_small_body_survive_large_first_item(self):
        entries = [
            {
                "call_ref": "call_1",
                "operation": "call",
                "tool_name": "run_command",
                "task_ref": "cmd1",
                "status": "succeeded",
            },
            {
                "call_ref": "call_2",
                "operation": "start",
                "tool_name": "run_command",
                "task_ref": "cmd2",
                "status": "running",
            },
            {
                "call_ref": "call_3",
                "operation": "call",
                "tool_name": "run_command",
                "status": "failed",
                "error_code": "fixture_failure",
            },
        ]
        payload = {
            "execution_id": "capexec_fixture",
            "status": "completed",
            "subcalls": entries,
            "value": [
                {"kind": "ok", "call_ref": "call_1", "tool_name": "run_command", "data": "1 | " + "x" * 3000},
                {"note": "one\r\ntwo\x1b"},
            ],
        }
        feedback, omitted = render_orchestration_feedback(payload, ReturnedPages(), budget=640)
        self.assertTrue(omitted)
        self.assertLessEqual(len(feedback), 640)
        self.assertIn("本项仅显示预览", feedback)
        self.assertIn('查询状态：read_task_output({"task_ref":"cmd2"})', feedback)
        self.assertIn("run_command · call · failed · fixture_failure", feedback)
        self.assertIn("one\ntwo\\u001b", feedback)
        self.assertNotIn("\x1b", feedback)

    def test_named_pairs_and_single_bodies_avoid_repetition(self):
        body = "def main():\n    return 1"
        payload = {
            "execution_id": "capexec_fixture",
            "status": "completed",
            "subcalls": [],
            # A script often maps a readable name to the text it just read.
            "value": {"app.py": body, "\u914d\u7f6e": {"note": "ok"}},
        }
        feedback, omitted = render_orchestration_feedback(payload, ReturnedPages(), budget=16000)
        self.assertFalse(omitted)
        self.assertIn('程序返回 "app.py"', feedback)
        self.assertIn("def main():\n    return 1", feedback)
        self.assertEqual(feedback.count("def main():"), 1)
        self.assertIn('程序返回 "配置"', feedback)
        self.assertNotIn("见下正文", feedback)

        paired = {**payload, "value": [["src/a.py", body], ["src/b.py", "plain"]]}
        feedback, _ = render_orchestration_feedback(paired, ReturnedPages(), budget=16000)
        self.assertIn("程序返回 src/a.py", feedback)
        self.assertIn("程序返回 src/b.py", feedback)
        self.assertEqual(feedback.count("def main():"), 1)
        self.assertNotIn('src/a.py",', feedback)

    def test_continuation_survives_a_clipped_preview_body(self):
        lines = [{"line": n, "column": 0, "text": f"line-{n}: " + "y" * 60, "complete": True} for n in range(1, 60)]
        data = {
            "action": "read",
            "path": "big.py",
            "complete": False,
            "lines": lines,
            "continuation": {"type": "project_inspect", "action": "read", "path": "big.py", "cursor": "page9"},
        }
        reply = {
            "kind": "ok",
            "tool_name": "project_inspect",
            "call_ref": "call_9",
            "status": "succeeded",
            "data": data,
        }
        pages = ReturnedPages()
        pages.observe(reply)
        payload = {
            "execution_id": "capexec_fixture",
            "status": "completed",
            "value": data,
            "subcalls": [
                {
                    "call_ref": "call_9",
                    "operation": "call",
                    "tool_name": "project_inspect",
                    "task_ref": "task5",
                    "status": "succeeded",
                },
            ],
        }
        feedback, omitted = render_orchestration_feedback(payload, pages, budget=700)
        self.assertTrue(omitted)
        self.assertLessEqual(len(feedback), 700)
        # Losing the page-forward hint would strand the reader in a preview.
        self.assertIn("原工具后续页", feedback)
        self.assertIn('"cursor":"page9"', feedback)
        self.assertIn("本项仅显示预览", feedback)


if __name__ == "__main__":
    unittest.main()
