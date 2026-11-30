from __future__ import annotations

import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.execution.runs.commands import execute_exec_status
from companion_v01.execution.runs.feedback import _OPEN_OUTPUT_MARKER
from companion_v01.execution.runs.output import new_run_id
from companion_v01.execution.runs.views import output_view_feedback, select_output_view, with_output_view
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.processes import HostExecutionJobRuntime
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.execution import ExecRunToolHandler, ExecStatusToolHandler
from companion_v01.tools.handlers.execution_runtime.completion_reader import ExecutionCompletionReader
from companion_v01.tools.results.feedback import shape_tool_followup


def python_command(code):
    if os.name == "nt":
        return "& '" + str(sys.executable).replace("'", "''") + "' -c '" + code.replace("'", "''") + "'"
    return shlex.quote(sys.executable) + " -c " + shlex.quote(code)


class ExecutionOutputFeedbackNoiseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        (root / "work").mkdir()
        self.provider = TrustedLocalExecutor(workspace_root=root / "work", run_log_dir=root / "logs")
        self.store = HostJobStore(root / "jobs.db")
        self.run = ExecRunToolHandler(execution_provider=self.provider)
        self.status = ExecStatusToolHandler(execution_provider=self.provider)
        # Use the real short-reference owner without starting a separate Jobs runner.
        self.run.reference_store = self.status.reference_store = self.store
        self.context = ToolExecutionContext(profile_user_id="alice", session_id="s1", now_ts=0, visual_payload={})
        self.owner = self.run._owner(self.context)
        self.ids = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.provider.request_shutdown()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with self.provider._lock:
                if not self.provider._procs:
                    break
            time.sleep(.01)
        with self.provider._lock:
            self.assertFalse(self.provider._procs, "test process did not stop")
        for run_id in self.ids:
            self.provider._cleanup(run_id)

    def capture(self, text, *, running=False, exit_code=0):
        run_id = new_run_id()
        self.ids.append(run_id)
        output_ref = self.provider._open_run_log(run_id)
        self.provider.store.register(run_id, owner=self.owner, output_ref=output_ref)
        self.provider._record_output(run_id, self.owner, "stdout", text)
        if not running:
            self.provider.store.mark_terminal(run_id, "completed" if exit_code == 0 else "failed",
                owner=self.owner, exit_code=exit_code)
        return run_id

    def read(self, run_id, **options):
        call = self.status.normalize_call({"type": "read_task_output", "run_id": run_id, **options})
        self.assertIsNotNone(call)
        return self.status.execute(call=call, context=self.context)

    def model_text(self, result):
        text = shape_tool_followup(result.followup_envelope, tool_type=result.tool_type)
        self.assertEqual(text, result.followup_context.strip())
        return text, json.loads(text.splitlines()[0])

    def assert_compact(self, metadata):
        for key in ("snapshot_bytes", "scanned_bytes", "ok", "next_byte_offset", "next_cursor", "started_at", "finished_at", "observed_at"):
            self.assertNotIn(key, metadata)
        self.assertNotEqual(metadata.get("scan_complete"), True)
        self.assertNotEqual(metadata.get("display_complete"), True)
        self.assertNotEqual(metadata.get("partial_lines"), [])

    def hint(self, text, name):
        prefix = name + ": read_task_output("
        hints = [line[len(prefix):-1] for line in text.splitlines() if line.startswith(prefix)]
        self.assertEqual(len(hints), 1, text)
        return json.loads(hints[0])

    def test_normal_projection_is_explicit_and_does_not_mutate_the_dto(self):
        result = select_output_view(b"literal stdout\n", view="head_tail", total_lines=1)
        result.update(task_status="completed", exit_code=0, output_source="command_log",
            next_cursor=None, snapshot_bytes=15, scanned_bytes=15, future_internal_diagnostic={"x": 1})
        original = copy.deepcopy(result)
        text = output_view_feedback(result, "cmd1", {})
        metadata = json.loads(text.splitlines()[0])
        self.assertEqual(metadata, {"task_ref": "cmd1", "output_view": "head_tail", "shown_log_lines": [[1, 1]],
            "total_log_lines": 1, "has_omitted_output": False, "task_status": "completed", "exit_code": 0,
            "output_source": "command_log"})
        self.assertEqual(text.split("\n", 1)[1], result["output"])
        self.assertEqual(result, original)
        self.assertNotIn("next_call:", text)

    def test_search_empty_matches_and_incomplete_display_remain_explicit(self):
        result = select_output_view(b"one\ntwo\n", view="search", total_lines=2, query="missing")
        result.update(scan_complete=False, display_complete=False, next_cursor="page1")
        original = copy.deepcopy(result)
        text = output_view_feedback(result, "cmd1", {"query": "missing"})
        metadata = json.loads(text.splitlines()[0])
        self.assertEqual(metadata["matched_log_lines"], [])
        self.assertFalse(metadata["scan_complete"])
        self.assertFalse(metadata["display_complete"])
        self.assertTrue(metadata["has_omitted_output"])
        self.assertIn("(no matching output in scanned portion)", text)
        self.assertEqual(self.hint(text, "next_call"), {"task_ref": "cmd1", "cursor": "page1", "output_view": "since"})
        self.assertEqual(result, original)

    def test_real_run_handler_and_model_shape_keep_one_body_and_internal_diagnostics(self):
        # Only admission is replaced. The handler starts and reads a real local process.
        with patch.object(self.run, "_permission_decision", return_value=SimpleNamespace(allowed=True)):
            result = self.run.execute(call={"type": "run_command", "initial_wait_seconds": 10,
                "command": python_command('print("single-run-body")')}, context=self.context)
        state = result.state_updates["capability_execution"]
        self.ids.append(state["run_id"])
        text, metadata = self.model_text(result)
        self.assertEqual(metadata["task_status"], "completed")
        self.assertEqual(metadata["exit_code"], 0)
        self.assertRegex(metadata["task_ref"], r"^cmd[1-9][0-9]*$")
        self.assert_compact(metadata)
        self.assertNotIn("matched_log_lines", metadata)
        self.assertNotIn("next_cursor", metadata)
        self.assertEqual(text.count("single-run-body"), 1)
        self.assertIn("snapshot_bytes", state["output_view"])
        self.assertIn("scanned_bytes", state["output_view"])
        self.assertEqual(state["output_view"]["partial_lines"], [])
        self.assertEqual(state["output"], "1 | single-run-body")

    def test_real_status_failure_preserves_exit_ranges_and_executable_gap_hint(self):
        run_id = self.capture("".join(f"row-{i}\n" for i in range(1, 101)), exit_code=2)
        result = self.read(run_id, output_view="head_tail", line_count=80)
        text, metadata = self.model_text(result)
        self.assert_compact(metadata)
        self.assertEqual(metadata["task_status"], "failed")
        self.assertEqual(metadata["exit_code"], 2)
        self.assertEqual(metadata["shown_log_lines"], [[1, 10], [31, 100]])
        self.assertTrue(metadata["has_omitted_output"])
        self.assertNotIn("matched_log_lines", metadata)
        more = self.hint(text, "read_output")
        self.assertEqual(more["line_count"], 20)
        reread = self.read(more.pop("task_ref"), **more)
        _, reread_metadata = self.model_text(reread)
        self.assertEqual(reread_metadata["shown_log_lines"], [[11, 30]])
        self.assertEqual(result.state_updates["capability_execution"]["output_view"]["matched_log_lines"], [])

    def test_real_completion_reader_uses_the_same_projection_and_full_state(self):
        run_id = self.capture("before\n", running=True)
        initial = execute_exec_status(self.provider, owner=self.owner, run_id=run_id)
        reader = ExecutionCompletionReader(self.run, self.provider, self.context, initial)
        self.provider._record_output(run_id, self.owner, "stdout", "after\n")
        self.provider.store.mark_terminal(run_id, "failed", owner=self.owner, exit_code=3)
        result = reader()
        text, metadata = self.model_text(result)
        self.assert_compact(metadata)
        self.assertEqual(metadata["task_status"], "failed")
        self.assertEqual(metadata["exit_code"], 3)
        self.assertEqual(metadata["shown_log_lines"], [[1, 2]])
        self.assertEqual(text.count("1 | before"), 1)
        self.assertEqual(text.count("2 | after"), 1)
        self.assertTrue(result.followup_envelope.complete)
        self.assertIn("snapshot_bytes", result.state_updates["capability_execution"]["output_view"])

    def test_running_short_cursor_remains_an_executable_since_read(self):
        run_id = self.capture("initial\n", running=True)
        result = self.read(run_id)
        text, metadata = self.model_text(result)
        self.assert_compact(metadata)
        self.assertEqual(metadata["task_status"], "running")
        self.assertIsNone(metadata["exit_code"])
        self.assertRegex(result.state_updates["capability_execution"]["next_cursor"], r"^page[1-9][0-9]*$")
        more = self.hint(text, "status_query")
        self.assertNotIn("wait_seconds", more)
        self.provider._record_output(run_id, self.owner, "stdout", "later\n")
        self.provider.store.mark_terminal(run_id, "completed", owner=self.owner, exit_code=0)
        reread = self.read(more.pop("task_ref"), **more)
        self.assertIn("later", reread.followup_context)
        self.assertNotIn("initial", reread.followup_context)
        self.assertTrue(reread.followup_envelope.complete)

    def test_quiet_running_output_offers_query_without_forcing_wait(self):
        quiet_id = self.capture("", running=True)
        initial = self.read(quiet_id)
        text, _ = self.model_text(initial)
        first = self.hint(text, "status_query")
        self.assertNotIn("wait_seconds", first)
        self.assertNotIn("wait_seconds", initial.followup_envelope.continuation)
        # Read the same EOF without waiting to exercise the ordinary since path.
        since = self.read(first["task_ref"], cursor=first["cursor"], output_view="since")
        since_text = since.followup_context
        self.assertNotIn("wait_seconds", self.hint(since_text, "status_query"))
        for running in (True, False):
            with self.subTest(running=running):
                run_id = self.capture("line\n" * 20000, running=running)
                paged = self.read(run_id, output_view="head", line_count=2)
                page_text, _ = self.model_text(paged)
                self.assertNotIn("wait_seconds", self.hint(page_text, "next_call"))
                self.assertNotIn("wait_seconds", paged.followup_envelope.continuation)

    def test_partial_unicode_line_keeps_columns_cursor_and_both_read_modes(self):
        run_id = self.capture("你好🎉" * 20000 + "\n" + "line\n" * 99)
        result = self.read(run_id, output_view="head_tail", line_count=80)
        text, metadata = self.model_text(result)
        self.assert_compact(metadata)
        dto = result.state_updates["capability_execution"]["output_view"]
        self.assertEqual(metadata.get("display_complete", True), dto["display_complete"])
        self.assertTrue(metadata["has_omitted_output"])
        self.assertEqual(metadata["partial_lines"][0]["line"], 1)
        self.assertEqual(metadata["partial_lines"][0]["start_column"], 1)
        self.assertGreater(metadata["partial_lines"][0]["end_column"], 1)
        self.assertEqual(self.hint(text, "read_output")["output_view"], "range")
        self.assertEqual(self.hint(text, "next_call")["cursor"], result.state_updates["capability_execution"]["next_cursor"])
        self.assertNotIn("\ufffd", text)

    def test_actual_search_keeps_literal_match_lines_and_no_match_fact(self):
        run_id = self.capture("one\ntwo\nerror.* literal\nfour\nfive\n")
        for query, expected in (("error.*", [3]), ("missing", [])):
            with self.subTest(query=query):
                result = self.read(run_id, output_view="search", query=query, context_lines=1)
                text, metadata = self.model_text(result)
                self.assert_compact(metadata)
                self.assertEqual(metadata["matched_log_lines"], expected)
                if expected:
                    self.assertIn("3 | error.* literal", text)
                    self.assertEqual(metadata["shown_log_lines"], [[2, 4]])
                else:
                    self.assertEqual(metadata["shown_log_lines"], [])
                    self.assertIn("(no matching output)", text)

    def test_empty_command_output_is_not_a_failed_or_unknown_exit(self):
        result = self.read(self.capture(""))
        text, metadata = self.model_text(result)
        self.assertEqual(metadata["task_status"], "completed")
        self.assertEqual(metadata["exit_code"], 0)
        self.assertEqual(metadata["shown_log_lines"], [])
        self.assertEqual(metadata["total_log_lines"], 0)
        self.assertFalse(metadata["has_omitted_output"])
        self.assertIn("(task ended with no output)", text)
        self.assertNotIn("no matching output", text)
        self.assertNotIn("next_call:", text)
        self.assert_compact(metadata)

    def test_empty_running_command_remains_readable_until_output_and_completion(self):
        run_id = self.capture("", running=True)
        text, metadata = self.model_text(self.read(run_id))
        self.assertEqual(metadata["task_status"], "running")
        self.assertIsNone(metadata["exit_code"])
        self.assertEqual(metadata["total_log_lines"], 0)
        self.assertIn("(no output yet; task is still running)", text)
        self.assertNotIn("no matching output", text)
        more = self.hint(text, "status_query")
        self.provider._record_output(run_id, self.owner, "stdout", "later\n")
        self.provider.store.mark_terminal(run_id, "completed", owner=self.owner, exit_code=0)
        reread = self.read(more.pop("task_ref"), **more)
        self.assertIn("later", reread.followup_context)
        self.assertTrue(reread.followup_envelope.complete)

    def test_empty_view_messages_do_not_change_status_or_dto(self):
        for view in ("head", "tail", "head_tail", "range"):
            for status in ("running", "completed", "failed", "timed_out", "cancelled", "succeeded", "execution_unknown"):
                with self.subTest(view=view, status=status):
                    page = select_output_view(b"", view=view, total_lines=0)
                    page.update(task_status=status, exit_code=0 if status in {"completed", "succeeded"} else None,
                                output_source="tool_result" if status == "succeeded" else "command_log", next_cursor=None)
                    original = copy.deepcopy(page)
                    text = output_view_feedback(page, "task1", {})
                    metadata = json.loads(text.splitlines()[0])
                    self.assertEqual(metadata["task_status"], status)
                    self.assertEqual(metadata["exit_code"], page["exit_code"])
                    expected = ("(no output yet; task is still running)" if status == "running" else
                                "(no output in requested view)" if status == "execution_unknown" else
                                "(task ended with no output)")
                    self.assertEqual(text.splitlines()[1], expected)
                    self.assertEqual(page, original)

    def test_empty_range_is_not_confused_with_a_command_that_produced_no_output(self):
        result = self.read(self.capture("one\ntwo\n"), output_view="range", start_line=50)
        text, metadata = self.model_text(result)
        self.assertEqual(metadata["task_status"], "completed")
        self.assertEqual(metadata["total_log_lines"], 2)
        self.assertEqual(metadata["shown_log_lines"], [])
        self.assertIn("(no output in requested view)", text)
        self.assertNotIn("task ended with no output", text)

    def test_spawn_exception_reason_reaches_default_view_and_short_reference_model_text(self):
        for short_reference in (False, True):
            for view in ("head_tail", "since"):
                with self.subTest(short_reference=short_reference, view=view):
                    self.run.reference_store = self.store if short_reference else None
                    options = {} if view == "head_tail" else {"output_view": view}
                    with patch.object(self.run, "_permission_decision", return_value=SimpleNamespace(allowed=True)), \
                         patch.object(self.provider, "_spawn", side_effect=FileNotFoundError("test missing executable")):
                        result = self.run.execute(call={"type": "run_command", "command": "not started", **options}, context=self.context)
                    state = result.state_updates["capability_execution"]
                    self.ids.append(state["run_id"])
                    self.assertEqual(state["status"], "failed")
                    self.assertIsNone(state["exit_code"])
                    self.assertEqual(state["reason"], "spawn_failed:FileNotFoundError")
                    text = shape_tool_followup(result.followup_envelope, tool_type=result.tool_type)
                    self.assertIn("spawn_failed:FileNotFoundError", text)
                    self.assertNotIn("test missing executable", text)
                    if view == "head_tail":
                        metadata = json.loads(text.splitlines()[0])
                        self.assertEqual(metadata["task_status"], "failed")
                        self.assertEqual(metadata["reason"], "spawn_failed:FileNotFoundError")
                        self.assertIsNone(metadata["exit_code"])
                    if short_reference:
                        self.assertRegex(text, r'"task_ref":"cmd[1-9][0-9]*"')

    def test_notification_failure_survives_views_and_short_references(self):
        runtime = HostExecutionJobRuntime(
            store=self.store, conversation_ref_issuer=lambda context: "test-conversation",
        )
        runtime.bind_provider(self.provider)
        self.run.bind_job_runtime(runtime)
        marker = "[completion notification unavailable; continue with read_task_output]"
        context = replace(self.context, client_mode="desktop_pet")
        try:
            for short_reference in (False, True):
                for view in ("head_tail", "since"):
                    with self.subTest(short_reference=short_reference, view=view):
                        self.run.reference_store = self.store if short_reference else None
                        with patch.object(runtime, "observe_start", return_value={"ok": False}):
                            result = self.run._execute_command(self.provider, {
                                "type": "run_command", "command": python_command("import time; time.sleep(1)"),
                                "background": True, "output_view": view,
                            }, context)
                        state = result.state_updates["capability_execution"]
                        self.ids.append(state["run_id"])
                        self.assertEqual(state["status"], "running")
                        text = shape_tool_followup(result.followup_envelope, tool_type=result.tool_type)
                        self.assertEqual(text.count(marker), 1)
                        self.assertEqual(result.followup_context.count(marker), 1)
                        if short_reference:
                            self.assertRegex(text, r'"task_ref":"cmd[1-9][0-9]*"')
        finally:
            # Restore observation so real process termination releases the test Jobs.
            for run_id in tuple(runtime._runs):
                runtime.observe_start(run_id, status="running", exit_code=None, reason="")
            # This checks notification fallback, not cancellation. Let children exit
            # before removing their working directory (Windows holds it open).
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with self.provider._lock:
                    if not self.provider._procs:
                        break
                time.sleep(.01)
            self.provider.request_shutdown()
            self.assertTrue(runtime.close(timeout=5))

    def test_open_output_warning_survives_views_short_references_and_since_rebuild(self):
        run_id = self.capture("parent output\n", running=True)
        self.provider.store.mark_terminal(run_id, "completed", owner=self.owner,
            exit_code=0, reason="output_open_after_exit")
        for short_reference in (False, True):
            self.status.reference_store = self.store if short_reference else None
            for options in ({}, {"output_view": "tail"}, {"output_view": "since"}):
                with self.subTest(short_reference=short_reference, options=options):
                    result = self.read(run_id, **options)
                    state = result.state_updates["capability_execution"]
                    self.assertEqual(state["status"], "completed")
                    self.assertEqual(state["exit_code"], 0)
                    self.assertEqual(state["reason"], "output_open_after_exit")
                    text = shape_tool_followup(result.followup_envelope, tool_type=result.tool_type)
                    if short_reference or options.get("output_view") != "since":
                        self.assertIn("output_open_after_exit", text)
                    self.assertEqual(text.count(_OPEN_OUTPUT_MARKER), 1)

    def test_completion_reader_preserves_open_output_warning_in_model_text(self):
        run_id = self.capture("parent output\n", running=True)
        initial = execute_exec_status(self.provider, owner=self.owner, run_id=run_id)
        reader = ExecutionCompletionReader(self.run, self.provider, self.context, initial)
        self.provider.store.mark_terminal(run_id, "completed", owner=self.owner,
            exit_code=0, reason="output_open_after_exit")
        result = reader()
        text, metadata = self.model_text(result)
        self.assertEqual(metadata["task_status"], "completed")
        self.assertEqual(metadata["exit_code"], 0)
        self.assertEqual(metadata["reason"], "output_open_after_exit")
        self.assertEqual(text.count(_OPEN_OUTPUT_MARKER), 1)

    def test_output_view_uses_new_snapshot_reason_and_does_not_retain_old_running_reason(self):
        for reason in ("output_open_after_exit", ""):
            with self.subTest(reason=reason):
                run_id = self.capture("parent output\n", running=True)
                initial = execute_exec_status(self.provider, owner=self.owner, run_id=run_id)
                # Deliberately different old evidence: the view must use its own snapshot.
                initial = replace(initial, reason="old_running_reason", data={**initial.data, "reason": "old_running_reason"})
                self.provider.store.mark_terminal(run_id, "completed", owner=self.owner, exit_code=0, reason=reason)
                mapped = with_output_view(initial, self.provider, self.owner, {}, default="head_tail")
                result = self.run._mapped_result(mapped, context=self.context, call={})
                text, metadata = self.model_text(result)
                self.assertEqual(metadata["task_status"], "completed")
                self.assertEqual(metadata.get("reason", ""), reason)
                self.assertEqual(result.state_updates["capability_execution"]["reason"], reason)
                self.assertNotIn("old_running_reason", text)

    def test_stored_tool_result_uses_the_projection_without_claiming_an_exit_code(self):
        page = select_output_view(b"tool body\n", view="tail", total_lines=1)
        page.update(task_status="succeeded", exit_code=None, output_source="tool_result", next_cursor=None)
        metadata = json.loads(output_view_feedback(page, "task1", {}).splitlines()[0])
        self.assert_compact(metadata)
        self.assertEqual(metadata["output_source"], "tool_result")
        self.assertEqual(metadata["task_status"], "succeeded")
        self.assertIsNone(metadata["exit_code"])


if __name__ == "__main__":
    unittest.main()
