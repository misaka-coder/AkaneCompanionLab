from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.execution.runs.models import ExecutionRunOwner
from companion_v01.execution.runs.output import new_run_id, parse_cursor
from companion_v01.execution.runs.views import output_view_feedback, select_output_view
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.execution import ExecStatusToolHandler


class ExecutionOutputViewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / "work").mkdir()
        self.provider = TrustedLocalExecutor(workspace_root=root / "work", run_log_dir=root / "logs")
        self.owner = ExecutionRunOwner("alice", "s1", "local")
        self.ids = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.provider.request_shutdown()
        for run_id in self.ids:
            self.provider._cleanup(run_id)

    def capture(self, text, *, running=False, exit_code=0, chunks=False):
        run_id = new_run_id()
        self.ids.append(run_id)
        output_ref = self.provider._open_run_log(run_id)
        self.provider.store.register(run_id, owner=self.owner, output_ref=output_ref)
        pieces = [text[i:i+17] for i in range(0, len(text), 17)] if chunks else [text]
        for piece in pieces:
            self.provider._record_output(run_id, self.owner, "stdout", piece)
        if not running:
            self.provider.store.mark_terminal(run_id, "completed" if exit_code == 0 else "failed", owner=self.owner, exit_code=exit_code)
        return run_id

    def read(self, run_id, view, **kwargs):
        result = self.provider.read_output(owner=self.owner, run_id=run_id, output_view=view, **kwargs)
        self.assertTrue(result["ok"], result)
        self.assertLessEqual(len(result["output"].encode("utf-8")), 29 * 1024)
        return result

    def test_tail_reaches_test_summary_without_walking_old_pages(self):
        text = "".join(f"log-{i:05d} " + "x" * 80 + "\n" for i in range(6000)) + "SUMMARY END\n"
        run_id = self.capture(text)
        result = self.read(run_id, "tail", line_count=3)
        self.assertIn("6001 | SUMMARY END", result["output"])
        self.assertEqual(result["total_log_lines"], 6001)
        self.assertEqual(result["shown_log_lines"], [[5999, 6001]])
        self.assertLessEqual(result["scanned_bytes"], 256 * 1024)
        self.assertTrue(result["has_omitted_output"])

    def test_head_tail_preserves_start_failure_and_final_state(self):
        run_id = self.capture("START FAILURE\n" + "noise\n" * 100000 + "END SUMMARY\n")
        result = self.read(run_id, "head_tail", line_count=10)
        self.assertIn("1 | START FAILURE", result["output"])
        self.assertIn("100002 | END SUMMARY", result["output"])
        self.assertEqual(result["output_view"], "head_tail")

    def reread_hint(self, result, run_id, **call):
        feedback = output_view_feedback(result, run_id, call)
        prefix = "read_output: read_task_output("
        hints = [line[len(prefix):-1] for line in feedback.splitlines() if line.startswith(prefix)]
        self.assertEqual(len(hints), 1, feedback)
        return json.loads(hints[0]), feedback

    def test_head_tail_reread_hint_only_fills_twenty_missing_lines(self):
        run_id = self.capture("".join(f"line-{i}\n" for i in range(1, 101)))
        first = self.read(run_id, "head_tail", line_count=80)
        self.assertEqual(first["shown_log_lines"], [[1, 10], [31, 100]])
        hint, feedback = self.reread_hint(first, run_id, line_count=80)
        self.assertEqual(hint, {"task_ref": run_id, "output_view": "range", "start_line": 11, "line_count": 20})
        reread = self.read(run_id, hint["output_view"], start_line=hint["start_line"], line_count=hint["line_count"])
        self.assertEqual(reread["shown_log_lines"], [[11, 30]])
        self.assertIsNone(first["next_cursor"])
        self.assertNotIn("next_call:", feedback)

    def test_large_head_tail_reread_hint_respects_budget_and_complete_gap(self):
        cases = (
            ("large_gap", "line\n" * 6000, 80, 80),
            ("short_gap", "line\n" * 10 + ("x" * 2000 + "\n") * 20 + "line\n" * 990, 1000, 20),
        )
        for name, text, budget, expected_count in cases:
            with self.subTest(name=name, budget=budget):
                run_id = self.capture(text)
                first = self.read(run_id, "head_tail", line_count=budget)
                self.assertGreater(first["snapshot_bytes"], 28 * 1024)
                hint, _ = self.reread_hint(first, run_id, line_count=budget)
                self.assertEqual(hint["line_count"], expected_count)
                reread = self.read(run_id, hint["output_view"], start_line=hint["start_line"], line_count=hint["line_count"])
                self.assertLess(reread["shown_log_lines"][-1][1], first["shown_log_lines"][1][0])

    def test_complete_short_head_tail_has_no_reread_hint(self):
        for text in ("", "first\nlast\n"):
            with self.subTest(text=text):
                run_id = self.capture(text)
                result = self.read(run_id, "head_tail")
                feedback = output_view_feedback(result, run_id, {})
                self.assertFalse(result["has_omitted_output"])
                self.assertNotIn("read_output:", feedback)
                self.assertNotIn("next_call:", feedback)

    def test_partial_head_tail_keeps_original_hint_budget_and_byte_cursor(self):
        long_line = "你好🎉" * 10000 + "\n"
        run_id = self.capture(long_line + "line\n" * 99)
        result = self.read(run_id, "head_tail", line_count=80)
        self.assertTrue(result["partial_lines"])
        hint, feedback = self.reread_hint(result, run_id, line_count=80)
        self.assertEqual(hint["line_count"], 80)
        offset = parse_cursor(result["next_cursor"], run_id=run_id)
        self.assertLess(offset, len(long_line.encode("utf-8")))
        prefix = "next_call: read_task_output("
        next_call = json.loads(next(line[len(prefix):-1] for line in feedback.splitlines() if line.startswith(prefix)))
        self.assertEqual(next_call, {"task_ref": run_id, "cursor": result["next_cursor"], "output_view": "since"})

    def test_search_returns_literal_match_with_real_context_and_lines(self):
        run_id = self.capture("one\ntwo\nerror.* literal\nfour\nfive\n")
        result = self.read(run_id, "search", query="error.*", context_lines=1)
        self.assertEqual(result["output"], "2 | two\n3 | error.* literal\n4 | four")
        self.assertEqual(result["matched_log_lines"], [3])
        self.assertTrue(result["scan_complete"])

    def test_range_is_direct_and_has_a_progressing_source_cursor(self):
        text = "".join(f"line-{i}\n" for i in range(1, 100))
        run_id = self.capture(text)
        result = self.read(run_id, "range", start_line=80, line_count=3)
        self.assertEqual(result["output"], "80 | line-80\n81 | line-81\n82 | line-82")
        offset = parse_cursor(result["next_cursor"], run_id=run_id)
        self.assertEqual(text.encode()[offset:].splitlines()[0], b"line-83")

    def test_running_tail_cursor_reads_only_later_appends(self):
        run_id = self.capture("first\n", running=True)
        first = self.read(run_id, "tail")
        self.provider._record_output(run_id, self.owner, "stderr", "second\n")
        later = self.provider.status(owner=self.owner, run_id=run_id, cursor=first["next_cursor"])
        self.assertEqual(later.tail, "second\n")
        self.assertEqual(first["total_log_lines"], 1)

    def test_huge_unicode_line_is_explicit_and_can_continue_losslessly(self):
        text = "你好🎉" * 20000
        run_id = self.capture(text)
        result = self.read(run_id, "head", line_count=1)
        self.assertTrue(result["partial_lines"])
        self.assertNotIn("\ufffd", result["output"])
        offset = parse_cursor(result["next_cursor"], run_id=run_id)
        prefix = result["output"].split(" | ", 1)[1]
        self.assertEqual(prefix.encode("utf-8"), text.encode("utf-8")[:offset])
        self.assertEqual(result["partial_lines"][0]["line"], 1)

    def test_tail_of_huge_line_keeps_final_text_and_marks_unknown_column(self):
        run_id = self.capture("字" * 200000 + " FINAL")
        result = self.read(run_id, "tail", line_count=1)
        self.assertTrue(result["output"].endswith(" FINAL"))
        self.assertIsNone(result["partial_lines"][0]["start_column"])
        self.assertNotIn("\ufffd", result["output"])

    def test_other_owner_cannot_read_output(self):
        run_id = self.capture("private\n")
        result = self.provider.read_output(owner=ExecutionRunOwner("bob", "s1", "local"), run_id=run_id, output_view="tail")
        self.assertEqual(result, {"ok": False, "reason": "run_not_found"})

    def test_empty_output_and_failed_command_remain_distinct(self):
        empty = self.read(self.capture(""), "head_tail")
        self.assertEqual(empty["total_log_lines"], 0)
        self.assertEqual(empty["output"], "")
        failed = self.read(self.capture("environment failed\n", exit_code=2), "tail")
        self.assertEqual(failed["task_status"], "failed")
        self.assertEqual(failed["exit_code"], 2)
        self.assertNotIn("test", failed["output"])

    def test_memory_and_persisted_pages_keep_complete_lines_across_pipe_chunks(self):
        text = ("L" + "x" * 84 + "\n") * 1000
        run_id = self.capture(text, chunks=True)
        first = self.provider._window(run_id, self.owner)
        self.assertTrue(first.stdout.endswith("\n"))
        page = self.provider.status(owner=self.owner, run_id=run_id)
        self.assertTrue(page.tail.endswith("\n"))

    def test_real_handler_exposes_view_metadata_and_reread_arguments(self):
        run_id = self.capture("line\n" * 500 + "FINAL\n", exit_code=1)
        handler = ExecStatusToolHandler(execution_provider=self.provider)
        context = ToolExecutionContext(profile_user_id="alice", session_id="s1", now_ts=0, visual_payload={})
        call = handler.normalize_call({"type": "read_task_output", "run_id": run_id, "output_view": "tail", "line_count": 2})
        result = handler.execute(call=call, context=context)
        metadata = json.loads(result.followup_context.splitlines()[0])
        self.assertEqual(metadata["task_status"], "failed")
        self.assertEqual(metadata["shown_log_lines"], [[500, 501]])
        self.assertIn("501 | FINAL", result.followup_context)
        self.assertIn('"start_line":498', result.followup_context)

    def test_invalid_view_query_is_rejected_before_reading(self):
        handler = ExecStatusToolHandler(execution_provider=self.provider)
        self.assertIsNone(handler.normalize_call({"type": "read_task_output", "run_id": "x", "output_view": "search"}))
        self.assertIsNone(handler.normalize_call({"type": "read_task_output", "run_id": "x", "output_view": "tail", "cursor": "x"}))

    def test_search_preview_limit_is_honest(self):
        result = select_output_view(b"hit\n" * 100, view="search", total_lines=100,
                                    query="hit", line_count=2, context_lines=0)
        self.assertEqual(result["matched_log_lines"], [1, 2])
        self.assertFalse(result["scan_complete"])

    def test_range_beyond_scan_budget_uses_sparse_line_checkpoints(self):
        text = "".join(f"line-{i:06d} " + "x" * 100 + "\n" for i in range(1, 100001))
        run_id = self.capture(text)
        result = self.read(run_id, "range", start_line=95000, line_count=2)
        self.assertIn("95000 | line-095000", result["output"])
        self.assertEqual(result["shown_log_lines"], [[95000, 95001]])
        self.assertLess(result["scanned_bytes"], 1024 * 1024)

    def test_unterminated_running_line_is_marked_as_partial(self):
        run_id = self.capture("progress 20%", running=True)
        result = self.read(run_id, "tail")
        self.assertTrue(result["partial_lines"])
        self.assertTrue(result["next_cursor"])


if __name__ == "__main__":
    unittest.main()
