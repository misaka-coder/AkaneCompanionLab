"""Real rg prefilter parity, bounded work, failures and process cleanup."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.project_workspaces.search_candidates import candidate_files
from companion_v01.store import MemoryStore


class ProjectSearchRgTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.service = ProjectWorkspaceService(store=MemoryStore(self.root / "data"), execution_workspace_root=self.root / "work")

    def write(self, name, value):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode("utf-8") if isinstance(value, str) else value)
        return path

    def search(self, **options):
        return self.service.inspect_search(scope=None, operation_root=self.source, query=options.pop("query", "needle"), **options)

    def parity(self, **options):
        if not shutil.which("rg"):
            self.skipTest("optional rg executable unavailable")
        actual = self.search(**options)
        self.assertEqual(actual["candidate_backend"], "rg")
        with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value=None):
            fallback = self.search(**options)
        for field in ("matches", "fingerprint", "scanned_files", "visited_files", "scanned_bytes", "skipped_binary", "skipped_too_large", "scan_complete"):
            self.assertEqual(actual[field], fallback[field], field)
        return actual

    def test_manifest_exact_paths_hidden_standard_pruning_and_gitignore(self):
        names = ["hello [x] !#你好/a[1].py", "[abc].py", "file!.py", "hash#x.py", "with space/s.py", "a{b,c}.py", "dir{a,b}/match.py", "src/app.py", "src/deep/app.py", ".hidden folder/a.py"]
        for name in names:
            self.write(name, "needle\n")
        self.write(".gitignore", "*.py\n")
        for directory in (".git", "node_modules", ".venv", "dist", "build", "__pycache__"):
            self.write(directory + "/skip.py", "needle\n")
        for hidden in (False, True):
            result = self.parity(include="*.py", include_hidden=hidden, result_mode="files")
            self.assertEqual({row["path"] for row in result["matches"]}, {name for name in names if hidden or not name.startswith(".")})
        for pattern in ("src/*.py", "src/**/*.py", "src\\**\\app.py", "**/app.py", "[[]abc].py"):
            self.parity(include=pattern)

    def test_unicode_columns_logical_lines_context_previews_and_result_modes(self):
        self.write("unicode.py", "before\n中文🌸needle\u2028needle\u0085needle\vneedle\fneedle\r\nlast\n")
        self.write("long.py", "head\n" + "p" * 1800 + "needle" + "q" * 1800 + "\nlast")
        for mode in ("lines", "files", "count"):
            result = self.parity(result_mode=mode, context_lines=2)
            if mode == "lines":
                unicode = [row for row in result["matches"] if row["path"] == "unicode.py"]
                self.assertEqual([row["line"] for row in unicode], [2, 3, 4, 5, 6])
                self.assertEqual(unicode[0]["column"], 4)
                long = next(row for row in result["matches"] if row["path"] == "long.py")
                self.assertEqual(long["column"], 1801)
                self.assertEqual(len(long["text"]), 800)
                self.assertIn("needle", long["text"])
                self.assertTrue(long["preview_truncated"])
        self.parity(query="中文🌸")
        self.parity(query="before\n中文")
        self.parity(query="not present")

    def test_binary_invalid_utf8_and_nonbinary_controls_are_classified_even_without_hits(self):
        for name, content in {"nul_file": b"\0needle", "invalid": b"needle\xff", "invalid-no-hit": b"absent\xff", "controls": b"\x01" * 50,
                              "allowed": b"\x01needle", "late-nul": b"a" * 4200 + b"\0needle", "valid-unicode": "无命中"}.items():
            self.write(name, content)
        result = self.parity()
        self.assertEqual(result["skipped_binary"], 4)
        self.assertEqual({row["path"] for row in result["matches"]}, {"allowed", "late-nul"})
        self.parity(query="absent")

    def test_ascii_nonmatches_are_never_opened_by_python(self):
        if not shutil.which("rg"):
            self.skipTest("optional rg executable unavailable")
        for index in range(40):
            self.write(f"d/file{index}.py", "ordinary ascii source\n" * 30)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("Python full-tree read")):
            result = self.search()
        self.assertEqual(result["candidate_backend"], "rg")
        self.assertEqual(result["scanned_files"], 40)
        self.assertEqual(result["matches"], [])

    @unittest.skipUnless(os.name == "nt", "requires a real Windows directory junction")
    def test_windows_junction_descendants_keep_python_reads_and_search_parity(self):
        if not shutil.which("rg"):
            self.skipTest("optional rg executable unavailable")
        target = self.root / "junction-target"
        (target / "nested").mkdir(parents=True)
        (target / "a.py").write_bytes(b"needle\n")
        (target / "nested" / "b.py").write_bytes(b"needle again\n")
        link = self.source / "linked"
        created = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                                 capture_output=True, timeout=10)
        if created.returncode:
            self.skipTest("Windows directory junction creation unavailable")
        # Unlink before TemporaryDirectory cleanup, never remove target via link.
        self.addCleanup(link.rmdir)
        self.write("ordinary.py", "no matching text\n")
        self.assertFalse(link.is_symlink())
        self.assertTrue(link.lstat().st_file_attributes & 0x400)
        for mode in ("lines", "files", "count"):
            with self.subTest(mode=mode):
                result = self.parity(include="*.py", result_mode=mode)
                self.assertTrue(result["scan_complete"])
                self.assertEqual({row["path"] for row in result["matches"]},
                                 {"linked/a.py", "linked/nested/b.py"})
        for key, limit in (("PROJECT_INSPECT_MAX_FILES", 1), ("PROJECT_INSPECT_MAX_SCAN_BYTES", 8)):
            with self.subTest(budget=key), patch("companion_v01.project_workspaces.inspection." + key, limit):
                self.assertFalse(self.parity(include="*.py")["scan_complete"])

    def test_directory_metadata_failure_keeps_python_reading(self):
        if not shutil.which("rg"):
            self.skipTest("optional rg executable unavailable")
        self.write("ordinary.py", "no matching text\n")
        self.write("uncertain/nested/hit.py", "needle\n")
        original = Path.lstat
        def uncertain_metadata(path, *args, **kwargs):
            if path == self.source / "uncertain":
                raise PermissionError("directory traversal metadata unavailable")
            return original(path, *args, **kwargs)
        with patch.object(Path, "lstat", uncertain_metadata):
            result = self.parity(include="*.py")
        self.assertEqual([row["path"] for row in result["matches"]], ["uncertain/nested/hit.py"])
        self.assertTrue(result["scan_complete"])

    def test_budgets_and_original_order_are_preserved(self):
        for name, text in (("z.py", "needle\n"), ("y.py", "\0" * 12), ("x.py", "needle\n"), ("w.py", "a" * 100), ("v.py", "needle\n")):
            self.write(name, text)
        cases = [dict(PROJECT_INSPECT_MAX_FILES=2), dict(PROJECT_INSPECT_MAX_SCAN_BYTES=14),
                 dict(PROJECT_INSPECT_MAX_TEXT_BYTES=20), dict(PROJECT_INSPECT_MAX_MATCHES=1)]
        for limits in cases:
            with self.subTest(limits=limits), ExitStack() as stack:
                for key, value in limits.items():
                    stack.enter_context(patch("companion_v01.project_workspaces.inspection." + key, value))
                result = self.parity()
                self.assertFalse(result["scan_complete"])

    def test_regex_and_ignorecase_keep_original_engine_and_errors(self):
        self.write("fold.py", "NEEDLE\nK\naab\n")
        result = self.search(case_sensitive=False)
        self.assertEqual(result["matches"][0]["line"], 1)
        self.assertEqual(result["candidate_backend"], "python")
        self.assertEqual(result["candidate_fallback_reason"], "regex_compatibility")
        self.assertEqual(self.search(query="k", case_sensitive=False)["matches"][0]["line"], 2)
        self.assertEqual(self.search(query="(?<=a+)b", regex=True)["matches"][0]["column"], 3)
        with self.assertRaisesRegex(ProjectWorkspaceError, "invalid_regex"):
            self.search(query="[", regex=True)

    def test_no_executable_and_launch_failure_use_explicit_working_fallback(self):
        self.write("a.py", "needle\n")
        with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value=None):
            missing = self.search()
        self.assertEqual(missing["candidate_fallback_reason"], "rg_unavailable")
        with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value="rg"), patch("companion_v01.project_workspaces.search_candidates.subprocess.Popen", side_effect=OSError("not executable")):
            failed = self.search()
        self.assertEqual(failed["candidate_fallback_reason"], "rg_launch_or_output_failed")
        self.assertEqual(failed["matches"], missing["matches"])
        self.assertEqual(failed["fingerprint"], missing["fingerprint"])

    def test_rg_failure_is_not_treated_as_no_match(self):
        self.write("a.py", "needle\n")
        process = Mock(returncode=2)
        process.communicate.return_value = (b"", b"bad invocation")
        process.poll.return_value = 2
        with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value="rg"), patch("companion_v01.project_workspaces.search_candidates.subprocess.Popen", return_value=process):
            result = self.search()
        self.assertEqual(result["candidate_backend"], "python")
        self.assertEqual(result["candidate_fallback_reason"], "rg_failed")
        self.assertEqual(result["candidate_exit_code"], 2)
        self.assertEqual(len(result["matches"]), 1)

    def test_timeout_and_cancellation_kill_process_and_remove_manifest(self):
        self.write("a.py", "needle")
        for failure in (subprocess.TimeoutExpired("rg", 0.01), KeyboardInterrupt()):
            process = Mock()
            process.communicate.side_effect = [failure, (b"", b"")]
            process.poll.return_value = None
            manifest = []
            def start(command, **kwargs):
                manifest.append(Path(command[command.index("--ignore-file") + 1]))
                return process
            error = ProjectWorkspaceError if isinstance(failure, subprocess.TimeoutExpired) else KeyboardInterrupt
            with self.subTest(failure=type(failure).__name__), patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value="rg"), patch("companion_v01.project_workspaces.search_candidates.subprocess.Popen", side_effect=start):
                with self.assertRaises(error):
                    self.search()
            process.kill.assert_called_once()
            self.assertFalse(manifest[0].parent.exists())

    def test_no_match_exit_one_is_success_and_list_read_do_not_need_rg(self):
        self.write("a.py", "ordinary")
        self.parity()
        with patch("companion_v01.project_workspaces.search_candidates.shutil.which", side_effect=AssertionError("not a search")):
            self.assertEqual(self.service.inspect_read(scope=None, operation_root=self.source, path="a.py")["lines"], ["ordinary"])
            self.assertEqual(len(self.service.inspect_list(scope=None, operation_root=self.source)["entries"]), 1)


    def test_unrepresentable_posix_names_take_explicit_fallback_before_launch(self):
        # Windows cannot create these names; exercise the candidate boundary
        # directly, without pretending to have run a POSIX filesystem check.
        for name in ("line\nname.py", "line\rname.py", "literal\\name.py"):
            path = Mock()
            path.stat.return_value.st_size = 8
            path.relative_to.return_value.as_posix.return_value = name
            diagnostics = {}
            with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value="rg"), patch("companion_v01.project_workspaces.search_candidates.subprocess.Popen", side_effect=AssertionError("unsafe manifest")):
                selected = list(candidate_files([path], root=self.source, query="needle", literal=True,
                    accepts=lambda item: True, max_files=10, max_text_bytes=100,
                    remaining_bytes=lambda: 100, deadline=time.monotonic() + 5, diagnostics=diagnostics))
            self.assertEqual(selected, [(path, 8, True)])
            self.assertEqual(diagnostics["candidate_fallback_reason"], "rg_path_unsupported")


if __name__ == "__main__":
    unittest.main()
