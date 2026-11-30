"""Search context union is source-addressed, lossless and cursor-safe."""
from __future__ import annotations

from copy import deepcopy
import re
import unittest

from tests import test_project_tool_feedback as fixture


class ProjectSearchContextNoiseTests(unittest.TestCase):
    setUp = fixture.ProjectToolFeedbackTests.setUp
    row_pattern = re.compile(r"^(?:- |  )([^:]+):(\d+)(?::(\d+))? \| (.*)$")

    def rows(self, result):
        return [match.groups() for line in result.followup_context.splitlines()
                if (match := self.row_pattern.match(line))]

    def search(self, **options):
        return self.read.execute(call={"action": "search", "query": "needle", **options}, context=self.context)

    def test_adjacent_hits_share_context_but_keep_all_match_coordinates(self):
        source = ["one", "two", "needle a", "needle b", "needle c", "six", "seven"]
        (self.cwd / "overlap.py").write_text("\n".join(source), encoding="utf-8")
        raw = self.service.inspect_search(scope=self.scope, query="needle", context_lines=2)["matches"]
        saved = deepcopy(raw)
        projected = self.read._coalesce_search_context(raw)
        self.assertEqual(raw, saved)
        self.assertEqual(len(projected), 3)
        result = self.search(context_lines=2)
        rows = self.rows(result)
        self.assertEqual([int(row[1]) for row in rows], list(range(1, 8)))
        self.assertEqual([row[3] for row in rows], source)
        self.assertEqual([(int(row[1]), int(row[2])) for row in rows if row[2]], [(3, 1), (4, 1), (5, 1)])
        self.assertIn("已展示全部 3 个结果", result.followup_context)
        self.assertEqual(result.followup_envelope.diagnostics["total"], 3)

    def test_same_text_at_different_positions_and_files_is_not_deduplicated(self):
        source = ["same", "needle", "same", "gap", "same", "needle", "same"]
        for name in ("a.py", "b.py"):
            (self.cwd / name).write_text("\n".join(source), encoding="utf-8")
        result = self.search(context_lines=1)
        raw = self.service.inspect_search(scope=self.scope, query="needle", context_lines=1)
        paths = list(dict.fromkeys(item["path"] for item in raw["matches"]))
        expected = [(name, str(number)) for name in paths for number in (1, 2, 3, 5, 6, 7)]
        self.assertEqual([(row[0], row[1]) for row in self.rows(result)], expected)
        self.assertEqual(sum(row[3] == "same" for row in self.rows(result)), 8)
        self.assertIn("已展示全部 4 个结果", result.followup_context)

    def test_centered_long_hit_does_not_replace_distinct_prefix_evidence(self):
        source = ["first", "needle", "p" * 1500 + "needle" + "q" * 1500, "last"]
        (self.cwd / "long.py").write_text("\n".join(source), encoding="utf-8")
        raw = self.service.inspect_search(scope=self.scope, query="needle", context_lines=1)["matches"]
        result = self.search(context_lines=1)
        rows = self.rows(result)
        long_rows = [row for row in rows if row[1] == "3"]
        self.assertEqual(len(long_rows), 2)
        self.assertTrue(any(row[2] == "1501" and "needle" in row[3] and "preview columns" in row[3] for row in long_rows))
        self.assertTrue(any(row[2] is None and row[3] == "p" * 800 + " [preview clipped]" for row in long_rows))
        self.assertEqual(sum(row[1] == "2" for row in rows), 1)
        # Equal text is not enough: these synthetic previews cover different columns.
        raw[1]["text"] = raw[0]["context"][1]["text"]
        projected = self.read._coalesce_search_context(raw)
        self.assertTrue(any(row["line"] == 3 for match in projected for row in match["context"]))

    def dense_source(self):
        source = ["🌸" * 700 for _ in range(60)]
        for index in range(15, 45):
            source[index] = "needle " + source[index]
        (self.cwd / "dense.py").write_text("\n".join(source), encoding="utf-8")
        return source

    def test_unicode_multi_page_union_has_no_overlap_or_missing_rows(self):
        source = self.dense_source()
        call = {"action": "search", "query": "needle", "context_lines": 10}
        actual = []
        pages = 0
        while True:
            result = self.read.execute(call=call, context=self.context)
            pages += 1
            self.assertLessEqual(len(result.followup_context.encode("utf-8")), self.read.tool_spec().max_result_bytes)
            actual.extend(self.rows(result))
            if result.followup_envelope.complete:
                break
            self.assertIn("next_call: project_inspect(", result.followup_context)
            call = result.followup_envelope.continuation
            self.assertLess(pages, 20)
        self.assertGreater(pages, 1)
        self.assertEqual([int(row[1]) for row in actual], list(range(6, 56)))
        self.assertEqual([row[3] for row in actual], source[5:55])
        self.assertEqual([(int(row[1]), row[2]) for row in actual if row[2]], [(number, "1") for number in range(16, 46)])
        self.assertIn("已展示全部 30 个结果", result.followup_context)

    def test_changed_source_and_pre_union_cursor_are_explicitly_stale(self):
        self.dense_source()
        call = {"action": "search", "query": "needle", "context_lines": 10}
        raw = self.service.inspect_search(scope=self.scope, query="needle", context_lines=10)
        old_cursor = self.read._make_cursor(call=call, context=self.context, payload={"i": 0, "o": 50, "f": raw["fingerprint"]})
        old_result = self.read.execute(call={**call, "cursor": old_cursor}, context=self.context)
        self.assertIn("stale_cursor", old_result.followup_context)
        first = self.read.execute(call=call, context=self.context)
        self.assertFalse(first.followup_envelope.complete)
        (self.cwd / "dense.py").write_text("needle changed", encoding="utf-8")
        changed = self.read.execute(call=first.followup_envelope.continuation, context=self.context)
        self.assertIn("stale_cursor", changed.followup_context)

    def test_no_context_files_count_and_empty_results_keep_existing_shape(self):
        (self.cwd / "a.py").write_text("needle\nneedle", encoding="utf-8")
        no_context = self.search(context_lines=0)
        self.assertEqual(len(self.rows(no_context)), 2)
        for mode, expected in (("files", "a.py"), ("count", "a.py: matching_lines=2")):
            result = self.search(result_mode=mode, context_lines=3)
            self.assertIn(expected, result.followup_context)
            self.assertIn("已展示全部 1 个结果", result.followup_context)
        empty = self.search(context_lines=3, file_glob="*.txt")
        self.assertIn("已展示全部 0 个结果", empty.followup_context)


if __name__ == "__main__":
    unittest.main()
