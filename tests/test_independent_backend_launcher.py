from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import urlopen

from scripts.launch_akane_backend import launch_backend


ROOT = Path(__file__).resolve().parents[1]
FAKE_BACKEND = '''import json, os, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'ok')
        if self.path == '/stop':
            threading.Thread(target=self.server.shutdown, daemon=True).start()
    def log_message(self, *_):
        pass
server = HTTPServer(('127.0.0.1', 0), Handler)
print(json.dumps({'pid': os.getpid(), 'port': server.server_port,
    'marker_present': os.getenv('AKANE_LAUNCH_TEST_MARKER') == 'fixture-only'}), flush=True)
print('stderr-ready', file=__import__('sys').stderr, flush=True)
server.serve_forever()
server.server_close()
'''
JOB_WORKER = '''import json, pathlib, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from scripts.launch_akane_backend import launch_backend
folder = pathlib.Path(sys.argv[2])
sys.executable = sys.argv[3]
while not (folder / 'go').exists():
    time.sleep(0.02)
with (folder / 'attached.out').open('ab') as out, (folder / 'attached.err').open('ab') as err:
    attached = subprocess.Popen([sys.executable, '-u', str(folder / 'launch_akane_memory_v01.py')],
        stdin=subprocess.DEVNULL, stdout=out, stderr=err)
detached = launch_backend(project_root=folder, stdout_log=folder / 'detached.out',
    stderr_log=folder / 'detached.err')
(folder / 'spawned').write_text(json.dumps({'attached': attached.pid, 'detached': detached.pid}))
while True:
    time.sleep(1)
'''


def read_ready(path: Path, timeout: float = 15) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            for line in reversed(path.read_text(encoding='utf-8').splitlines()):
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    return value
        time.sleep(0.03)
    raise AssertionError(f'Synthetic process did not report ready: {path.name}')


def stop_backend(report: dict | None) -> None:
    if report:
        try:
            with urlopen(f"http://127.0.0.1:{report['port']}/stop", timeout=2):
                pass
        except (URLError, OSError):
            pass
        if os.name == 'nt':
            import _winapi

            for process_id in {report['pid'], report.get('launcher_pid', report['pid'])}:
                try:
                    handle = _winapi.OpenProcess(0x100000, False, process_id)
                except OSError:
                    continue
                try:
                    _winapi.WaitForSingleObject(handle, 5000)
                finally:
                    _winapi.CloseHandle(handle)


class IndependentBackendLauncherTests(unittest.TestCase):
    def test_backend_keeps_running_after_launcher_exit_and_preserves_logs_and_environment(self):
        with tempfile.TemporaryDirectory(prefix='akane independent 后端 ') as temporary:
            folder = Path(temporary)
            (folder / 'launch_akane_memory_v01.py').write_text(FAKE_BACKEND, encoding='utf-8')
            output = folder / 'logs/stdout.log'
            errors = folder / 'logs/stderr.log'
            output.parent.mkdir()
            output.write_text('earlier-log\n', encoding='utf-8')
            report = None
            try:
                result = subprocess.run(
                    [sys.executable, '-B', str(ROOT / 'scripts/launch_akane_backend.py'),
                     '--project-root', str(folder), '--stdout-log', str(output), '--stderr-log', str(errors)],
                    env={**os.environ, 'AKANE_LAUNCH_TEST_MARKER': 'fixture-only'},
                    capture_output=True, text=True, timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                launched = json.loads(result.stdout)
                self.assertTrue(launched['independent'])
                report = read_ready(output)
                report['launcher_pid'] = launched['process_id']
                self.assertTrue(report['marker_present'])
                self.assertTrue(output.read_text(encoding='utf-8').startswith('earlier-log\n'))
                with urlopen(f"http://127.0.0.1:{report['port']}/health", timeout=2) as response:
                    self.assertEqual(response.read(), b'ok')
                self.assertIn('stderr-ready', errors.read_text(encoding='utf-8'))
                self.assertNotIn('fixture-only', result.stdout + result.stderr)
            finally:
                stop_backend(report)

    def test_launch_failure_does_not_fall_back_to_an_attached_process(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'launch_akane_memory_v01.py').touch()
            with patch('scripts.launch_akane_backend.subprocess.Popen', side_effect=PermissionError('denied')) as spawn:
                with self.assertRaises(PermissionError):
                    launch_backend(project_root=folder, stdout_log=folder / 'out', stderr_log=folder / 'err')
            self.assertEqual(spawn.call_count, 1)

    @unittest.skipUnless(os.name == 'nt', 'Windows job object lifecycle test')
    def test_backend_survives_kill_on_job_close_while_attached_control_dies(self):
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                        ('flags', wintypes.DWORD), ('minimum_working_set', ctypes.c_size_t),
                        ('maximum_working_set', ctypes.c_size_t), ('active_limit', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in ('read_ops', 'write_ops', 'other_ops',
                                                             'read_bytes', 'write_bytes', 'other_bytes')]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('basic', BasicLimits), ('io', IoCounters), ('process_memory', ctypes.c_size_t),
                        ('job_memory', ctypes.c_size_t), ('peak_process_memory', ctypes.c_size_t),
                        ('peak_job_memory', ctypes.c_size_t)]

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        kernel.IsProcessInJob.restype = wintypes.BOOL

        def belongs_to_job(process_id, job_handle):
            handle = kernel.OpenProcess(0x1000, False, process_id)
            self.assertTrue(handle, ctypes.get_last_error())
            try:
                belongs = wintypes.BOOL()
                self.assertTrue(kernel.IsProcessInJob(handle, job_handle, ctypes.byref(belongs)),
                                ctypes.get_last_error())
                return bool(belongs.value)
            finally:
                kernel.CloseHandle(handle)

        job = kernel.CreateJobObjectW(None, None)
        self.assertTrue(job, ctypes.get_last_error())
        worker = None
        report = None
        try:
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000 | 0x800  # KILL_ON_JOB_CLOSE | BREAKAWAY_OK
            self.assertTrue(kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)),
                            ctypes.get_last_error())
            with tempfile.TemporaryDirectory(prefix='akane-job-lifetime-') as temporary:
                folder = Path(temporary)
                (folder / 'launch_akane_memory_v01.py').write_text(FAKE_BACKEND, encoding='utf-8')
                runner = folder / 'worker.py'
                runner.write_text(JOB_WORKER, encoding='utf-8')
                with (folder / 'worker.err').open('ab') as errors:
                    # Start the interpreter itself so assignment cannot race a
                    # virtualenv redirector creating its interpreter child.
                    worker = subprocess.Popen([sys._base_executable, '-B', str(runner), str(ROOT), str(folder), sys.executable],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                        creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.DETACHED_PROCESS)
                self.assertTrue(kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(worker._handle))),
                                ctypes.get_last_error())
                (folder / 'go').touch()
                try:
                    spawned = read_ready(folder / 'spawned')
                    attached = read_ready(folder / 'attached.out')
                    report = read_ready(folder / 'detached.out')
                    report['launcher_pid'] = spawned['detached']
                    self.assertTrue(belongs_to_job(attached['pid'], job))
                    self.assertFalse(belongs_to_job(report['pid'], job))
                    self.assertTrue(kernel.CloseHandle(job))
                    job = None
                    worker.wait(timeout=10)
                    deadline = time.monotonic() + 5
                    while True:
                        try:
                            with urlopen(f"http://127.0.0.1:{attached['port']}/health", timeout=0.2):
                                pass
                        except (URLError, OSError):
                            break
                        self.assertLess(time.monotonic(), deadline, 'Attached control survived job cleanup')
                        time.sleep(0.05)
                    with urlopen(f"http://127.0.0.1:{report['port']}/health", timeout=2) as response:
                        self.assertEqual(response.read(), b'ok')
                finally:
                    stop_backend(report)
                    if (folder / 'attached.out').exists():
                        stop_backend(read_ready(folder / 'attached.out', timeout=1))
                    if job:
                        kernel.CloseHandle(job)
                        job = None
                    if worker.poll() is None:
                        worker.terminate()
                    worker.wait(timeout=10)
        finally:
            if job:
                kernel.CloseHandle(job)


if __name__ == '__main__':
    unittest.main()
