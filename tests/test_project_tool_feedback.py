"""Model-visible revisions, changed ranges and exact search scope."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.store import MemoryStore
from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.project_workspace import ProjectInspectToolHandler, WorkspaceWriteToolHandler, WorkspacePatchToolHandler
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.execution.preparation import prepare_tool_invocation, validate_tool_invocation
from companion_v01.tools.protocol.invocation import ToolInvocation, NATIVE_OPENAI, NATIVE_ANTHROPIC


class ProjectToolFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = ProjectWorkspaceService(store=MemoryStore(self.root / "data"), execution_workspace_root=self.root / "work")
        self.scope = self.service.scope_for(profile_user_id="alice", session_id="s", client_mode="qq_text")
        created = self.service.create(scope=self.scope, display_name="fixture")
        self.cwd = Path(created["working_directory"])
        self.context = ToolExecutionContext("alice", "s", 0, {}, client_mode="qq_text")
        self.store = HostJobStore(self.root / "jobs.db")
        self.read = ProjectInspectToolHandler(service=self.service)
        self.write = WorkspaceWriteToolHandler(service=self.service)
        self.patch = WorkspacePatchToolHandler(service=self.service)
        for handler in (self.read, self.write, self.patch):
            handler.reference_store = self.store

    def test_globs_match_path_segments_in_both_list_and_search(self):
        for name in ("src/app.ts", "src/deep/app.ts", "src/deep/more/app.ts", "src/你好.ts", "other/app.ts"):
            target = self.cwd / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("needle\n", encoding="utf-8")
        cases = {
            "src/*.ts": {"src/app.ts", "src/你好.ts"},
            "src/**/*.ts": {"src/app.ts", "src/你好.ts", "src/deep/app.ts", "src/deep/more/app.ts"},
            "src\\**\\app.ts": {"src/app.ts", "src/deep/app.ts", "src/deep/more/app.ts"},
            "**/app.ts": {"src/app.ts", "src/deep/app.ts", "src/deep/more/app.ts", "other/app.ts"},
            "src/[a-z]??.ts": {"src/app.ts"},
        }
        for pattern, expected in cases.items():
            with self.subTest(pattern=pattern):
                listing = self.service.inspect_list(scope=self.scope, pattern=pattern, max_depth=10)
                found = self.service.inspect_search(scope=self.scope, query="needle", include=pattern, result_mode="files")
                self.assertEqual({item["path"] for item in listing["entries"]}, expected)
                self.assertEqual({item["path"] for item in found["matches"]}, expected)
                self.assertTrue(found["scan_complete"])
        basename = self.service.inspect_search(scope=self.scope, query="needle", include="*.ts", result_mode="files")
        self.assertEqual(len(basename["matches"]), 5)

    def test_conditional_argument_errors_identify_field_without_dumping_schema(self):
        engine = SimpleNamespace(tool_handlers={"project_inspect": self.read})
        cases = (
            ({"action": "search"}, "query"),
            ({"action": "read"}, "path"),
            ({"action": "search", "query": "needle", "line_count": 10}, "line_count"),
            ({"action": "search", "query": "needle", "result_mode": "unknown"}, "result_mode"),
        )
        for source in (NATIVE_OPENAI, NATIVE_ANTHROPIC):
            for args, field in cases:
                with self.subTest(source=source, args=args):
                    invocation = ToolInvocation(name="project_inspect", arguments=args, source=source, id="call-unchanged")
                    rejected = validate_tool_invocation(engine, invocation)
                    self.assertFalse(rejected.ok)
                    self.assertEqual(rejected.code, "bad_args")
                    self.assertIn(f'"field":"{field}"', rejected.message)
                    self.assertNotIn("input_schema", rejected.message)
                    self.assertNotIn('"errors":[]', rejected.message)
                    self.assertLess(len(rejected.message), 600)
                    self.assertEqual(invocation.id, "call-unchanged")

    def test_failed_rollback_tells_model_which_paths_need_inspection(self):
        (self.cwd / "remove.txt").write_text("remove\n", encoding="utf-8")
        (self.cwd / "keep.txt").write_text("old\n", encoding="utf-8")
        call = {"patch": "*** Begin Patch\n*** Delete File: remove.txt\n*** Update File: keep.txt\n@@\n-old\n+new\n*** End Patch"}
        with patch.object(self.service, "_atomic_write", side_effect=OSError("disk unavailable")):
            result = self.patch.execute(call=call, context=self.context)
        self.assertIn("rollback_failed", result.followup_context)
        self.assertIn("remove.txt", result.followup_context)
        self.assertIn("检查", result.followup_context)
        self.assertFalse((self.cwd / "remove.txt").exists())

    def test_read_byte_pages_reconstruct_unicode_and_long_lines(self):
        for unit in ("x", "中", "🌸"):
            for source_lines in ([unit * 110] * 600, [unit * 70_000]):
                with self.subTest(unit=unit, lines=len(source_lines)):
                    (self.cwd / "unicode.txt").write_text("\r\n".join(source_lines), encoding="utf-8", newline="")
                    call = {"action": "read", "path": "unicode.txt", "line_count": 400}
                    restored = {}
                    for _ in range(20):
                        result = self.read.execute(call=call, context=self.context)
                        self.assertLessEqual(len(result.followup_context.encode("utf-8")), self.read.tool_spec().max_result_bytes)
                        for line in result.followup_context.splitlines():
                            matched = re.match(r"^\s*(\d+)(?::(\d+))? \| (.*)$", line)
                            if matched:
                                number, column, text = matched.groups()
                                current = restored.get(int(number), "")
                                self.assertEqual(len(current), int(column or 1) - 1)
                                restored[int(number)] = current + text
                        if result.followup_envelope.complete:
                            break
                        call = result.followup_envelope.continuation
                        self.assertIsNotNone(call)
                    else:
                        self.fail("read did not finish in bounded pages")
                    self.assertEqual([restored[i + 1] for i in range(min(400, len(source_lines)))], source_lines[:400])

    def test_large_search_context_and_unicode_directory_pages_are_byte_bounded(self):
        source = ["🌸" * 800 for _ in range(21)]
        source[10] = "needle " + source[10]
        (self.cwd / "context.py").write_text("\n".join(source), encoding="utf-8")
        args = {"action": "search", "query": "needle", "context_lines": 10, "file_glob": "*.py"}
        entry = self.service.inspect_search(scope=self.scope, query="needle", context_lines=10, include="*.py")["matches"][0]
        expected = self.read._render_search_match(entry).splitlines()
        actual = []
        for _ in range(10):
            result = self.read.execute(call=args, context=self.context)
            self.assertLessEqual(len(result.followup_context.encode("utf-8")), self.read.tool_spec().max_result_bytes)
            actual.extend(line for line in result.followup_context.splitlines() if re.match(r"^(?:- |  )context.py:\d+", line))
            if result.followup_envelope.complete:
                break
            args = result.followup_envelope.continuation
        self.assertEqual(actual, expected)

        names = {"中" * 100 + f"-{index}.txt" for index in range(300)}
        for name in names:
            (self.cwd / name).touch()
        args = {"action": "list", "pattern": "*.txt"}
        listed = []
        for _ in range(10):
            result = self.read.execute(call=args, context=self.context)
            self.assertLessEqual(len(result.followup_context.encode("utf-8")), self.read.tool_spec().max_result_bytes)
            listed.extend(line[2:].split("  kind=", 1)[0] for line in result.followup_context.splitlines() if line.startswith("- "))
            if result.followup_envelope.complete:
                break
            args = result.followup_envelope.continuation
        self.assertEqual(set(listed), names)
        self.assertEqual(len(listed), len(names))

    def test_next_read_window_is_executable_and_pinned_to_original_project(self):
        (self.cwd / "a.py").write_text("\n".join(f"line {i}" for i in range(600)), encoding="utf-8")
        first = self.read.execute(call={"action": "read", "path": "a.py", "line_count": 10}, context=self.context)
        self.assertTrue(first.followup_envelope.complete)
        facts = first.followup_envelope.diagnostics
        self.assertFalse(facts["reached_eof"])
        self.assertEqual(facts["remaining_lines"], 590)
        next_call = facts["next_range_call"]
        self.assertEqual(next_call["start_line"], 11)
        self.assertNotIn("cursor", next_call)
        self.assertIn("next_range_call: project_inspect(", first.followup_context)
        self.service.create(scope=self.scope, display_name="switched project")
        second = self.read.execute(call=next_call, context=self.context)
        self.assertIn("11 | line 10", second.followup_context)
        self.assertNotIn("source_missing", second.followup_context)

    def test_search_budget_includes_large_selectors_and_executable_continuation(self):
        query = "🌸" * 4096
        (self.cwd / "wide.txt").write_text((query + "\n") * 30, encoding="utf-8")
        call = self.read.normalize_call({"type": "project_inspect", "action": "search", "query": query})
        first = self.read.execute(call=call, context=self.context)
        self.assertLessEqual(len(first.followup_context.encode("utf-8")), self.read.tool_spec().max_result_bytes)
        self.assertFalse(first.followup_envelope.complete)
        continuation = first.followup_envelope.continuation
        self.assertEqual(continuation["query"], query)
        self.assertIn("next_call: project_inspect(", first.followup_context)
        second = self.read.execute(call=continuation, context=self.context)
        self.assertLessEqual(len(second.followup_context.encode("utf-8")), self.read.tool_spec().max_result_bytes)
        self.assertNotIn("cursor_invalid", second.followup_context)
        self.assertNotIn("page_reference_unknown", second.followup_context)

    def test_revision_can_guard_real_patch_and_rejects_stale_or_wrong_file(self):
        (self.cwd / "a.py").write_text("old\n", encoding="utf-8")
        (self.cwd / "b.py").write_text("old\n", encoding="utf-8")
        read = self.read.execute(call={"action": "read", "path": "a.py"}, context=self.context)
        revision = re.search(r"revision：(rev\d+)", read.followup_context)[1]
        self.assertNotIn("SHA-256", read.followup_context)
        result = self.patch.execute(call={"patch": "*** Begin Patch\n*** Update File: a.py\n@@\n-old\n+new\n*** End Patch", "expected_files": {"a.py": revision}}, context=self.context)
        facts = result.state_updates["project_workspace"]
        self.assertEqual(facts["files"][0]["changed_ranges"], [{"operation": "replace", "old_start_line": 1, "old_line_count": 1, "new_start_line": 1, "new_line_count": 1}])
        self.assertIn('"revision":"rev2"', result.followup_context)
        stale = self.write.execute(call={"path": "a.py", "content": "overwrite", "expected_revision": revision}, context=self.context)
        self.assertIn("base_hash_mismatch", stale.followup_context)
        wrong = self.write.execute(call={"path": "b.py", "content": "overwrite", "expected_revision": revision}, context=self.context)
        self.assertIn("file_revision_path_mismatch", wrong.followup_context)
        self.assertEqual((self.cwd / "a.py").read_text(), "new\n")
        self.assertEqual((self.cwd / "b.py").read_text(), "old\n")
        self.write.reference_store = HostJobStore(self.root / "jobs.db")
        updated = self.write.execute(call={"path": "a.py", "content": "after reopen", "expected_revision": "rev2"}, context=self.context)
        self.assertEqual(updated.state_updates["project_workspace"]["status"], "succeeded")

    def test_project_page_alias_resumes_and_rejects_source_changes(self):
        (self.cwd / "big.py").write_text("line-data " * 10 + "\n" + ("x" * 120 + "\n") * 1500, encoding="utf-8")
        call = {"action": "read", "path": "big.py", "line_count": 1500}
        first = self.read.execute(call=call, context=self.context)
        continuation = first.followup_envelope.continuation
        self.assertRegex(continuation["cursor"], r"^page\d+$")
        second = self.read.execute(call=continuation, context=self.context)
        self.assertNotIn("cursor_invalid", second.followup_context)
        (self.cwd / "big.py").write_text("changed", encoding="utf-8")
        stale = self.read.execute(call=continuation, context=self.context)
        self.assertIn("stale_cursor", stale.followup_context)
        cross = self.read.execute(call=continuation, context=replace(self.context, character_pack_id="other"))
        self.assertIn("page_reference_unknown", cross.followup_context)

    def test_new_search_names_context_files_and_counts_reach_actual_model_text(self):
        (self.cwd / "a.py").write_text("head\nneedle\nnext\nneedle\n", encoding="utf-8")
        call = self.read.normalize_call({"type": "project_inspect", "action": "search", "query": "needle",
            "file_glob": "*.py", "match_mode": "literal", "context_lines": 1})
        result = self.read.execute(call=call, context=self.context)
        self.assertIn("a.py:2:1 | needle", result.followup_context)
        self.assertIn("a.py:1 | head", result.followup_context)
        self.assertIn("a.py:3 | next", result.followup_context)
        files = self.read.execute(call={**call, "result_mode": "files"}, context=self.context)
        self.assertIn("a.py\n", files.followup_context)
        counts = self.read.execute(call={**call, "result_mode": "count"}, context=self.context)
        self.assertIn("a.py: matching_lines=2", counts.followup_context)

    def test_literal_and_regex_have_identical_filters_results_and_budgets(self):
        (self.cwd / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        for name, text in (("a.py", "before\n中文 needle.*\nafter\n"), ("ignored.py", "needle.*\n"),
                           ("skip.txt", "needle.*\n"), (".hidden.py", "needle.*\n"), ("plain.py", "no match\n")):
            (self.cwd / name).write_text(text, encoding="utf-8")
        (self.cwd / "node_modules").mkdir()
        (self.cwd / "node_modules" / "skip.py").write_text("needle.*\n", encoding="utf-8")
        args = {"scope": self.scope, "query": "needle.*", "include": "*.py", "context_lines": 1}
        for hidden in (False, True):
            python = self.service.inspect_search(**{**args, "query": re.escape(args["query"])}, include_hidden=hidden, regex=True)
            faster = self.service.inspect_search(**args, include_hidden=hidden)
            for key in ("matches", "fingerprint", "scanned_files", "scanned_bytes", "scan_complete"):
                self.assertEqual(python[key], faster[key], (hidden, key))
            self.assertEqual(faster["search_backend"], "python_literal")
            self.assertIn("ignored.py", {row["path"] for row in faster["matches"]})
        with patch("companion_v01.project_workspaces.inspection.PROJECT_INSPECT_MAX_FILES", 2):
            python = self.service.inspect_search(**{**args, "query": re.escape(args["query"])}, regex=True)
            faster = self.service.inspect_search(**args)
            self.assertEqual(python["matches"], faster["matches"])
            self.assertFalse(faster["scan_complete"])

    def test_literal_matching_avoids_regex_calls_and_regex_errors_remain_explicit(self):
        (self.cwd / "a.py").write_text("needle\n", encoding="utf-8")
        from types import SimpleNamespace
        def fail(*_, **__):
            raise TimeoutError("regex_timeout_fixture")
        with patch("companion_v01.project_workspaces.inspection.regex_engine.compile", return_value=SimpleNamespace(search=fail)):
            result = self.service.inspect_search(scope=self.scope, query="needle")
            self.assertEqual(len(result["matches"]), 1)
            self.assertEqual(result["search_backend"], "python_literal")
            with self.assertRaisesRegex(ProjectWorkspaceError, "search_timeout"):
                self.service.inspect_search(scope=self.scope, query="needle", regex=True)

    def test_write_file_rejects_null_and_non_str_content_through_prepare_and_execute_without_modifying_file(self):
        target = self.cwd / "keep.txt"
        target.write_bytes(b"original-content\n")
        engine = SimpleNamespace(tool_handlers={"write_file": self.write})
        client_context = SimpleNamespace(effective_mode="qq_text")
        bad_cases = (
            ({"path": "keep.txt", "content": None}, "content", "invalid_type"),
            ({"path": "keep.txt", "content": 123}, "content", "invalid_type"),
            ({"path": "keep.txt", "content": False}, "content", "invalid_type"),
            ({"path": "keep.txt", "content": ["line"]}, "content", "invalid_type"),
            ({"path": "keep.txt", "content": {"text": "x"}}, "content", "invalid_type"),
            ({"path": "keep.txt"}, "content", "required_field"),
            ({"path": "   ", "content": "x"}, "path", "blank_path"),
            ({"path": 123, "content": "x"}, "path", "invalid_type"),
            ({"path": "keep.txt", "content": "x", "mode": None}, "mode", "invalid_type"),
            ({"path": "keep.txt", "content": "x", "mode": ""}, "mode", "invalid_choice"),
            ({"path": "keep.txt", "content": "x", "mode": "overwrite"}, "mode", "invalid_choice"),
            ({"path": "keep.txt", "content": "x", "expected_revision": 1}, "expected_revision", "invalid_type"),
            ({"path": "keep.txt", "content": "x", "expected_revision": "bad"}, "expected_revision", "invalid_revision"),
            ({"path": "keep.txt", "content": "x", "cwd": None}, "cwd", "invalid_type"),
        )
        for source in (NATIVE_OPENAI, NATIVE_ANTHROPIC):
            for args, field, reason in bad_cases:
                with self.subTest(source=source, args=args):
                    invocation = ToolInvocation(name="write_file", arguments=args, source=source, id="call-write-bad")
                    prepared = prepare_tool_invocation(engine, invocation, profile_user_id="alice", session_id="s")
                    self.assertTrue(prepared.normalization_failed)
                    validation = validate_tool_invocation(engine, invocation, prepared=prepared)
                    self.assertFalse(validation.ok)
                    self.assertEqual(validation.code, "bad_args")
                    self.assertIn(f'"field":"{field}"', validation.message)
                    self.assertIn(f'"reason":"{reason}"', validation.message)
                    self.assertNotIn("conditional_fields_invalid", validation.message)
                    result, envelope = execute_tool_invocation(
                        engine,
                        invocation=invocation,
                        profile_user_id="alice",
                        session_id="s",
                        visual_payload={},
                        now_ts=0,
                        client_context=client_context,
                    )
                    self.assertEqual(envelope.status, "error")
                    self.assertEqual(envelope.data["code"], "bad_args")
                    self.assertEqual(result.stream_events[0]["status"], "rejected")
                    self.assertEqual(target.read_bytes(), b"original-content\n")

        for direct_bad, expected_reason in (
            ({"path": "keep.txt", "content": None}, "invalid_write_content"),
            ({"path": "keep.txt", "content": 123}, "invalid_write_content"),
            ({"path": "keep.txt", "content": "x", "mode": None}, "invalid_write_mode"),
            ({"path": "keep.txt", "content": "x", "mode": ""}, "invalid_write_mode"),
            ({"path": "keep.txt", "content": "x", "mode": "overwrite"}, "invalid_write_mode"),
        ):
            direct = self.write.execute(call=direct_bad, context=self.context)
            self.assertEqual(direct.stream_events[0]["status"], "rejected")
            self.assertEqual(direct.stream_events[0]["reason"], expected_reason)
            self.assertEqual(target.read_bytes(), b"original-content\n")

        empty_invocation = ToolInvocation(
            name="write_file",
            arguments={"path": "keep.txt", "content": ""},
            source=NATIVE_OPENAI,
            id="call-write-empty",
        )
        prepared_empty = prepare_tool_invocation(engine, empty_invocation, profile_user_id="alice", session_id="s")
        self.assertFalse(prepared_empty.normalization_failed)
        result, envelope = execute_tool_invocation(
            engine,
            invocation=empty_invocation,
            profile_user_id="alice",
            session_id="s",
            visual_payload={},
            now_ts=0,
            client_context=client_context,
        )
        self.assertEqual(envelope.status, "ok", result.followup_context)
        self.assertEqual(result.stream_events[0]["status"], "succeeded")
        self.assertEqual(target.read_bytes(), b"")

    def test_apply_patch_gives_argument_error_for_blank_patch_and_strictly_validates_expected_files(self):
        target = self.cwd / "a.py"
        target.write_bytes(b"value = 1\n")
        read = self.read.execute(call={"action": "read", "path": "a.py"}, context=self.context)
        revision = re.search(r"revision：(rev\d+)", read.followup_context)[1]
        engine = SimpleNamespace(tool_handlers={"apply_patch": self.patch})
        client_context = SimpleNamespace(effective_mode="qq_text")
        valid_patch = "\n".join([
            "*** Begin " + "Patch",
            "*** Update File: a.py",
            "@@",
            "-value = 1",
            "+value = 2",
            "*** End " + "Patch",
        ])

        bad_cases = (
            ({"patch": "   \n\t "}, "patch", "blank_patch"),
            ({"patch": ""}, "patch", "blank_patch"),
            ({"patch": None}, "patch", "required_field"),
            ({"patch": 123}, "patch", "invalid_type"),
            ({}, "patch", "required_field"),
            ({"patch": valid_patch, "expected_files": None}, "expected_files", "invalid_type"),
            ({"patch": valid_patch, "expected_files": ["a.py"]}, "expected_files", "invalid_type"),
            ({"patch": valid_patch, "expected_files": {"": revision}}, "expected_files", "invalid_path_key"),
            ({"patch": valid_patch, "expected_files": {"   ": revision}}, "expected_files", "invalid_path_key"),
            ({"patch": valid_patch, "expected_files": {'""': revision}}, 'expected_files.""', "quoted_path"),
            ({"patch": valid_patch, "expected_files": {"a.py": None}}, "expected_files.a.py", "invalid_type"),
            ({"patch": valid_patch, "expected_files": {"a.py": 123}}, "expected_files.a.py", "invalid_type"),
            ({"patch": valid_patch, "expected_files": {"a.py": [revision]}}, "expected_files.a.py", "invalid_type"),
            ({"patch": valid_patch, "expected_files": {"a.py": ""}}, "expected_files.a.py", "invalid_revision"),
            ({"patch": valid_patch, "expected_files": {"a.py": "rev0"}}, "expected_files.a.py", "invalid_revision"),
            ({"patch": valid_patch, "expected_files": {"a.py": "bad"}}, "expected_files.a.py", "invalid_revision"),
            ({"patch": valid_patch, "cwd": None}, "cwd", "invalid_type"),
        )
        for source in (NATIVE_OPENAI, NATIVE_ANTHROPIC):
            for args, field, reason in bad_cases:
                with self.subTest(source=source, args=args):
                    invocation = ToolInvocation(name="apply_patch", arguments=args, source=source, id="call-patch-bad")
                    prepared = prepare_tool_invocation(engine, invocation, profile_user_id="alice", session_id="s")
                    self.assertTrue(prepared.normalization_failed)
                    validation = validate_tool_invocation(engine, invocation, prepared=prepared)
                    self.assertFalse(validation.ok)
                    self.assertEqual(validation.code, "bad_args")
                    self.assertIn(f'"field":{json.dumps(field, ensure_ascii=False)}', validation.message)
                    self.assertIn(f'"reason":{json.dumps(reason, ensure_ascii=False)}', validation.message)
                    if reason == "quoted_path":
                        self.assertIn("remove", validation.message)
                        self.assertIn("quotes", validation.message)
                    self.assertNotIn("conditional_fields_invalid", validation.message)
                    self.assertNotIn("input_schema", validation.message)
                    result, envelope = execute_tool_invocation(
                        engine,
                        invocation=invocation,
                        profile_user_id="alice",
                        session_id="s",
                        visual_payload={},
                        now_ts=0,
                        client_context=client_context,
                    )
                    self.assertEqual(envelope.status, "error")
                    self.assertEqual(envelope.data["code"], "bad_args")
                    self.assertEqual(result.stream_events[0]["status"], "rejected")
                    self.assertEqual(target.read_bytes(), b"value = 1\n")

        for direct_bad in (
            {"patch": "   "},
            {"patch": valid_patch, "expected_files": None},
            {"patch": valid_patch, "expected_files": {"a.py": 123}},
            {"patch": valid_patch, "expected_files": {"a.py": "bad"}},
        ):
            direct = self.patch.execute(call=direct_bad, context=self.context)
            self.assertEqual(direct.stream_events[0]["status"], "rejected")
            self.assertNotEqual(direct.stream_events[0]["reason"], "project_workspace_internal_error")
            self.assertEqual(target.read_bytes(), b"value = 1\n")

        # A redundant pair of outer quotes is accepted when the patch itself
        # declares the unquoted path; this removes a retry the model cannot learn from.
        for direct_quoted in (
            {'"a.py"': revision},
            {"'a.py'": revision},
        ):
            target.write_bytes(b"value = 1\n")
            direct = self.patch.execute(
                call={"patch": valid_patch, "expected_files": direct_quoted},
                context=self.context,
            )
            self.assertEqual(direct.stream_events[0]["status"], "succeeded", direct.followup_context)
            self.assertEqual(target.read_bytes(), b"value = 2\n")
        target.write_bytes(b"value = 1\n")

        # Non-paired outer quotes or whitespace-wrapped quotes are not generalized-stripped into "a.py".
        for non_paired_key in ('"a.py', 'a.py"', "'a.py\"", ' "a.py" '):
            with self.subTest(non_paired_key=non_paired_key):
                invocation = ToolInvocation(
                    name="apply_patch",
                    arguments={"patch": valid_patch, "expected_files": {non_paired_key: revision}},
                    source=NATIVE_OPENAI,
                    id=f"call-patch-non-paired-{abs(hash(non_paired_key))}",
                )
                prepared = prepare_tool_invocation(engine, invocation, profile_user_id="alice", session_id="s")
                self.assertFalse(prepared.normalization_failed)
                result, envelope = execute_tool_invocation(
                    engine,
                    invocation=invocation,
                    profile_user_id="alice",
                    session_id="s",
                    visual_payload={},
                    now_ts=0,
                    client_context=client_context,
                )
                self.assertEqual(result.stream_events[0]["status"], "rejected")
                self.assertEqual(result.stream_events[0]["reason"], "file_revision_path_mismatch")
                self.assertEqual(target.read_bytes(), b"value = 1\n")

        # Legal paths with internal quotes are not flagged as quoted_path.
        self.assertEqual(
            self.patch.argument_error({"patch": valid_patch, "expected_files": {'foo"bar.py': revision}}),
            "",
        )
        internal_quote_file = self.cwd / "a'b.py"
        internal_quote_file.write_bytes(b"quoted = 1\n")
        internal_read = self.read.execute(call={"action": "read", "path": "a'b.py"}, context=self.context)
        internal_rev = re.search(r"revision：(rev\d+)", internal_read.followup_context)[1]
        internal_patch = "\n".join([
            "*** Begin " + "Patch",
            "*** Update File: a'b.py",
            "@@",
            "-quoted = 1",
            "+quoted = 2",
            "*** End " + "Patch",
        ])
        internal_invocation = ToolInvocation(
            name="apply_patch",
            arguments={"patch": internal_patch, "expected_files": {"a'b.py": internal_rev}},
            source=NATIVE_OPENAI,
            id="call-patch-internal-quote",
        )
        internal_res, internal_env = execute_tool_invocation(
            engine,
            invocation=internal_invocation,
            profile_user_id="alice",
            session_id="s",
            visual_payload={},
            now_ts=0,
            client_context=client_context,
        )
        self.assertEqual(internal_env.status, "ok", internal_res.followup_context)
        self.assertEqual(internal_res.stream_events[0]["status"], "succeeded")
        self.assertEqual(internal_quote_file.read_bytes(), b"quoted = 2\n")
        self.assertEqual(target.read_bytes(), b"value = 1\n")

        ok_invocation = ToolInvocation(
            name="apply_patch",
            arguments={"patch": valid_patch, "expected_files": {"a.py": revision}},
            source=NATIVE_OPENAI,
            id="call-patch-ok",
        )
        result, envelope = execute_tool_invocation(
            engine,
            invocation=ok_invocation,
            profile_user_id="alice",
            session_id="s",
            visual_payload={},
            now_ts=0,
            client_context=client_context,
        )
        self.assertEqual(envelope.status, "ok", result.followup_context)
        self.assertEqual(result.stream_events[0]["status"], "succeeded")
        self.assertEqual(target.read_bytes(), b"value = 2\n")

    def test_write_file_output_contract_declares_and_chains_revision(self):
        from capcore import validate_tool_spec_result
        from companion_v01.tools.definitions.project_workspace import WORKSPACE_WRITE_TOOL_SPEC
        from companion_v01.tools.exposure.typescript_view import render_tool_output_description
        from companion_v01.tools.orchestration.bridge import _normalize_tool_execution_result

        props = WORKSPACE_WRITE_TOOL_SPEC.output_schema["properties"]
        self.assertIn("revision", props)
        self.assertIn("sha256", props)
        self.assertNotIn("revision", WORKSPACE_WRITE_TOOL_SPEC.output_schema["required"])
        self.assertIn("revision?: string;", render_tool_output_description(WORKSPACE_WRITE_TOOL_SPEC))

        first = self.write.execute(
            call={"path": "draft.txt", "content": "v1\n", "mode": "create"},
            context=self.context,
        )
        self.assertEqual(first.stream_events[0]["status"], "succeeded", first.followup_context)
        first_outcome = _normalize_tool_execution_result(first)
        self.assertEqual(first_outcome.status, "succeeded")
        first_data = first_outcome.data
        self.assertRegex(first_data["revision"], r"^rev\d+$")
        self.assertNotIn("sha256", first_data)
        validate_tool_spec_result(WORKSPACE_WRITE_TOOL_SPEC, first_data)

        second = self.write.execute(
            call={
                "path": "draft.txt",
                "content": "v2\n",
                "mode": "replace",
                "expected_revision": first_data["revision"],
            },
            context=self.context,
        )
        second_outcome = _normalize_tool_execution_result(second)
        self.assertEqual(second_outcome.status, "succeeded", second.followup_context)
        second_data = second_outcome.data
        self.assertRegex(second_data["revision"], r"^rev\d+$")
        self.assertNotEqual(second_data["revision"], first_data["revision"])
        validate_tool_spec_result(WORKSPACE_WRITE_TOOL_SPEC, second_data)

        stale = self.write.execute(
            call={
                "path": "draft.txt",
                "content": "v3\n",
                "mode": "replace",
                "expected_revision": first_data["revision"],
            },
            context=self.context,
        )
        stale_outcome = _normalize_tool_execution_result(stale)
        self.assertEqual(stale_outcome.status, "rejected")
        self.assertNotIn("revision", stale_outcome.data)
        validate_tool_spec_result(WORKSPACE_WRITE_TOOL_SPEC, stale_outcome.data)


if __name__ == "__main__":
    unittest.main()
