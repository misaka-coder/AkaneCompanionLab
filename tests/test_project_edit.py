"""Literal edit: unique replacement, clear recovery, optional revision guard."""
from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import unittest
from types import SimpleNamespace

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.store import MemoryStore
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.execution.preparation import prepare_tool_invocation, validate_tool_invocation
from companion_v01.tools.handlers.project_workspace import ProjectInspectToolHandler, WorkspaceEditToolHandler
from companion_v01.tools.protocol.invocation import ToolInvocation, NATIVE_OPENAI


class ProjectEditFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.service = ProjectWorkspaceService(
            store=MemoryStore(self.root / "data"),
            execution_workspace_root=self.root / "work",
        )
        self.scope = self.service.scope_for(profile_user_id="alice", session_id="s", client_mode="qq_text")
        created = self.service.create(scope=self.scope, display_name="edit-fixture")
        self.cwd = Path(created["working_directory"])
        self.context = ToolExecutionContext("alice", "s", 0, {}, client_mode="qq_text")
        self.store = HostJobStore(self.root / "jobs.db")
        self.read = ProjectInspectToolHandler(service=self.service)
        self.edit = WorkspaceEditToolHandler(service=self.service)
        for handler in (self.read, self.edit):
            handler.reference_store = self.store

    def _edit(self, **args):
        return self.edit.execute(call=args, context=self.context)

    def test_unique_literal_replace_preserves_bom_and_crlf(self):
        target = self.cwd / "notes.txt"
        target.write_bytes(b"\xef\xbb\xbfalpha\r\nbeta\r\ngamma\r\n")
        result = self._edit(path="notes.txt", old_string="beta", new_string="BETA")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertEqual(target.read_bytes(), b"\xef\xbb\xbfalpha\r\nBETA\r\ngamma\r\n")
        self.assertIn('"replacements":1', result.followup_context)

    def test_repeated_text_is_rejected_without_mutation_and_replace_all_works(self):
        target = self.cwd / "repeat.txt"
        target.write_text("token\ntoken\ntoken\n", encoding="utf-8")
        rejected = self._edit(path="repeat.txt", old_string="token", new_string="value")
        self.assertEqual(rejected.stream_events[0]["status"], "rejected")
        self.assertEqual(rejected.stream_events[0]["reason"], "old_string_not_unique")
        self.assertIn("replace_all_true", rejected.followup_context)
        self.assertEqual(target.read_text(encoding="utf-8"), "token\ntoken\ntoken\n")

        replaced = self._edit(path="repeat.txt", old_string="token", new_string="value", replace_all=True)
        self.assertEqual(replaced.stream_events[0]["status"], "succeeded", replaced.followup_context)
        self.assertEqual(target.read_text(encoding="utf-8"), "value\nvalue\nvalue\n")
        self.assertIn('"replacements":3', replaced.followup_context)

    def test_missing_old_text_returns_a_real_read_hint_and_changes_nothing(self):
        target = self.cwd / "hint.txt"
        target.write_text("actual\n", encoding="utf-8")
        rejected = self._edit(path="hint.txt", old_string="missing", new_string="value")
        self.assertEqual(rejected.stream_events[0]["reason"], "old_string_not_found")
        payload = json.loads(rejected.followup_context.split("实际返回数据：", 1)[1].split("。请依据", 1)[0])
        self.assertEqual(payload["suggested_read"]["action"], "read")
        self.assertEqual(payload["suggested_read"]["path"], "hint.txt")
        self.assertTrue(
            payload["suggested_read"].get("cwd") or payload["suggested_read"].get("workspace_id")
        )
        self.assertEqual(target.read_text(encoding="utf-8"), "actual\n")

    def test_revision_guard_rejects_stale_or_wrong_file(self):
        first = self.cwd / "first.txt"
        second = self.cwd / "second.txt"
        first.write_text("one\n", encoding="utf-8")
        second.write_text("one\n", encoding="utf-8")
        read = self.read.execute(call={"action": "read", "path": "first.txt"}, context=self.context)
        revision = re.search(r"revision：(rev\d+)", read.followup_context)[1]

        wrong = self._edit(path="second.txt", old_string="one", new_string="two", expected_revision=revision)
        self.assertEqual(wrong.stream_events[0]["reason"], "file_revision_path_mismatch")
        self.assertEqual(second.read_text(encoding="utf-8"), "one\n")

        stale = self._edit(path="first.txt", old_string="one", new_string="two", expected_revision=revision)
        self.assertEqual(stale.stream_events[0]["status"], "succeeded", stale.followup_context)
        self.assertEqual(first.read_text(encoding="utf-8"), "two\n")

        again = self._edit(path="first.txt", old_string="two", new_string="three", expected_revision=revision)
        self.assertEqual(again.stream_events[0]["reason"], "base_hash_mismatch")
        self.assertEqual(first.read_text(encoding="utf-8"), "two\n")

    def test_optional_revision_is_not_required_for_normal_edit(self):
        target = self.cwd / "plain.txt"
        target.write_text("before\n", encoding="utf-8")
        result = self._edit(path="plain.txt", old_string="before", new_string="after")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertEqual(target.read_text(encoding="utf-8"), "after\n")

    def test_edit_returns_a_short_reference_that_it_accepts_back(self):
        """edit must hand back the same revN shape it consumes, not a raw hash."""
        target = self.cwd / "round.txt"
        target.write_text("alpha\n", encoding="utf-8")
        first = self._edit(path="round.txt", old_string="alpha", new_string="beta")
        self.assertEqual(first.stream_events[0]["status"], "succeeded", first.followup_context)
        payload = json.loads(first.followup_context.split("实际返回数据：", 1)[1].split("。请依据", 1)[0])
        self.assertRegex(payload["revision"], r"^rev\d+$")

        guarded = self._edit(path="round.txt", old_string="beta", new_string="gamma",
                            expected_revision=payload["revision"])
        self.assertEqual(guarded.stream_events[0]["status"], "succeeded", guarded.followup_context)
        self.assertEqual(target.read_text(encoding="utf-8"), "gamma\n")

    def test_bad_argument_types_are_named_and_file_is_untouched(self):
        target = self.cwd / "safe.txt"
        target.write_text("keep\n", encoding="utf-8")
        engine = SimpleNamespace(tool_handlers={"edit": self.edit})
        cases = (
            ({"path": "safe.txt", "old_string": None, "new_string": "x"}, "old_string"),
            ({"path": "safe.txt", "old_string": "keep", "new_string": None}, "new_string"),
            ({"path": "safe.txt", "old_string": "", "new_string": "x"}, "old_string"),
            ({"path": "safe.txt", "old_string": "keep", "new_string": "x", "replace_all": "yes"}, "replace_all"),
            ({"path": "", "old_string": "keep", "new_string": "x"}, "path"),
        )
        for args, field in cases:
            with self.subTest(args=args):
                invocation = ToolInvocation(name="edit", arguments=args, source=NATIVE_OPENAI, id="call-edit-bad")
                prepared = prepare_tool_invocation(engine, invocation, profile_user_id="alice", session_id="s")
                self.assertTrue(prepared.normalization_failed)
                validation = validate_tool_invocation(engine, invocation, prepared=prepared)
                self.assertFalse(validation.ok)
                self.assertEqual(validation.code, "bad_args")
                self.assertIn(f'"field":"{field}"', validation.message)
                self.assertNotIn("input_schema", validation.message)
                self.assertEqual(target.read_text(encoding="utf-8"), "keep\n")

    def test_non_utf8_and_missing_file_are_structured_rejections(self):
        binary = self.cwd / "binary.dat"
        binary.write_bytes(b"\xff\xfe\x00")
        bad = self._edit(path="binary.dat", old_string="x", new_string="y")
        self.assertEqual(bad.stream_events[0]["reason"], "source_not_utf8")
        missing = self._edit(path="missing.txt", old_string="x", new_string="y")
        self.assertEqual(missing.stream_events[0]["reason"], "source_missing")

    def test_empty_new_string_deletes_the_matched_text(self):
        target = self.cwd / "delete.txt"
        target.write_text("keep\nremove me\nkeep\n", encoding="utf-8")
        result = self._edit(path="delete.txt", old_string="remove me\n", new_string="")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep\nkeep\n")

    def test_reformatted_text_still_matches_and_names_the_relaxed_rule(self):
        """Trailing spaces, indentation and inner spacing are the model's near-misses."""
        target = self.cwd / "relaxed.py"
        target.write_text("def run():\n    first   call   \n    second(1,  2)\n", encoding="utf-8")

        padded = self._edit(path="relaxed.py", old_string="    first   call\n", new_string="    first()\n")
        self.assertEqual(padded.stream_events[0]["status"], "succeeded", padded.followup_context)
        self.assertIn('"matched_by":"line_trimmed"', padded.followup_context)
        self.assertEqual(target.read_text(encoding="utf-8"), "def run():\n    first()\n    second(1,  2)\n")

        dedented = self._edit(path="relaxed.py", old_string="first()\nsecond(1, 2)", new_string="first()\nsecond(1, 2, 3)")
        self.assertEqual(dedented.stream_events[0]["status"], "succeeded", dedented.followup_context)
        self.assertEqual(
            target.read_text(encoding="utf-8"),
            "def run():\n    first()\n    second(1, 2, 3)\n",
            "the matched block keeps the indentation the file already used",
        )

    def test_escaped_newlines_are_understood_only_when_they_are_the_match(self):
        target = self.cwd / "escaped.txt"
        target.write_bytes(b"alpha\nbeta\n")
        result = self._edit(path="escaped.txt", old_string="alpha\\nbeta", new_string="gamma\\ndelta")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertIn('"matched_by":"unescaped"', result.followup_context)
        self.assertEqual(target.read_bytes(), b"gamma\ndelta\n")

    def test_relaxed_matching_never_picks_one_of_several_candidates(self):
        target = self.cwd / "twice.py"
        target.write_text("if flag:\n    stop()\nif other:\n    stop()\n", encoding="utf-8")
        exact = self._edit(path="twice.py", old_string="stop()", new_string="halt()")
        self.assertEqual(exact.stream_events[0]["reason"], "old_string_not_unique")
        self.assertIn('"occurrence_count":2', exact.followup_context)

        # Relaxed rules must not silently choose one of two equally good blocks.
        relaxed = self._edit(path="twice.py", old_string="  stop()  ", new_string="halt()")
        self.assertEqual(relaxed.stream_events[0]["reason"], "old_string_not_unique")
        self.assertEqual(target.read_text(encoding="utf-8"), "if flag:\n    stop()\nif other:\n    stop()\n")

    def test_byte_exact_match_reports_no_relaxed_rule(self):
        target = self.cwd / "exact.txt"
        target.write_bytes(b"alpha\nbeta\n")
        result = self._edit(path="exact.txt", old_string="alpha\nbeta", new_string="alpha\nBETA")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertNotIn("matched_by", result.followup_context)

    def test_multi_line_crlf_block_matches_lf_arguments(self):
        target = self.cwd / "windows.txt"
        target.write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
        result = self._edit(path="windows.txt", old_string="alpha\nbeta", new_string="alpha\nBETA")
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        self.assertIn('"matched_by":"exact_crlf"', result.followup_context)
        self.assertEqual(target.read_bytes(), b"alpha\r\nBETA\r\ngamma\r\n")


class ReferenceStoreRegistrationTests(unittest.TestCase):
    """A tool that prints revN must receive the job store, or it rejects its own output."""

    def test_revision_tools_are_registered_for_the_reference_store(self):
        from companion_v01.bots.bindings.jobs import REFERENCE_STORE_TOOLS

        required = {"project_inspect", "write_file", "edit", "apply_patch"}
        self.assertTrue(
            required <= set(REFERENCE_STORE_TOOLS),
            f"missing reference-aware tools: {sorted(required - set(REFERENCE_STORE_TOOLS))}",
        )

    def test_registered_names_are_canonical_tool_names(self):
        from companion_v01.bots.bindings.jobs import REFERENCE_STORE_TOOLS
        from companion_v01.tools.protocol.names import canonical_tool_name

        for name in REFERENCE_STORE_TOOLS:
            self.assertEqual(
                canonical_tool_name(name), name,
                f"{name} is not a canonical tool name; check the rename aliases",
            )


if __name__ == "__main__":
    unittest.main()
