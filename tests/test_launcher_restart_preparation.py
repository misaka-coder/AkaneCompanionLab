"""Exercise the launcher against the real restart-preparation HTTP contract."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 is required")
class LauncherRestartPreparationTests(unittest.TestCase):
    def call_preparation(self, responses, *, authenticated=True, shell=None, force=False):
        received = []
        token = "fixture-restart-token-must-stay-private"

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append({"path": self.path, "authorization": self.headers.get("Authorization")})
                status, payload = responses[min(len(received) - 1, len(responses) - 1)]
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        helper = str(ROOT / "scripts" / "akane_instance_launcher.ps1").replace("'", "''")
        force_argument = " -Force" if force else ""
        command = (
            "$ErrorActionPreference = 'Stop'; "
            f". '{helper}'; "
            f"Wait-AkaneBackendRestartReady -Port {server.server_port} -ProcessId 12345{force_argument}; "
            "Write-Output 'ready-to-replace'"
        )
        environment = {**os.environ}
        environment.pop("AKANE_ADMIN_TOKEN", None)
        if authenticated:
            environment["AKANE_ADMIN_TOKEN"] = token
        try:
            completed = subprocess.run(
                [shell or shutil.which("pwsh"), "-NoProfile", "-Command", command],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        self.assertNotIn(token, completed.stdout + completed.stderr)
        return completed, received

    def test_busy_conversation_is_waited_for_without_forcing_a_restart(self):
        ready = {"ok": True, "status": "ready", "reason": "", "processId": 12345}
        busy = {**ready, "ok": False, "status": "busy", "reason": "conversation_in_progress"}
        completed, received = self.call_preparation([(200, busy), (200, ready)])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(received), 2)
        self.assertTrue(all(request["path"] == "/control-center/backend-restart/prepare" for request in received))
        self.assertTrue(
            all(request["authorization"] == "Bearer fixture-restart-token-must-stay-private" for request in received)
        )
        self.assertIn("ready-to-replace", completed.stdout)
        self.assertIn("Waiting for current conversations", completed.stdout)

    @unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell is unavailable")
    def test_public_bat_windows_powershell_supports_wait_and_preparation(self):
        completed, received = self.call_preparation(
            [
                (200, {"ok": False, "status": "busy", "reason": "conversation_in_progress", "processId": 12345}),
                (200, {"ok": True, "status": "ready", "reason": "", "processId": 12345}),
            ],
            shell=shutil.which("powershell"),
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(received), 2)
        self.assertIn("ready-to-replace", completed.stdout)

    @unittest.skipUnless(os.name == "nt", "Windows process handles are required")
    def test_stopped_process_with_a_retained_handle_does_not_block_restart(self):
        with tempfile.TemporaryDirectory(prefix="akane restart process ") as temporary:
            executable = Path(temporary) / "akane_restart_fixture.exe"
            shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "ping.exe", executable)
            process = subprocess.Popen(
                [str(executable), "-t", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            launcher = str(ROOT / "start_akane_next.ps1").replace("'", "''")
            target = str(executable).replace("'", "''")
            command = (
                "$ErrorActionPreference = 'Stop'; "
                f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{launcher}', [ref]$null, [ref]$null); "
                "$function = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Stop-AkaneDesktopProcesses' }, $true); "
                ". ([scriptblock]::Create($function.Extent.Text)); "
                f"Stop-AkaneDesktopProcesses -ExePath '{target}'; Write-Output 'stopped'"
            )
            try:
                completed = subprocess.run(
                    [shutil.which("powershell"), "-NoProfile", "-Command", command],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
                self.assertIn("stopped", completed.stdout)
                self.assertNotEqual(process.wait(timeout=5), 0)
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)

    def test_failed_drain_is_a_failure_without_a_force_stop_fallback(self):
        completed, received = self.call_preparation(
            [
                (
                    200,
                    {
                        "ok": False,
                        "status": "failed",
                        "reason": "backend_restart_drain_failed",
                        "detail": [{"botId": "local", "engine": "degraded", "failures": ["background_tasks_timeout"]}],
                        "processId": 12345,
                    },
                )
            ]
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(len(received), 1)
        self.assertIn("backend_restart_drain_failed", completed.stderr)
        self.assertIn("background_tasks_timeout", completed.stderr)
        self.assertIn("-ForceRestart", completed.stderr)
        self.assertNotIn("ready-to-replace", completed.stdout)

    def test_forced_restart_continues_after_a_failed_drain(self):
        completed, received = self.call_preparation(
            [
                (
                    200,
                    {
                        "ok": False,
                        "status": "failed",
                        "reason": "backend_restart_drain_failed",
                        "detail": [{"botId": "local", "engine": "degraded", "failures": ["memcore_close_deferred"]}],
                        "processId": 12345,
                    },
                )
            ],
            force=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(received), 1)
        self.assertIn("ready-to-replace", completed.stdout)
        self.assertIn("memcore_close_deferred", completed.stdout)

    def test_pending_writer_is_waited_for_instead_of_reported_as_failure(self):
        completed, received = self.call_preparation([
            (200, {'ok':False,'status':'preparing','reason':'writer_shutdown_in_progress','processId':12345,
                   'detail':[{'botId':'local','engine':'degraded','failures':['shutdown_in_progress'],'retryable':True}]}),
            (200, {'ok':True,'status':'ready','reason':'','processId':12345}),
        ])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(received), 2)
        self.assertIn('Waiting for backend writers', completed.stdout)
        self.assertNotIn('unflushed writes may be lost', completed.stdout)

    def test_explicit_force_can_replace_after_pending_drain(self):
        completed, received = self.call_preparation([
            (200, {'ok':False,'status':'preparing','reason':'writer_shutdown_in_progress','processId':12345,
                   'detail':[{'botId':'local','engine':'degraded','failures':['shutdown_in_progress'],'retryable':True}]}),
        ], force=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(received), 1)
        self.assertIn('unflushed writes may be lost', completed.stdout)

    @unittest.skipUnless(shutil.which('powershell'), 'Windows PowerShell is unavailable')
    def test_public_bat_shell_waits_for_pending_writer(self):
        completed, received = self.call_preparation([
            (200, {'ok':False,'status':'preparing','reason':'writer_shutdown_in_progress','processId':12345}),
            (200, {'ok':True,'status':'ready','reason':'','processId':12345}),
        ], shell=shutil.which('powershell'))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(len(received), 2)

    def test_changed_listener_process_is_not_approved_for_replacement(self):
        completed, received = self.call_preparation(
            [
                (
                    200,
                    {
                        "ok": True,
                        "status": "ready",
                        "reason": "",
                        "processId": 54321,
                    },
                )
            ]
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(len(received), 1)
        self.assertIn("backend_restart_process_changed", completed.stderr)

    def test_authentication_failure_is_not_treated_as_ready(self):
        completed, received = self.call_preparation(
            [(401, {"ok": False, "reason": "unauthorized"})], authenticated=False
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(len(received), 1)
        self.assertIsNone(received[0]["authorization"])
        self.assertNotIn("ready-to-replace", completed.stdout)


if __name__ == "__main__":
    unittest.main()
