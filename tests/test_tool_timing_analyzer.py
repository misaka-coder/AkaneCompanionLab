"""Tests for scripts/analyze_tool_timings.py (standard library only)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "analyze_tool_timings.py"


def load_analyzer():
    spec = importlib.util.spec_from_file_location("analyze_tool_timings_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


Analyzer = load_analyzer()


def timing_line(scope, tool, call_id, started=None, finished=None, duration_ms=None, **extra):
    record = {"scope_id": scope, "tool_type": tool, "call_id": call_id}
    if started is not None:
        record["started_at"] = started
    if finished is not None:
        record["finished_at"] = finished
    if duration_ms is None:
        duration_ms = round((finished - started) * 1000, 3)
    record["duration_ms"] = duration_ms
    record.update(extra)
    return "2026-10-08 19:00:00 [INFO] akane.tool_batch: tool_execution_timing " + json.dumps(record)


class AnalyzerTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write_log(self, name, lines):
        path = self.root / name
        body = "\n".join(lines)
        if body:
            body += "\n"
        path.write_text(body, encoding="utf-8")
        return path

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT)] + [str(item) for item in args],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))

    def sample_lines(self):
        return [
            "2026-10-08 19:00:00 [INFO] unrelated startup message",
            timing_line("scope-A", "run_command", "c1", 100, 108),
            timing_line("scope-A", "run_command", "c2", 108, 111),
            timing_line("scope-A", "workspace_read", "c3", 111, 111.4),
            timing_line("scope-B", "run_command", "c4", 101, 105),
            "2026-10-08 19:00:00 [INFO] akane.tool_batch: tool_execution_timing {broken",
            "",
            "another unrelated line",
        ]


class ReportTests(AnalyzerTestCase):
    def test_counts_tools_and_slowest_calls(self):
        path = self.write_log("mixed.log", self.sample_lines())
        report = Analyzer.analyze([path])

        self.assertEqual(report["lines_read"], 8)
        self.assertEqual(report["records_seen"], 5)
        self.assertEqual(report["malformed_records"], 1)
        self.assertEqual(report["invalid_records"], 0)
        self.assertEqual(report["valid_calls"], 4)
        self.assertEqual(report["excluded_by_scope"], 0)

        tools = {item["tool_type"]: item for item in report["tools"]}
        self.assertEqual(tools["run_command"]["calls"], 3)
        self.assertEqual(tools["run_command"]["total_ms"], 15000.0)
        self.assertEqual(tools["run_command"]["max_ms"], 8000.0)
        self.assertEqual(tools["run_command"]["min_ms"], 3000.0)
        self.assertEqual(tools["run_command"]["avg_ms"], 5000.0)
        self.assertEqual(tools["workspace_read"]["calls"], 1)
        self.assertEqual(tools["workspace_read"]["total_ms"], 400.0)
        self.assertEqual(report["tools"][0]["tool_type"], "run_command")

        self.assertEqual([row["call_id"] for row in report["slowest_calls"]], ["c1", "c4", "c2", "c3"])
        self.assertEqual(report["slowest_calls"][0]["duration_ms"], 8000.0)

    def test_scope_filter_excludes_other_scopes(self):
        path = self.write_log("mixed.log", self.sample_lines())
        report = Analyzer.analyze([path], scopes=("scope-A",))

        self.assertEqual(report["valid_calls"], 3)
        self.assertEqual(report["excluded_by_scope"], 1)
        self.assertEqual({item["tool_type"] for item in report["tools"]}, {"run_command", "workspace_read"})
        self.assertNotIn("c4", [row["call_id"] for row in report["slowest_calls"]])

    def test_empty_log_is_a_clean_zero_report(self):
        path = self.write_log("empty.log", [])
        report = Analyzer.analyze([path])

        self.assertEqual(report["lines_read"], 0)
        self.assertEqual(report["records_seen"], 0)
        self.assertEqual(report["valid_calls"], 0)
        self.assertEqual(report["peak_concurrency"], 0)
        self.assertEqual(report["tools"], [])
        self.assertEqual(report["slowest_calls"], [])
        self.assertIn("(no valid calls)", Analyzer.render_text(report))

        result = self.run_cli(path)
        self.assertEqual(result.returncode, 0)
        self.assertIn("valid calls: 0", result.stdout)

    def test_lines_without_marker_are_skipped_not_counted_as_records(self):
        path = self.write_log("plain.log", ["hello", "world", ""])
        report = Analyzer.analyze([path])

        self.assertEqual(report["lines_read"], 3)
        self.assertEqual(report["records_seen"], 0)
        self.assertEqual(report["malformed_records"], 0)

    def test_malformed_and_invalid_records_are_counted_separately(self):
        path = self.write_log("broken.log", [
            "2026-10-08 19:00:00 [INFO] akane.tool_batch: tool_execution_timing {broken",
            "2026-10-08 19:00:00 [INFO] akane.tool_batch: tool_execution_timing ",
            "2026-10-08 19:00:00 [INFO] akane.tool_batch: tool_execution_timing [1, 2]",
            timing_line("scope-A", "", "c-empty-tool", 100, 101),
            timing_line("scope-A", "run_command", "c-neg", 100, 101, duration_ms=-5),
            timing_line("scope-A", "run_command", "c-str", 100, 101, duration_ms="8000"),
        ])
        report = Analyzer.analyze([path])

        self.assertEqual(report["records_seen"], 6)
        self.assertEqual(report["malformed_records"], 3)
        self.assertEqual(report["invalid_records"], 3)
        self.assertEqual(report["valid_calls"], 0)

    def test_record_without_interval_still_counts_as_a_valid_call(self):
        path = self.write_log("no-interval.log", [
            timing_line("scope-A", "run_command", "c1", duration_ms=1200.0),
        ])
        report = Analyzer.analyze([path])

        self.assertEqual(report["valid_calls"], 1)
        self.assertEqual(report["tools"][0]["total_ms"], 1200.0)
        self.assertEqual(report["peak_concurrency"], 0)

    def test_nonfinite_numbers_do_not_poison_totals_or_concurrency(self):
        path = self.write_log("nonfinite.log", [
            *(timing_line("scope-A", "run_command", "bad", duration_ms=value)
              for value in (float("nan"), float("inf"), float("-inf"))),
            timing_line("scope-A", "run_command", "no-interval", 100, float("inf"), duration_ms=10),
        ])
        report = Analyzer.analyze([path])
        self.assertEqual(report["invalid_records"], 3)
        self.assertEqual(report["valid_calls"], 1)
        self.assertEqual(report["tools"][0]["total_ms"], 10)
        self.assertEqual(report["peak_concurrency"], 0)
        json.dumps(report, allow_nan=False)

    def test_accepts_records_emitted_by_the_current_tool_batch(self):
        from companion_v01.tools.contracts import BaseToolHandler, ToolExecutionResult
        from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD
        from companion_v01.tools.scheduling.batch import execute_tool_batch

        with self.assertLogs("akane.tool_batch", level="INFO") as captured:
            results = execute_tool_batch(
                [{"type": "run_command", TOOL_INVOCATION_ID_FIELD: "current-call"}],
                execute=lambda _call: ToolExecutionResult(
                    tool_type="run_command", followup_context="private command output",
                ),
                handler_for=lambda _call: BaseToolHandler(),
                scope_id="current-scope",
            )
        path = self.write_log("current.log", captured.output)
        report = Analyzer.analyze([path])
        self.assertEqual(report["valid_calls"], 1)
        self.assertEqual(report["slowest_calls"][0]["call_id"], "current-call")
        self.assertEqual(report["tools"][0]["total_ms"], results[0].execution_timing["duration_ms"])
        self.assertNotIn("private command output", json.dumps(report))

    def test_top_limits_the_slowest_list(self):
        path = self.write_log("mixed.log", self.sample_lines())
        report = Analyzer.analyze([path], top=1)
        self.assertEqual(len(report["slowest_calls"]), 1)
        self.assertEqual(report["slowest_calls"][0]["call_id"], "c1")

        report = Analyzer.analyze([path], top=0)
        self.assertEqual(report["slowest_calls"], [])
        self.assertEqual(report["valid_calls"], 4)

    def test_report_does_not_copy_command_bodies_or_log_text(self):
        command = 'powershell -Command "Remove-Item -Recurse C:\\temp\\secret"'
        path = self.write_log("leaky.log", [
            "2026-10-08 19:00:00 [INFO] run_command completed: " + command,
            timing_line("scope-A", "run_command", "c1", 100, 108,
                        command=command, stdout="SECRET-PAYLOAD", result="SECRET-PAYLOAD"),
        ])
        report = Analyzer.analyze([path])
        text = Analyzer.render_text(report)
        payload = json.dumps(report, ensure_ascii=False)

        for leaked in ("Remove-Item", "SECRET-PAYLOAD", "command", "stdout"):
            self.assertNotIn(leaked, text)
            self.assertNotIn(leaked, payload)
        self.assertEqual(report["valid_calls"], 1)

        result = self.run_cli(path, "--json")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("SECRET-PAYLOAD", result.stdout)

    def test_multiple_log_files_are_merged(self):
        first = self.write_log("a.log", [timing_line("scope-A", "run_command", "a1", 100, 103)])
        second = self.write_log("b.log", [timing_line("scope-A", "run_command", "b1", 104, 110)])
        report = Analyzer.analyze([first, second])

        self.assertEqual(report["files"], [str(first), str(second)])
        self.assertEqual(report["valid_calls"], 2)
        self.assertEqual(report["tools"][0]["total_ms"], 9000.0)


class PeakConcurrencyTests(AnalyzerTestCase):
    def test_touching_intervals_do_not_overlap(self):
        path = self.write_log("touching.log", [
            timing_line("scope-A", "run_command", "c1", 0, 1),
            timing_line("scope-A", "run_command", "c2", 1, 2),
            timing_line("scope-A", "run_command", "c3", 2, 3),
        ])
        report = Analyzer.analyze([path])
        self.assertEqual(report["valid_calls"], 3)
        self.assertEqual(report["peak_concurrency"], 1)

    def test_overlapping_calls_raise_the_peak(self):
        path = self.write_log("overlap.log", [
            timing_line("scope-A", "run_command", "c1", 0, 10),
            timing_line("scope-A", "run_command", "c2", 1, 4),
            timing_line("scope-A", "run_command", "c3", 2, 3),
        ])
        report = Analyzer.analyze([path])
        self.assertEqual(report["peak_concurrency"], 3)

    def test_peak_combines_touching_and_overlapping_edges(self):
        path = self.write_log("edges.log", [
            timing_line("scope-A", "run_command", "c1", 0, 1),
            timing_line("scope-A", "run_command", "c2", 1, 2),
            timing_line("scope-A", "run_command", "c3", 0.5, 1.5),
        ])
        report = Analyzer.analyze([path])
        self.assertEqual(report["peak_concurrency"], 2)

    def test_zero_length_calls_never_overlap(self):
        path = self.write_log("zero.log", [
            timing_line("scope-A", "run_command", "c1", 5, 5),
            timing_line("scope-A", "run_command", "c2", 5, 5),
        ])
        report = Analyzer.analyze([path])
        self.assertEqual(report["valid_calls"], 2)
        self.assertEqual(report["peak_concurrency"], 0)

    def test_peak_concurrency_is_measured_after_scope_filtering(self):
        path = self.write_log("scoped.log", [
            timing_line("scope-A", "run_command", "a1", 0, 10),
            timing_line("scope-A", "workspace_read", "a2", 5, 8),
            timing_line("scope-B", "run_command", "b1", 0, 10),
            timing_line("scope-B", "run_command", "b2", 1, 9),
        ])
        everything = Analyzer.analyze([path])
        self.assertEqual(everything["peak_concurrency"], 4)

        filtered = Analyzer.analyze([path], scopes=("scope-A",))
        self.assertEqual(filtered["valid_calls"], 2)
        self.assertEqual(filtered["peak_concurrency"], 2)

        single = Analyzer.analyze([path], scopes=("scope-B",))
        self.assertEqual(single["peak_concurrency"], 2)

    def test_multiple_scope_filters_match_any(self):
        path = self.write_log("scoped.log", [
            timing_line("scope-A", "run_command", "a1", 0, 10),
            timing_line("scope-B", "run_command", "b1", 0, 10),
            timing_line("scope-C", "run_command", "c1", 0, 10),
        ])
        report = Analyzer.analyze([path], scopes=("scope-A", "scope-C"))
        self.assertEqual(report["valid_calls"], 2)
        self.assertEqual(report["excluded_by_scope"], 1)
        self.assertEqual(report["peak_concurrency"], 2)
        self.assertEqual(report["scope_filters"], ["scope-A", "scope-C"])


class CommandLineTests(AnalyzerTestCase):
    def test_text_output_reports_the_expected_summary(self):
        path = self.write_log("mixed.log", self.sample_lines())
        result = self.run_cli(path)

        self.assertEqual(result.returncode, 0)
        self.assertIn("valid calls: 4", result.stdout)
        self.assertIn("malformed records: 1", result.stdout)
        self.assertIn("peak concurrency: 2", result.stdout)
        self.assertIn("run_command", result.stdout)
        self.assertIn("Slowest", result.stdout)

    def test_scope_flag_filters_the_text_output(self):
        path = self.write_log("mixed.log", self.sample_lines())
        result = self.run_cli(path, "--scope", "scope-A")

        self.assertEqual(result.returncode, 0)
        self.assertIn("valid calls: 3", result.stdout)
        self.assertIn("excluded by scope filter: 1", result.stdout)
        self.assertIn("peak concurrency: 1", result.stdout)

    def test_json_output_is_structured(self):
        path = self.write_log("mixed.log", self.sample_lines())
        result = self.run_cli(path, "--json")

        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["valid_calls"], 4)
        self.assertEqual(payload["peak_concurrency"], 2)
        self.assertEqual(payload["tools"][0]["tool_type"], "run_command")
        self.assertEqual(payload["scopes_seen"][0]["scope_id"], "scope-A")
        self.assertEqual(payload["scopes_seen"][0]["calls"], 3)

    def test_missing_file_exits_with_two(self):
        result = self.run_cli(self.root / "missing.log")
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a readable file", result.stderr)

    def test_empty_file_via_cli_json(self):
        path = self.write_log("empty.log", [])
        result = self.run_cli(path, "--json")

        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["valid_calls"], 0)
        self.assertEqual(payload["peak_concurrency"], 0)

    def test_negative_top_is_rejected(self):
        path = self.write_log("mixed.log", self.sample_lines())
        result = self.run_cli(path, "--top", "-1")
        self.assertEqual(result.returncode, 2)


class StreamingTests(AnalyzerTestCase):
    def test_large_log_is_processed_line_by_line(self):
        lines = []
        for index in range(2000):
            scope = "scope-A" if index % 2 else "scope-B"
            started = 1000 + index
            lines.append(timing_line(scope, "run_command", "c{}".format(index), started, started + 0.5))
        path = self.write_log("big.log", lines)

        report = Analyzer.analyze([path], top=3)
        self.assertEqual(report["lines_read"], 2000)
        self.assertEqual(report["valid_calls"], 2000)
        self.assertEqual(report["peak_concurrency"], 1)
        self.assertEqual(report["tools"][0]["calls"], 2000)
        self.assertEqual(len(report["slowest_calls"]), 3)

    def test_partial_last_line_does_not_break_the_report(self):
        path = self.root / "truncated.log"
        path.write_text(
            timing_line("scope-A", "run_command", "c1", 100, 103) + "\n"
            + '2026-10-08 19:00:00 [INFO] akane.tool_batch: tool_execution_timing {"scope_id": "scope-A"',
            encoding="utf-8")
        report = Analyzer.analyze([path])

        self.assertEqual(report["valid_calls"], 1)
        self.assertEqual(report["malformed_records"], 1)


if __name__ == "__main__":
    unittest.main()
