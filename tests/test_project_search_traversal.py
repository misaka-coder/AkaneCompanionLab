"""Search enumeration budgets, cancellation and real Windows junction graphs."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore


class ProjectSearchTraversalTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.service = ProjectWorkspaceService(store=MemoryStore(self.root / "data"), execution_workspace_root=self.root / "work")

    def search(self, **options):
        return self.service.inspect_search(scope=None, operation_root=self.source, query="needle", **options)

    @contextmanager
    def junctions(self, pairs):
        links = []
        try:
            for link, target in pairs:
                created = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                                         capture_output=True, timeout=10)
                if created.returncode:
                    self.skipTest("Windows directory junction creation unavailable")
                links.append(link)
            yield
        finally:
            # Never recursively clean a junction graph or remove its target.
            for link in reversed(links):
                link.rmdir()

    @contextmanager
    def backend(self, accelerated):
        if accelerated:
            if not shutil.which("rg"):
                self.skipTest("optional rg executable unavailable")
            yield
        else:
            with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value=None):
                yield

    @unittest.skipUnless(os.name == "nt", "requires real Windows junctions")
    def test_empty_single_and_double_self_junctions_finish_without_files(self):
        # A subprocess timeout makes a regression finite even if next(files)
        # again ignores the search deadline. subprocess.run kills/waits on timeout.
        script = '''
import json, sys, time
from pathlib import Path
from unittest.mock import patch
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
root = Path(sys.argv[1])
service = ProjectWorkspaceService(store=MemoryStore(root / "child-data"), execution_workspace_root=root / "child-work")
results = []
for mode in ("lines", "files", "count"):
    for backend in ("python", "available"):
        with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value=None) if backend == "python" else __import__("contextlib").nullcontext():
            start = time.monotonic()
            result = service.inspect_search(scope=None, operation_root=root / "source", query="needle", result_mode=mode)
            results.append([time.monotonic() - start, result])
print(json.dumps(results))
'''
        for count in (1, 2):
            with self.subTest(junctions=count), self.junctions([
                (self.source / f"loop{index}", self.source) for index in range(count)
            ]):
                result = subprocess.run([sys.executable, "-c", script, str(self.root)],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = json.loads(result.stdout)
                self.assertEqual(len(rows), 6)
                for elapsed, data in rows:
                    self.assertLess(elapsed, 2.0)
                    self.assertEqual(data["matches"], [])
                    self.assertEqual(data["visited_files"], 0)
                    self.assertEqual(data["skipped_directory_cycles"], count)
                    self.assertEqual(data["skipped_traversal_errors"], 0)
                    self.assertFalse(data["scan_complete"])
                self.assertEqual(rows[0][1]["fingerprint"], rows[1][1]["fingerprint"])

    @unittest.skipUnless(os.name == "nt", "requires real Windows junctions")
    def test_two_aliases_and_original_target_all_remain_searchable(self):
        target = self.source / "original"
        (target / "nested").mkdir(parents=True)
        (target / "nested" / "hit.py").write_text("needle\nneedle twice\n", encoding="utf-8")
        with self.junctions([(self.source / name, target) for name in ("alpha", "beta")]):
            for mode in ("lines", "files", "count"):
                results = []
                for accelerated in (False, True):
                    with self.subTest(mode=mode, accelerated=accelerated), self.backend(accelerated):
                        data = self.search(result_mode=mode)
                        self.assertTrue(data["scan_complete"])
                        self.assertEqual(data["skipped_directory_cycles"], 0)
                        self.assertEqual({row["path"] for row in data["matches"]},
                                         {name + "/nested/hit.py" for name in ("alpha", "beta", "original")})
                        results.append(data)
                self.assertEqual(results[0]["matches"], results[1]["matches"])
                self.assertEqual(results[0]["fingerprint"], results[1]["fingerprint"])

    @unittest.skipUnless(os.name == "nt", "requires real Windows junctions")
    def test_nonroot_cycle_does_not_hide_external_alias_or_sibling_files(self):
        external = self.root / "external"
        external.mkdir()
        (external / "hit.py").write_text("needle", encoding="utf-8")
        (self.source / "sibling.py").write_text("needle", encoding="utf-8")
        with self.junctions([(self.source / "alias", external), (external / "self", external)]):
            results = []
            for accelerated in (False, True):
                with self.backend(accelerated):
                    data = self.search()
                    self.assertEqual({row["path"] for row in data["matches"]}, {"alias/hit.py", "sibling.py"})
                    self.assertEqual(data["skipped_directory_cycles"], 1)
                    self.assertFalse(data["scan_complete"])
                    results.append(data)
            self.assertEqual(results[0]["fingerprint"], results[1]["fingerprint"])

    def test_empty_directory_enumeration_obeys_timeout_and_cancellation_and_closes_scandir(self):
        (self.source / "empty").mkdir()
        real_scandir = os.scandir
        for cancelled in (False, True):
            clock = [0.0]
            scans = []
            closed = []
            class SlowEntries:
                def __init__(inner, directory):
                    inner.entries = real_scandir(directory)
                    scans.append(directory)
                def __enter__(inner):
                    return inner
                def __exit__(inner, *args):
                    inner.entries.close()
                    closed.append(True)
                def __next__(inner):
                    clock[0] += 0.1
                    return next(inner.entries)
            with self.subTest(cancelled=cancelled), patch("companion_v01.project_workspaces.inspection.os.scandir", SlowEntries), patch("companion_v01.project_workspaces.inspection.time.monotonic", side_effect=lambda: clock[0]), patch("companion_v01.project_workspaces.inspection.PROJECT_INSPECT_SEARCH_TIMEOUT_SECONDS", 8 if cancelled else .15):
                with self.assertRaisesRegex(ProjectWorkspaceError, "search_cancelled" if cancelled else "search_timeout"):
                    self.search(cancel_requested=(lambda: clock[0] >= .15) if cancelled else None)
            self.assertEqual(len(closed), len(scans))
            self.assertLessEqual(len(scans), 2)

    def test_scandir_open_metadata_and_iteration_errors_report_incomplete_not_empty_success(self):
        denied = self.source / "denied"
        denied.mkdir()
        (self.source / "hit.py").write_text("needle", encoding="utf-8")
        original_scandir = os.scandir
        original_stat = Path.stat
        for operation in ("scandir", "stat", "iteration"):
            def fail_stat(path, *args, **kwargs):
                if path == denied:
                    raise PermissionError("denied directory")
                return original_stat(path, *args, **kwargs)
            class FailedEntries:
                def __enter__(inner):
                    return inner
                def __exit__(inner, *args):
                    return False
                def __next__(inner):
                    raise OSError("directory removed during enumeration")
            def fail_scan(path):
                if path == denied:
                    if operation == "iteration":
                        return FailedEntries()
                    raise PermissionError("denied directory")
                return original_scandir(path)
            for accelerated in (False, True):
                with self.subTest(operation=operation, accelerated=accelerated), self.backend(accelerated), patch.object(Path, "stat", fail_stat if operation == "stat" else original_stat), patch("companion_v01.project_workspaces.inspection.os.scandir", original_scandir if operation == "stat" else fail_scan):
                    result = self.search()
                self.assertEqual([row["path"] for row in result["matches"]], ["hit.py"])
                self.assertEqual(result["skipped_traversal_errors"], 1)
                self.assertFalse(result["scan_complete"])

    def test_cancel_callback_errors_during_enumeration_are_not_swallowed(self):
        clock = [0.0]
        closed = []
        class EmptyEntries:
            def __enter__(inner):
                return inner
            def __exit__(inner, *args):
                closed.append(True)
            def __next__(inner):
                clock[0] = 1.0
                raise StopIteration
        def cancellation():
            if clock[0]:
                raise OSError("cancel source unavailable")
            return False
        with patch("companion_v01.project_workspaces.inspection.os.scandir", return_value=EmptyEntries()), patch("companion_v01.project_workspaces.inspection.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(OSError, "cancel source unavailable"):
                self.search(cancel_requested=cancellation)
        self.assertEqual(closed, [True])

    def test_rg_running_cancellation_and_callback_failure_kill_process_and_remove_manifest(self):
        (self.source / "hit.py").write_text("needle", encoding="utf-8")
        for callback_failure in (False, True):
            clock = [0.0]
            process = Mock(returncode=None)
            process.poll.return_value = None
            manifests = []
            def communicate(*, timeout=None):
                if timeout is None:  # finally reaps the process
                    return b"", b""
                self.assertLessEqual(timeout, .05)
                clock[0] += .1
                raise subprocess.TimeoutExpired("rg", timeout)
            process.communicate.side_effect = communicate
            def start(command, **kwargs):
                manifests.append(Path(command[command.index("--ignore-file") + 1]))
                return process
            def cancellation():
                if callback_failure and clock[0]:
                    raise OSError("cancel source unavailable")
                return clock[0] > 0
            with self.subTest(callback_failure=callback_failure), patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value="rg"), patch("companion_v01.project_workspaces.search_candidates.subprocess.Popen", side_effect=start), patch("companion_v01.project_workspaces.inspection.time.monotonic", side_effect=lambda: clock[0]):
                expected = OSError if callback_failure else ProjectWorkspaceError
                with self.assertRaisesRegex(expected, "cancel source unavailable" if callback_failure else "search_cancelled"):
                    self.search(cancel_requested=cancellation)
            process.kill.assert_called_once()
            self.assertFalse(manifests[0].parent.exists())

    def test_running_candidate_process_is_reaped_on_cancellation(self):
        (self.source / "hit.py").write_text("needle", encoding="utf-8")
        real_popen = subprocess.Popen
        processes = []
        manifests = []
        def start(command, **kwargs):
            manifests.append(Path(command[command.index("--ignore-file") + 1]))
            # Exercise real OS process cleanup without depending on how quickly
            # a particular rg executable finishes this tiny corpus.
            process = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            processes.append(process)
            return process
        started = time.monotonic()
        try:
            with patch("companion_v01.project_workspaces.search_candidates.shutil.which", return_value="rg"), patch("companion_v01.project_workspaces.search_candidates.subprocess.Popen", side_effect=start):
                with self.assertRaisesRegex(ProjectWorkspaceError, "search_cancelled"):
                    self.search(cancel_requested=lambda: bool(processes))
            self.assertLess(time.monotonic() - started, 2.0)
            self.assertEqual(len(processes), 1)
            self.assertIsNotNone(processes[0].poll())
            self.assertFalse(manifests[0].parent.exists())
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                process.communicate()


if __name__ == "__main__":
    unittest.main()
