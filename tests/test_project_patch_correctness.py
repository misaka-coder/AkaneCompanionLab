"""Ordered patch matching, byte preservation and revision guards on temporary files."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.project_workspace import ProjectInspectToolHandler, WorkspacePatchToolHandler


class ProjectPatchCorrectnessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.service = ProjectWorkspaceService(
            store=MemoryStore(self.root / "data"), execution_workspace_root=self.root / "execution",
        )
        self.scope = self.service.scope_for(profile_user_id="alice", session_id="patch", client_mode="qq_text")
        created = self.service.create(scope=self.scope, display_name="Patch correctness")
        self.cwd = Path(created["working_directory"])
        self.context = ToolExecutionContext("alice", "patch", 0, {}, client_mode="qq_text")
        references = HostJobStore(self.root / "jobs.db")
        self.reader = ProjectInspectToolHandler(service=self.service)
        self.handler = WorkspacePatchToolHandler(service=self.service)
        for handler in (self.reader, self.handler):
            handler.reference_store = references

    def put(self, name, data):
        target = self.cwd / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target

    def execute(self, body, expected=None):
        call = self.handler.normalize_call({
            "type": "apply_patch", "patch": "*** Begin Patch\n" + body + "*** End Patch\n",
            "expected_files": expected or {},
        })
        self.assertIsNotNone(call)
        return self.handler.execute(call=call, context=self.context)

    def succeeded(self, body, expected=None):
        result = self.execute(body, expected)
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        return result

    def rejected(self, body, reason, expected=None):
        before = {p.relative_to(self.cwd).as_posix(): p.read_bytes() for p in self.cwd.rglob("*") if p.is_file()}
        with patch.object(self.service, "_atomic_write", wraps=self.service._atomic_write) as writer:
            result = self.execute(body, expected)
            self.assertEqual(result.stream_events[0]["status"], "rejected", result.followup_context)
            self.assertEqual(result.stream_events[0]["reason"], reason, result.followup_context)
            writer.assert_not_called()
        after = {p.relative_to(self.cwd).as_posix(): p.read_bytes() for p in self.cwd.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        return result.state_updates["project_workspace"]

    def revision(self, name):
        result = self.reader.execute(call={"action": "read", "path": name}, context=self.context)
        self.assertEqual(result.stream_events[0]["status"], "succeeded", result.followup_context)
        return re.search(r"revision：(rev\d+)", result.followup_context)[1]

    def test_context_eof_append_inserts_separator_without_inventing_final_newline(self):
        for initial, expected in ((b"tail", b"tail\nnext"),
                                  (b"head\r\ntail", b"head\r\ntail\r\nnext"),
                                  (b"head\ntail", b"head\ntail\nnext"),
                                  (b"tail\r\n", b"tail\r\nnext\r\n")):
            with self.subTest(initial=initial):
                target = self.put("eof.txt", initial)
                self.succeeded("*** Update File: eof.txt\n@@\n tail\n+next\n")
                self.assertEqual(target.read_bytes(), expected)

    def test_context_only_section_locates_later_edit_with_repeated_text(self):
        for newline, ending in (("\n", "\n"), ("\r\n", "")):
            with self.subTest(newline=newline, ending=ending):
                source = newline.join(("class Before:", "    value = 1", "", "class Example:", "    value = 1")) + ending
                target = self.put("example.py", source.encode())
                revision = self.revision("example.py")
                self.succeeded("*** Update File: example.py\n@@\n class Example:\n"
                               "@@\n-    value = 1\n+    value = 2\n", {"example.py": revision})
                self.assertEqual(target.read_bytes(), source.replace("class Example:" + newline + "    value = 1",
                                                                    "class Example:" + newline + "    value = 2").encode())

    def test_chained_navigation_inserts_at_context_instead_of_file_end(self):
        source = b"class Example:\n    def first(self):\n        return 1\n    def second(self):\n        return 2\n"
        target = self.put("example.py", source)
        self.succeeded("*** Update File: example.py\n@@\n class Example:\n"
                       "@@\n     def first(self):\n@@\n+        ready = True\n")
        self.assertEqual(target.read_bytes(), source.replace(b"    def first(self):\n",
                                                             b"    def first(self):\n        ready = True\n"))

    def test_navigation_after_an_edit_preserves_both_changes(self):
        target = self.put("example.py", b"version = 1\nclass Example:\n    value = 1\n# end\n")
        self.succeeded("*** Update File: example.py\n@@\n-version = 1\n+version = 2\n"
                       "@@\n class Example:\n@@\n-    value = 1\n+    value = 2\n@@\n # end\n")
        self.assertEqual(target.read_bytes(), b"version = 2\nclass Example:\n    value = 2\n# end\n")

    def test_invalid_navigation_rejects_all_files_before_writing(self):
        self.put("first.txt", b"old\n")
        self.put("example.py", b"class Example:\nclass Example:\n    value = 1\n")
        facts = self.rejected("*** Update File: first.txt\n@@\n-old\n+new\n"
                              "*** Update File: example.py\n@@\n class Missing:\n"
                              "@@\n-    value = 1\n+    value = 2\n", "hunk_not_applicable")
        self.assertEqual(facts["mismatch"], "context_not_found")

    def test_context_only_update_is_not_reported_as_a_change(self):
        self.put("first.txt", b"old\n")
        self.put("example.py", b"class Example:\n")
        facts = self.rejected("*** Update File: first.txt\n@@\n-old\n+new\n"
                              "*** Update File: example.py\n@@\n class Example:\n", "patch_update_has_no_changes")
        self.assertEqual(facts["path"], "example.py")

    def test_context_only_rename_is_a_real_file_operation(self):
        source = self.put("old.py", b"class Example:\r\n    value = 1")
        self.succeeded("*** Update File: old.py\n*** Move to: new.py\n@@\n class Example:\n")
        self.assertFalse(source.exists())
        self.assertEqual((self.cwd / "new.py").read_bytes(), b"class Example:\r\n    value = 1")

    def test_navigation_does_not_bypass_revision_guard(self):
        target = self.put("example.py", b"class Example:\n    value = 1\n")
        revision = self.revision("example.py")
        target.write_bytes(target.read_bytes() + b"# another edit\n")
        self.rejected("*** Update File: example.py\n@@\n class Example:\n"
                      "@@\n-    value = 1\n+    value = 2\n", "base_hash_mismatch", {"example.py": revision})

    def test_pure_append_and_anchor_append_keep_eof_status(self):
        for hunk in ("@@\n+next\n", "@@ tail\n+next\n"):
            with self.subTest(hunk=hunk):
                target = self.put("eof.txt", b"tail")
                self.succeeded("*** Update File: eof.txt\n" + hunk)
                self.assertEqual(target.read_bytes(), b"tail\nnext")

    def test_explicit_empty_final_records_keep_required_separators(self):
        for empty_lines in (1, 2):
            with self.subTest(empty_lines=empty_lines):
                target = self.put("eof.txt", b"tail")
                self.succeeded("*** Update File: eof.txt\n@@\n tail\n" + "+\n" * empty_lines)
                self.assertEqual(target.read_bytes(), b"tail" + b"\n" * empty_lines)

    def test_replacement_keeps_existing_final_newline_convention(self):
        for initial, expected in ((b"old", b"new"), (b"old\n", b"new\n"),
                                  (b"old\r\n", b"new\r\n"), (b"head\r\nold", b"head\r\nnew")):
            with self.subTest(initial=initial):
                target = self.put("eof.txt", initial)
                self.succeeded("*** Update File: eof.txt\n@@\n-old\n+new\n")
                self.assertEqual(target.read_bytes(), expected)

    def test_deleted_eof_keeps_unterminated_convention_and_empty_result_is_empty(self):
        target = self.put("eof.txt", b"head\r\ntail")
        self.succeeded("*** Update File: eof.txt\n@@\n-tail\n")
        self.assertEqual(target.read_bytes(), b"head")
        self.succeeded("*** Update File: eof.txt\n@@\n-head\n")
        self.assertEqual(target.read_bytes(), b"")

    def test_untouched_context_preserves_mixed_line_terminators(self):
        target = self.put("mixed.txt", b"first\nold\r\nlast")
        self.succeeded("*** Update File: mixed.txt\n@@\n first\n-old\n+new\n last\n")
        self.assertEqual(target.read_bytes(), b"first\nnew\r\nlast")

    def test_empty_source_and_new_files_keep_patch_body_newlines(self):
        target = self.put("empty.txt", b"")
        self.succeeded("*** Update File: empty.txt\n@@\n+new\n*** Add File: added.txt\n+added\n")
        self.assertEqual(target.read_bytes(), b"new\n")
        self.assertEqual((self.cwd / "added.txt").read_bytes(), b"added\n")

    def test_untouched_splitlines_separators_are_not_given_extra_newlines(self):
        for ending in ("\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
            with self.subTest(ending=repr(ending)):
                target = self.put("control.txt", ("prefix" + ending + "old\nlast").encode())
                self.succeeded("*** Update File: control.txt\n@@\n-old\n+new\n")
                self.assertEqual(target.read_bytes(), ("prefix" + ending + "new\nlast").encode())

    def test_rename_without_hunks_is_byte_preserving_including_bom_crlf_and_eof(self):
        for data in (b"\xef\xbb\xbfhead\r\ntail", b"head\r\n", b"head\vtail", b""):
            with self.subTest(data=data):
                self.put("source.txt", data)
                (self.cwd / "moved.txt").unlink(missing_ok=True)
                self.succeeded("*** Update File: source.txt\n*** Move to: moved.txt\n")
                self.assertFalse((self.cwd / "source.txt").exists())
                self.assertEqual((self.cwd / "moved.txt").read_bytes(), data)

    def test_indented_anchor_preserves_indent_tabs_and_trailing_spaces(self):
        for anchor in ("    def inner():", "\tdef inner():", "    def inner():  "):
            with self.subTest(anchor=anchor):
                target = self.put("anchor.py", (anchor + "\r\n        old\r\n").encode())
                self.succeeded("*** Update File: anchor.py\n@@ " + anchor + "\n-        old\n+        new\n")
                self.assertEqual(target.read_bytes(), (anchor + "\r\n        new\r\n").encode())

    def test_anchor_tolerates_indentation_and_preserves_source_bytes(self):
        target = self.put("anchor.py", b"    def inner():  \n        old\n")
        self.succeeded("*** Update File: anchor.py\n@@ def inner():\n-        old\n+        new\n")
        self.assertEqual(target.read_bytes(), b"    def inner():  \n        new\n")

    def test_trailing_whitespace_fallback_preserves_untouched_bytes(self):
        target = self.put("space.py", b"header  \r\n    value = 1\t\r\nfooter  \r\n")
        self.succeeded("*** Update File: space.py\n@@\n header\n-    value = 1\n+    value = 2\n footer\n")
        self.assertEqual(target.read_bytes(), b"header  \r\n    value = 2\r\nfooter  \r\n")

    def test_match_pass_priority_is_checked_across_the_whole_remaining_file(self):
        cases = (
            ("label \nlabel\n", "label", "label \nchosen\n"),
            (" label\nlabel\t\n", "label", " label\nchosen\n"),
            ("alpha—beta\n alpha-beta\n", "alpha-beta", "alpha—beta\nchosen\n"),
            ("\tcaption = “alpha—beta”\n", 'caption = "alpha-beta"', "chosen\n"),
        )
        for before, old, expected in cases:
            with self.subTest(before=before):
                target = self.put("priority.txt", before.encode())
                self.succeeded("*** Update File: priority.txt\n@@\n-" + old + "\n+chosen\n")
                self.assertEqual(target.read_text(encoding="utf-8"), expected)

    def test_fuzzy_context_preserves_actual_source_and_explicit_new_indentation(self):
        target = self.put("indent.py", '# “caption—text”\r\n    value = 1\r\n'.encode())
        self.succeeded('*** Update File: indent.py\n@@\n # "caption-text"\n-value = 1\n+    value = 2\n')
        self.assertEqual(target.read_bytes(), '# “caption—text”\r\n    value = 2\r\n'.encode())

    def test_punctuation_variants_match_on_either_side(self):
        for variants, ascii_text in (("‐‑‒–—―−", "-"), ("‘’‚‛", "'"), ("“”„‟", '"'),
                                     ("\u00a0\u2002\u2007\u202f\u3000", " ")):
            for variant in variants:
                for source, pattern in ((variant, ascii_text), (ascii_text, variant)):
                    with self.subTest(source=source, pattern=pattern):
                        target = self.put("punctuation.txt", ("left" + source + "right\n").encode())
                        self.succeeded("*** Update File: punctuation.txt\n@@\n-left" + pattern + "right\n+done\n")
                        self.assertEqual(target.read_bytes(), b"done\n")

    def test_first_hunk_can_omit_marker_and_use_bare_blank_context(self):
        target = self.put("implicit.txt", b"old\r\n\r\ntail\r\n")
        self.succeeded("*** Update File: implicit.txt\n-old\n+new\n\n+inserted\n@@\n-tail\n+end\n")
        self.assertEqual(target.read_bytes(), b"new\r\n\r\ninserted\r\nend\r\n")

    def test_eof_marker_selects_tail_and_keeps_existing_newline_convention(self):
        for ending in (b"", b"\n", b"\r\n"):
            with self.subTest(ending=ending):
                target = self.put("tail.txt", b"repeat\nseparator\nrepeat " + ending)
                self.succeeded("*** Update File: tail.txt\n-repeat\n+changed\n*** End of File\n\n")
                self.assertEqual(target.read_bytes(), b"repeat\nseparator\nchanged" + ending)

    def test_eof_marker_rejects_non_tail_and_overlapping_edits_before_writing(self):
        self.put("first.txt", b"old\n")
        self.put("tail.txt", b"old\nlast\n")
        for body in ("-old\n+new\n*** End of File\n",
                     "-last\n+once\n@@\n-last\n+twice\n*** End of File\n"):
            with self.subTest(body=body):
                self.rejected("*** Update File: first.txt\n-old\n+new\n*** Update File: tail.txt\n" + body,
                              "hunk_not_applicable")

    def test_eof_marker_makes_anchored_pure_addition_append(self):
        target = self.put("append.txt", b"heading\nbody\n")
        self.succeeded("*** Update File: append.txt\n@@ heading\n+last\n*** End of File\n")
        self.assertEqual(target.read_bytes(), b"heading\nbody\nlast\n")

    def test_similar_words_are_not_accepted_as_old_source(self):
        self.put("state.txt", b"mode = active\n")
        self.rejected("*** Update File: state.txt\n-mode = inactive\n+mode = stopped\n", "hunk_not_applicable")

    def test_unique_fragment_rewrites_whole_long_row(self):
        row = "| `settings/` | " + "she reads real backend values and never fakes a success. " * 12 + "|\n"
        target = self.put("README.md", b"intro\n" + row.encode() + b"tail\n")
        self.succeeded(
            "*** Update File: README.md\n@@\n"
            "-| `settings/` | she reads real backend values and never fakes a success.\n"
            "+| `settings/` | rewritten row |\n"
        )
        self.assertEqual(target.read_bytes(), b"intro\n| `settings/` | rewritten row |\ntail\n")

    def test_ambiguous_fragment_is_reported_instead_of_guessed(self):
        first = b"a = 'the same long sentence lives in two rows here'\n"
        second = b"b = 'the same long sentence lives in two rows here'\n"
        target = self.put("twins.txt", first + second)
        facts = self.rejected(
            "*** Update File: twins.txt\n@@\n-the same long sentence lives in two rows here\n+changed\n",
            "hunk_not_applicable",
        )
        self.assertFalse(facts["files_changed"])
        self.assertEqual([item["line"] for item in facts["substring_candidates"]], [1, 2])
        self.assertEqual(target.read_bytes(), first + second)

    def test_very_short_fragment_does_not_take_the_containment_path(self):
        target = self.put("short.txt", b"value = 12345\n")
        self.rejected("*** Update File: short.txt\n@@\n-12345\n+999\n", "hunk_not_applicable")
        self.assertEqual(target.read_bytes(), b"value = 12345\n")

    def test_whitespace_fallback_selects_first_match_and_keeps_revision_checks(self):
        target = self.put("space.py", b"old \nold\t\n")
        self.succeeded("*** Update File: space.py\n@@\n-old\n+new\n")
        self.assertEqual(target.read_bytes(), b"new\nold\t\n")
        revision = self.revision("space.py")
        (self.cwd / "space.py").write_bytes(b"old  \n")
        self.rejected("*** Update File: space.py\n@@\n-old\n+new\n", "base_hash_mismatch", {"space.py": revision})

    def test_stale_text_returns_actual_region_and_can_be_repaired_without_rereading(self):
        self.put("first.txt", b"old\n")
        target = self.put("settings.py", b"# settings\ndef load():\n    timeout = 30\n    return timeout\n")
        facts = self.rejected("*** Update File: first.txt\n@@\n-old\n+new\n"
                              "*** Update File: settings.py\n@@\n def load():\n-    timeout = 10\n+    timeout = 60\n"
                              "     return timeout\n", "hunk_not_applicable")
        region = facts["similar_regions"][0]
        self.assertFalse(facts["files_changed"])
        self.assertEqual(region["start_line"], 2)
        self.assertFalse(region["context_truncated"])
        actual = next(line["text"] for line in region["context"] if "timeout =" in line["text"])
        self.assertEqual(actual, "    timeout = 30")
        self.succeeded("*** Update File: settings.py\n@@\n-" + actual + "\n+    timeout = 60\n")
        self.assertEqual(target.read_bytes(), b"# settings\ndef load():\n    timeout = 60\n    return timeout\n")

    def test_mismatch_feedback_fits_tool_budget_for_long_unicode_source(self):
        lines = [f"key_{index} = " + "🙂" * 500 for index in range(20)]
        target = self.put("long.txt", ("\n".join(lines) + "\n").encode())
        expected = list(lines)
        expected[10] = "key_10 = old"
        result = self.execute("*** Update File: long.txt\n@@\n" + "\n".join("-" + line for line in expected) + "\n+new\n")
        self.assertEqual(result.stream_events[0]["status"], "rejected")
        self.assertLessEqual(len(result.followup_context.encode("utf-8")), self.handler.tool_spec().max_result_bytes)
        self.assertTrue(result.state_updates["project_workspace"]["expected_context_truncated"])
        self.assertEqual(target.read_text(encoding="utf-8"), "\n".join(lines) + "\n")

    def test_repeated_anchors_advance_through_original_source(self):
        target = self.put("anchor.py", b"    inner\nold\n    inner\nold\n")
        self.succeeded("*** Update File: anchor.py\n@@ inner\n-old\n+first\n"
                       "@@ inner\n-old\n+second\n")
        self.assertEqual(target.read_bytes(), b"    inner\nfirst\n    inner\nsecond\n")

    def test_repeated_context_is_selected_in_order_in_a_multifile_patch(self):
        first = self.put("first.txt", b"first\n")
        target = self.put("second.txt", b"first section\nsame\nsecond section\nsame\n")
        self.succeeded("*** Update File: first.txt\n@@\n-first\n+changed\n"
                       "*** Update File: second.txt\n@@\n-same\n+one\n@@\n-same\n+two\n")
        self.assertEqual(first.read_bytes(), b"changed\n")
        self.assertEqual(target.read_bytes(), b"first section\none\nsecond section\ntwo\n")

    def test_mismatch_diagnostics_bound_source_excerpts_and_mark_long_lines(self):
        self.put("many.txt", (("x" * 500 + "\nsame\n") * 20).encode())
        facts = self.rejected("*** Update File: many.txt\n@@\n " + "x" * 500 + "\n-missing\n+new\n", "hunk_not_applicable")
        self.assertTrue(facts["similar_regions"])
        self.assertLessEqual(len(facts["similar_regions"]), 2)
        for excerpt in facts["similar_regions"]:
            self.assertLessEqual(len(excerpt["context"]), 12)
            for line in excerpt["context"]:
                self.assertLessEqual(len(line["text"]), 160)
                self.assertEqual(line["preview_truncated"], line["line"] % 2 == 1)

    def test_reverse_order_hunk_reports_search_boundary_without_guessed_context(self):
        self.put("order.txt", b"first\nsecond\n")
        facts = self.rejected("*** Update File: order.txt\n@@\n-second\n+new second\n"
                              "@@\n-first\n+new first\n", "hunk_not_applicable")
        self.assertEqual(facts["mismatch"], "context_not_found")
        self.assertEqual(facts["hunk"], 2)
        self.assertEqual(facts["search_start_line"], 3)
        self.assertTrue(facts["similar_regions"][0]["before_search_start"])

    def test_bom_is_literal_source_text_not_stripped_by_read_or_patch(self):
        target = self.put("bom.txt", b"\xef\xbb\xbfold\r\n")
        read = self.reader.execute(call={"action": "read", "path": "bom.txt"}, context=self.context)
        self.assertIn("\ufeffold", read.followup_context)
        self.rejected("*** Update File: bom.txt\n@@\n-old\n+new\n", "hunk_not_applicable")
        self.succeeded("*** Update File: bom.txt\n@@\n-\ufeffold\n+\ufeffnew\n")
        self.assertEqual(target.read_bytes(), b"\xef\xbb\xbfnew\r\n")

    def test_bom_in_untouched_context_survives_eof_append(self):
        target = self.put("bom.txt", b"\xef\xbb\xbftail")
        self.succeeded("*** Update File: bom.txt\n@@\n \ufefftail\n+next\n")
        self.assertEqual(target.read_bytes(), b"\xef\xbb\xbftail\nnext")

    def test_stale_revision_is_rejected_even_when_context_still_matches(self):
        target = self.put("source.txt", b"old\n")
        revision = self.revision("source.txt")
        target.write_bytes(b"externally added\nold\n")
        self.rejected("*** Update File: source.txt\n@@\n-old\n+new\n", "base_hash_mismatch", {"source.txt": revision})

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive path identity")
    def test_windows_case_alias_stale_revision_cannot_bypass_cas(self):
        target = self.put("Nested/Source.txt", b"old\r\n")
        revision = self.revision("Nested/Source.txt")
        target.write_bytes(b"external\r\nold\r\n")
        self.rejected("*** Update File: nested/source.txt\n@@\n-old\n+new\n", "base_hash_mismatch",
                      {"NESTED\\SOURCE.TXT": revision})

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive path identity")
    def test_windows_case_alias_current_revision_and_delete_guard_work(self):
        target = self.put("Case.txt", b"old\n")
        revision = self.revision("Case.txt")
        self.succeeded("*** Update File: case.txt\n@@\n-old\n+new\n", {"CASE.TXT": revision})
        self.assertEqual(target.read_bytes(), b"new\n")
        self.rejected("*** Delete File: case.txt\n", "base_hash_mismatch", {"CASE.TXT": revision})

    def test_guard_slash_and_dot_aliases_use_same_identity(self):
        target = self.put("nested/source.txt", b"old\n")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.succeeded("*** Update File: ./nested/source.txt\n@@\n-old\n+new\n",
                       {"nested\\source.txt": digest, "./nested/source.txt": digest})
        self.assertEqual(target.read_bytes(), b"new\n")

    def test_conflicting_guard_aliases_are_rejected_not_last_write_wins(self):
        self.put("source.txt", b"old\n")
        facts = self.rejected("*** Update File: source.txt\n@@\n-old\n+new\n", "expected_file_conflict",
                              {"source.txt": "0" * 64, "./source.txt": "1" * 64})
        self.assertEqual(facts["path"], "source.txt")
        self.assertIn("reread", facts["recommended_action"])

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive path identity")
    def test_windows_conflicting_case_guard_aliases_are_rejected(self):
        self.put("source.txt", b"old\n")
        self.rejected("*** Update File: source.txt\n@@\n-old\n+new\n", "expected_file_conflict",
                      {"SOURCE.TXT": "0" * 64, "source.txt": "1" * 64})

    def test_unused_guard_reports_path_and_recovery_without_mutation(self):
        self.put("source.txt", b"old\n")
        facts = self.rejected("*** Update File: source.txt\n@@\n-old\n+new\n", "expected_file_not_in_patch",
                              {"typo.txt": "0" * 64})
        self.assertEqual(facts["paths"], ["typo.txt"])
        self.assertIn("expected_files", facts["recommended_action"])

    def test_guard_revisions_remain_bound_to_real_file_and_conversation(self):
        self.put("source.txt", b"old\n")
        self.put("other.txt", b"old\n")
        revision = self.revision("source.txt")
        self.rejected("*** Update File: other.txt\n@@\n-old\n+new\n", "file_revision_path_mismatch", {"other.txt": revision})
        self.rejected("*** Update File: source.txt\n@@\n-old\n+new\n", "file_revision_unknown", {"source.txt": "rev999999"})
        from dataclasses import replace
        self.context = replace(self.context, session_id="different-conversation")
        other_scope = self.service.scope_for(profile_user_id="alice", session_id=self.context.session_id, client_mode="qq_text")
        self.service.select(scope=other_scope, workspace_id=self.service.current(scope=self.scope)["workspace_id"])
        self.rejected("*** Update File: source.txt\n@@\n-old\n+new\n", "file_revision_unknown", {"source.txt": revision})

    def test_rename_source_and_destination_hash_guards_are_both_checked(self):
        target = self.put("source.txt", b"old\n")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        body = "*** Update File: source.txt\n*** Move to: moved.txt\n"
        for guards in ({"source.txt": digest, "moved.txt": "0" * 64},
                       {"source.txt": "0" * 64, "moved.txt": digest}):
            with self.subTest(guards=guards):
                self.rejected(body, "base_hash_mismatch", guards)
        self.succeeded(body, {"source.txt": digest, "moved.txt": digest})
        self.assertFalse(target.exists())
        self.assertEqual((self.cwd / "moved.txt").read_bytes(), b"old\n")

    def test_rename_does_not_bypass_handler_destination_revision_binding(self):
        self.put("source.txt", b"old\n")
        revision = self.revision("source.txt")
        body = "*** Update File: source.txt\n*** Move to: moved.txt\n"
        self.rejected(body, "file_revision_path_mismatch", {"moved.txt": revision})
        self.succeeded(body, {"source.txt": revision})

    def test_later_stale_guard_preflights_all_files_including_create_delete_and_rename(self):
        self.put("remove.txt", b"remove\n")
        self.put("move.txt", b"move\n")
        target = self.put("last.txt", b"old\n")
        revision = self.revision("last.txt")
        target.write_bytes(b"external\nold\n")
        self.rejected("*** Add File: nested/new.txt\n+new\n*** Delete File: remove.txt\n"
                      "*** Update File: move.txt\n*** Move to: moved.txt\n"
                      "*** Update File: last.txt\n@@\n-old\n+new\n", "base_hash_mismatch", {"last.txt": revision})
        self.assertFalse((self.cwd / "nested").exists())

    def test_commit_failure_restores_original_bytes_after_create_delete_and_rename(self):
        original = {"remove.txt": b"\xef\xbb\xbfremove\r\n", "move.txt": b"move", "last.txt": b"old\r\n"}
        for name, data in original.items():
            self.put(name, data)
        atomic_write = self.service._atomic_write
        def fail_last_once(target, data):
            if target.name == "last.txt" and data == b"new\r\n":
                raise ProjectWorkspaceError("write_failed")
            return atomic_write(target, data)
        with patch.object(self.service, "_atomic_write", side_effect=fail_last_once):
            result = self.execute("*** Add File: nested/new.txt\n+new\n*** Delete File: remove.txt\n"
                                  "*** Update File: move.txt\n*** Move to: moved.txt\n"
                                  "*** Update File: last.txt\n@@\n-old\n+new\n")
        self.assertEqual(result.stream_events[0]["reason"], "write_failed")
        self.assertEqual({p.relative_to(self.cwd).as_posix(): p.read_bytes() for p in self.cwd.rglob("*") if p.is_file()}, original)
        self.assertFalse((self.cwd / "nested").exists())

    def test_failed_rollback_preserves_original_reason_and_failed_paths(self):
        self.put("remove.txt", b"remove\n")
        self.put("last.txt", b"old\n")
        with patch.object(self.service, "_atomic_write", side_effect=ProjectWorkspaceError("write_failed")):
            result = self.execute("*** Delete File: remove.txt\n*** Update File: last.txt\n@@\n-old\n+new\n")
        facts = result.state_updates["project_workspace"]
        self.assertEqual(facts["reason"], "rollback_failed")
        self.assertEqual(facts["original_reason"], "write_failed")
        self.assertEqual(facts["failed_paths"], ["remove.txt"])
        self.assertIn("检查", result.followup_context)
        self.assertEqual((self.cwd / "last.txt").read_bytes(), b"old\n")

    def test_direct_operation_root_uses_same_guard_and_eof_rules(self):
        target = self.put("source.txt", b"tail")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        result = self.service.patch(scope=None, operation_root=self.cwd,
            patch_text="*** Begin Patch\n*** Update File: source.txt\n@@\n tail\n+next\n*** End Patch\n",
            expected_files={"./source.txt": digest})
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(target.read_bytes(), b"tail\nnext")

    def test_long_hunk_late_divergence_reports_first_mismatch_bounded_window_and_suggested_read(self):
        source_lines = [f"line_{idx:02d} = {idx}" for idx in range(1, 31)]
        self.put("long.py", ("\n".join(source_lines) + "\n").encode("utf-8"))
        hunk_lines = [f" line_{idx:02d} = {idx}" for idx in range(1, 21)]
        hunk_lines[18] = "-line_19 = 999"
        hunk_lines.insert(19, "+line_19 = 1000")
        facts = self.rejected(
            "*** Update File: long.py\n@@\n" + "\n".join(hunk_lines) + "\n",
            "hunk_not_applicable",
        )
        self.assertEqual(facts["path"], "long.py")
        self.assertEqual(facts["first_mismatch"]["kind"], "replace")
        self.assertEqual(facts["first_mismatch"]["expected_line"], 19)
        self.assertEqual(facts["first_mismatch"]["actual_line"], 19)
        self.assertEqual(facts["first_mismatch"]["expected_text"], "line_19 = 999")
        self.assertEqual(facts["first_mismatch"]["actual_text"], "line_19 = 19")
        self.assertTrue(facts["expected_context_truncated"])
        self.assertLessEqual(len(facts["expected_context"]), 12)
        self.assertGreater(facts["expected_context_start_line"], 1)
        self.assertIn("line_19 = 999", facts["expected_context"])
        region = facts["similar_regions"][0]
        self.assertLessEqual(len(region["context"]), 12)
        self.assertEqual(region["alignment_start_line"], 1)
        self.assertTrue(any(row["line"] == 19 and row["text"] == "line_19 = 19" for row in region["context"]))
        suggested = facts["suggested_read"]
        self.assertEqual(suggested["action"], "read")
        self.assertEqual(suggested["path"], "long.py")
        self.assertLessEqual(suggested["start_line"], 19)
        self.assertGreaterEqual(suggested["start_line"] + suggested["line_count"] - 1, 19)
        readback = self.reader.execute(call=suggested, context=self.context)
        self.assertEqual(readback.stream_events[0]["status"], "succeeded")
        self.assertIn("19 | line_19 = 19", readback.followup_context)

    def test_search_start_aware_candidate_ranking_and_distinctive_fallback(self):
        lines = [
            "def first_fn():",
            "    return",
            "    pass",
            "    unique_early_alpha = 1",
            "    end_marker()",
            "",
            "def target_fn():",
            "    return",
            "    pass",
            "    unique_target_omega = 200",
            "    end_marker()",
        ]
        self.put("ranked.py", ("\n".join(lines) + "\n").encode("utf-8"))
        facts = self.rejected(
            "*** Update File: ranked.py\n"
            "@@\n"
            " def first_fn():\n"
            "     return\n"
            "-    pass\n"
            "+    pass\n"
            "@@\n"
            "     return\n"
            "     pass\n"
            "-    unique_target_omega = 999\n"
            "+    unique_target_omega = 201\n",
            "hunk_not_applicable",
        )
        self.assertGreater(facts["search_start_line"], 1)
        self.assertFalse(facts["similar_regions"][0]["before_search_start"])
        self.assertGreaterEqual(facts["similar_regions"][0]["start_line"], facts["search_start_line"])
        self.assertTrue(
            any(row["line"] == 10 and "unique_target_omega = 200" in row["text"] for row in facts["similar_regions"][0]["context"])
        )
        self.assertEqual(facts["first_mismatch"]["actual_line"], 10)

    def test_distinctive_single_line_fallback_and_multi_occurrence_indexing(self):
        lines = [
            "    {",
            "        repeated_guard_token();",
            "    }",
            "def anchor():",
            "    {",
            "        repeated_guard_token();",
            "    }",
            "    distinctive_configuration_payload_alpha_beta_gamma = 42",
        ]
        self.put("dup.py", ("\n".join(lines) + "\n").encode("utf-8"))
        facts = self.rejected(
            "*** Update File: dup.py\n"
            "@@ def anchor():\n"
            "     {\n"
            "-        distinctive_configuration_payload_alpha_beta_gamma = 99\n"
            "+        distinctive_configuration_payload_alpha_beta_gamma = 43\n",
            "hunk_not_applicable",
        )
        self.assertEqual(facts["search_start_line"], 5)
        self.assertFalse(facts["similar_regions"][0]["before_search_start"])
        self.assertTrue(
            any(row["line"] == 8 and "42" in row["text"] for row in facts["similar_regions"][0]["context"])
        )

    def test_long_line_diff_centered_preview_and_substring_tail_preview(self):
        prefix = "x" * 210
        actual_line = prefix + "_ACTUAL_TAIL_VALUE_999"
        expected_line = prefix + "_EXPECTED_TAIL_VALUE_111"
        frag_line = ("y" * 210) + "_NEEDLE_FRAGMENT_END"
        self.put("wide.txt", (actual_line + "\n" + frag_line + "\n").encode("utf-8"))
        facts = self.rejected(
            "*** Update File: wide.txt\n"
            "@@\n"
            f"-{expected_line}\n"
            "+replacement\n"
            " _NEEDLE_FRAGMENT_END\n",
            "hunk_not_applicable",
        )
        mismatch = facts["first_mismatch"]
        self.assertEqual(mismatch["kind"], "replace")
        self.assertTrue(mismatch["preview_truncated"])
        self.assertGreater(mismatch["preview_start_column"], 1)
        self.assertIn("_EXPECTED_TAIL_VALUE_111", mismatch["expected_text"])
        self.assertIn("_ACTUAL_TAIL_VALUE_999", mismatch["actual_text"])
        self.assertLessEqual(len(mismatch["expected_text"]), 160)
        self.assertLessEqual(len(mismatch["actual_text"]), 160)
        candidates = facts["substring_candidates"]
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["line"], 2)
        self.assertTrue(candidates[0]["preview_truncated"])
        self.assertGreater(candidates[0]["preview_start_column"], 1)
        self.assertIn("_NEEDLE_FRAGMENT_END", candidates[0]["text"])
        self.assertLessEqual(len(candidates[0]["text"]), 160)

    def test_unicode_diagnostic_payload_stays_within_tool_max_result_bytes(self):
        unit_line = "🌸" * 220
        source_lines = [f"{idx:02d}_{unit_line}_END_{idx:02d}" for idx in range(1, 30)]
        self.put("emoji.txt", ("\n".join(source_lines) + "\n").encode("utf-8"))
        hunk_lines = [f" {idx:02d}_{unit_line}_END_{idx:02d}" for idx in range(1, 21)]
        hunk_lines[18] = f"-19_{unit_line}_DIFF_EXPECTED"
        hunk_lines.insert(19, "+replacement")
        result = self.execute(
            "*** Update File: emoji.txt\n@@\n" + "\n".join(hunk_lines) + "\n",
        )
        self.assertEqual(result.stream_events[0]["reason"], "hunk_not_applicable")
        encoded = result.followup_context.encode("utf-8")
        self.assertLessEqual(len(encoded), self.handler.tool_spec().max_result_bytes)

    def test_remaining_hunks_and_files_unchecked_reported_on_preflight_failure(self):
        self.put("a.txt", b"one\ntwo\n")
        self.put("b.txt", b"three\n")
        self.put("c.txt", b"four\n")
        facts = self.rejected(
            "*** Update File: a.txt\n"
            "@@\n-missing_first\n+x\n"
            "@@\n-two\n+2\n"
            "*** Update File: b.txt\n"
            "@@\n-three\n+3\n"
            "*** Update File: c.txt\n"
            "@@\n-four\n+4\n",
            "hunk_not_applicable",
        )
        self.assertEqual(facts["path"], "a.txt")
        self.assertEqual(facts["hunk"], 1)
        self.assertEqual(facts["remaining_hunks_unchecked"], 1)
        self.assertEqual(facts["remaining_files_unchecked"], 2)
        self.assertIn("later_hunks_or_files_were_not_checked", facts["recommended_action"])

        anchor_facts = self.rejected(
            "*** Update File: a.txt\n"
            "@@ missing_anchor\n-one\n+1\n"
            "@@\n-two\n+2\n",
            "hunk_not_applicable",
        )
        self.assertEqual(anchor_facts["mismatch"], "anchor_not_found")
        self.assertEqual(anchor_facts["remaining_hunks_unchecked"], 1)
        self.assertNotIn("remaining_files_unchecked", anchor_facts)

    def test_base_hash_mismatch_includes_conflicting_path_suggested_read_and_no_fake_revision(self):
        from companion_v01.tools.handlers.project_workspace import WorkspaceWriteToolHandler

        write_handler = WorkspaceWriteToolHandler(service=self.service)
        write_handler.reference_store = self.handler.reference_store

        first = self.put("first.txt", b"first\n")
        second = self.put("second.txt", b"second\n")
        rev_first = self.revision("first.txt")
        rev_second = self.revision("second.txt")
        second.write_bytes(b"second_changed\n")
        expected_actual = hashlib.sha256(b"second_changed\n").hexdigest()

        write_call = write_handler.normalize_call({
            "type": "write_file",
            "path": "second.txt",
            "content": "overwrite\n",
            "expected_revision": rev_second,
        })
        write_result = write_handler.execute(call=write_call, context=self.context)
        write_facts = write_result.state_updates["project_workspace"]
        self.assertEqual(write_facts["reason"], "base_hash_mismatch")
        self.assertEqual(write_facts["path"], "second.txt")
        self.assertEqual(write_facts["actual_sha256"], expected_actual)
        self.assertEqual(write_facts["suggested_read"]["action"], "read")
        self.assertEqual(write_facts["suggested_read"]["path"], "second.txt")
        self.assertTrue(write_facts["suggested_read"].get("workspace_id"))
        self.assertNotIn("cwd", write_facts["suggested_read"])
        self.assertNotIn("revision", write_facts)

        patch_facts = self.rejected(
            "*** Update File: first.txt\n@@\n-first\n+1st\n"
            "*** Update File: second.txt\n@@\n-second\n+2nd\n",
            "base_hash_mismatch",
            {"first.txt": rev_first, "second.txt": rev_second},
        )
        self.assertEqual(patch_facts["path"], "second.txt")
        self.assertEqual(patch_facts["actual_sha256"], expected_actual)
        self.assertEqual(patch_facts["suggested_read"], write_facts["suggested_read"])
        self.assertNotIn("revision", patch_facts)

        readback = self.reader.execute(call=patch_facts["suggested_read"], context=self.context)
        self.assertEqual(readback.stream_events[0]["status"], "succeeded")
        self.assertIn("second_changed", readback.followup_context)

        source = self.put("old_name.txt", b"old_content\n")
        stale_digest = hashlib.sha256(b"stale_content\n").hexdigest()
        with self.assertRaises(ProjectWorkspaceError) as raised:
            self.service.patch(
                scope=None,
                operation_root=self.cwd,
                patch_text="*** Begin Patch\n*** Update File: old_name.txt\n*** Move to: new_name.txt\n*** End Patch\n",
                expected_files={"new_name.txt": stale_digest},
            )
        self.assertEqual(raised.exception.reason, "base_hash_mismatch")
        self.assertEqual(raised.exception.details["path"], "old_name.txt")
        self.assertEqual(raised.exception.details["guard_path"], "new_name.txt")
        self.assertEqual(
            raised.exception.details["suggested_read"],
            {"action": "read", "path": "old_name.txt", "cwd": str(self.cwd)},
        )
        self.assertNotIn("revision", raised.exception.details)

    def test_suggested_read_pins_explicit_cwd_instead_of_default_selected_project(self):
        from types import SimpleNamespace

        self.put("shared.txt", b"default_project_content\n")
        other_root = self.root / "execution" / "other_project"
        other_root.mkdir(parents=True, exist_ok=True)
        other_file = other_root / "shared.txt"
        other_file.write_bytes(b"explicit_cwd_actual_content\n")
        provider = SimpleNamespace(resolve_workdir=lambda value: Path(value).resolve())
        local_reader = ProjectInspectToolHandler(service=self.service, execution_provider=provider)
        local_patch = WorkspacePatchToolHandler(service=self.service, execution_provider=provider)
        for h in (local_reader, local_patch):
            h.reference_store = self.handler.reference_store

        other_read = local_reader.execute(
            call={"action": "read", "path": "shared.txt", "cwd": str(other_root)},
            context=self.context,
        )
        other_rev = re.search(r"revision：(rev\d+)", other_read.followup_context)[1]
        other_file.write_bytes(b"explicit_cwd_updated_content\n")

        mismatch_call = local_patch.normalize_call({
            "type": "apply_patch",
            "cwd": str(other_root),
            "patch": "*** Begin Patch\n*** Update File: shared.txt\n@@\n-wrong_context\n+new\n*** End Patch\n",
        })
        mismatch_result = local_patch.execute(call=mismatch_call, context=self.context)
        mismatch_facts = mismatch_result.state_updates["project_workspace"]
        self.assertEqual(mismatch_facts["reason"], "hunk_not_applicable")
        self.assertEqual(mismatch_facts["suggested_read"]["cwd"], str(other_root))
        self.assertNotIn("workspace_id", mismatch_facts["suggested_read"])
        readback_mismatch = local_reader.execute(call=mismatch_facts["suggested_read"], context=self.context)
        self.assertIn("explicit_cwd_updated_content", readback_mismatch.followup_context)
        self.assertNotIn("default_project_content", readback_mismatch.followup_context)

        stale_call = local_patch.normalize_call({
            "type": "apply_patch",
            "cwd": str(other_root),
            "patch": "*** Begin Patch\n*** Update File: shared.txt\n@@\n-explicit_cwd_updated_content\n+new\n*** End Patch\n",
            "expected_files": {"shared.txt": other_rev},
        })
        stale_result = local_patch.execute(call=stale_call, context=self.context)
        stale_facts = stale_result.state_updates["project_workspace"]
        self.assertEqual(stale_facts["reason"], "base_hash_mismatch")
        self.assertEqual(stale_facts["suggested_read"], {"action": "read", "path": "shared.txt", "cwd": str(other_root)})
        readback_stale = local_reader.execute(call=stale_facts["suggested_read"], context=self.context)
        self.assertIn("explicit_cwd_updated_content", readback_stale.followup_context)
        self.assertNotIn("default_project_content", readback_stale.followup_context)


if __name__ == "__main__":
    unittest.main()
