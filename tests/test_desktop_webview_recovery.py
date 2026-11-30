"""Opt-in Windows regression against a built EXE; never uses live Akane data.

AKANE_NATIVE_UI_EXE=<absolute release path> python -m unittest tests.test_desktop_webview_recovery
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import uuid


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


def wait_until(probe, *, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for isolated desktop recovery")


@unittest.skipUnless(os.name == "nt" and os.environ.get("AKANE_NATIVE_UI_EXE"),
                     "Set AKANE_NATIVE_UI_EXE to a built Windows desktop EXE")
class DesktopWebviewRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        self.kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        self.kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        self.kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user.WindowFromPoint.argtypes = [wintypes.POINT]
        self.user.WindowFromPoint.restype = wintypes.HWND
        self.window_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user.EnumWindows.argtypes = [self.window_callback, wintypes.LPARAM]

    def processes(self):
        snapshot = self.kernel.CreateToolhelp32Snapshot(2, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            rows = {}
            more = self.kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                rows[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
                more = self.kernel.Process32NextW(snapshot, ctypes.byref(entry))
            return rows
        finally:
            self.kernel.CloseHandle(snapshot)

    def visible_main_windows(self, pid):
        windows = []

        @self.window_callback
        def visit(hwnd, _):
            owner = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            title = ctypes.create_unicode_buffer(128)
            self.user.GetWindowTextW(hwnd, title, 128)
            if owner.value == pid and title.value == "Akane Desktop Pet Next" and self.user.IsWindowVisible(hwnd):
                windows.append(int(hwnd))
            return True

        self.user.EnumWindows(visit, 0)
        return windows

    def terminate(self, pid, expected_name):
        row = self.processes().get(pid)
        if row is None:
            return
        self.assertEqual(row[1].lower(), expected_name.lower(), "Refusing to terminate a reused PID")
        handle = self.kernel.OpenProcess(1, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.kernel.TerminateProcess(handle, 71):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.kernel.CloseHandle(handle)

    def browser_for(self, ui_pid):
        return next((pid for pid, (parent, name) in self.processes().items()
                     if parent == ui_pid and name.lower() == "msedgewebview2.exe"), None)

    @staticmethod
    def read_state(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def test_browser_exit_recovers_ui_and_repeated_renderer_crash_removes_blank_window(self):
        executable = Path(os.environ["AKANE_NATIVE_UI_EXE"]).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="akane-webview-recovery-", ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            instance = "guard-" + uuid.uuid4().hex[:12]
            # A refused local port exercises the real offline UI without
            # reaching any live backend, model, memory store or QQ connection.
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("AKANE_", "COMPANION_", "WEBVIEW2_"))}
            env.update({
                "AKANE_DATA_ROOT": str(root), "AKANE_INSTANCE_ID": instance,
                "AKANE_BOUND_BOT_ID": instance, "AKANE_BACKEND_URL": "http://127.0.0.1:9",
                "AKANE_DESKTOP_EXECUTOR_EXTERNAL": "1", "AKANE_DESKTOP_DEVICE_TOKEN": "",
                "WEBVIEW2_USER_DATA_FOLDER": str(root / "webview"),
            })
            owned_ui = set()
            marker = root / "run/desktop-ui-state.json"
            failure_path = root / "run/desktop-ui-failure.json"
            log_path = root / "native.log"
            with log_path.open("wb") as output:
                child = subprocess.Popen([str(executable)], env=env, cwd=executable.parent,
                                         stdin=subprocess.DEVNULL, stdout=output, stderr=output)
                owned_ui.add(child.pid)
                try:
                    def presentable(excluded=None):
                        state = self.read_state(marker)
                        pid = state.get("process_id")
                        if state.get("instance_id") != instance or not pid or pid == excluded:
                            return None
                        owned_ui.add(pid)
                        if state.get("status") in {"ready", "failed"} and self.visible_main_windows(pid):
                            return pid
                        return None

                    first_pid = wait_until(presentable)
                    rect = wintypes.RECT()
                    self.assertTrue(self.user.GetWindowRect(self.visible_main_windows(first_pid)[0], ctypes.byref(rect)))
                    point = wintypes.POINT((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
                    browser_pid = wait_until(lambda: self.browser_for(first_pid))
                    self.terminate(browser_pid, "msedgewebview2.exe")
                    first_failure = wait_until(lambda: self.read_state(failure_path))
                    self.assertEqual(first_failure["reason"], "browser_process_exited")
                    self.assertTrue(first_failure["auto_restart"], log_path.read_text(errors="replace"))
                    second_pid = wait_until(lambda: presentable(first_pid))
                    self.assertFalse(self.visible_main_windows(first_pid), "Old transparent host still intercepts clicks")
                    browser_pid = wait_until(lambda: self.browser_for(second_pid))
                    # The renderer is the browser child whose command line is
                    # explicitly --type=renderer. Query only this test browser.
                    command = (
                        f"Get-CimInstance Win32_Process -Filter 'ParentProcessId = {browser_pid}' | "
                        "Where-Object { $_.Name -eq 'msedgewebview2.exe' -and $_.CommandLine -match '--type=renderer' } | "
                        "Select-Object -First 1 -ExpandProperty ProcessId"
                    )
                    renderer = subprocess.check_output(["powershell", "-NoProfile", "-Command", command],
                                                       text=True, timeout=10).strip()
                    self.assertTrue(renderer, "Isolated UI renderer was not found")
                    self.terminate(int(renderer), "msedgewebview2.exe")
                    second_failure = wait_until(lambda: (
                        state if (state := self.read_state(failure_path)).get("process_id") == second_pid else None
                    ))
                    self.assertEqual(second_failure["reason"], "render_process_exited")
                    self.assertFalse(second_failure["auto_restart"], "Repeated failures must not restart indefinitely")
                    wait_until(lambda: second_pid not in self.processes())
                    self.assertFalse(self.visible_main_windows(second_pid))
                    time.sleep(1)
                    final_state = self.read_state(marker)
                    self.assertEqual(final_state["status"], "failed")
                    self.assertEqual(final_state["phase"], "webview_process_failed")
                    self.assertEqual(final_state["process_id"], second_pid)
                    self.assertFalse(any(self.browser_for(pid) for pid in owned_ui))
                    hit_owner = wintypes.DWORD()
                    self.user.GetWindowThreadProcessId(self.user.WindowFromPoint(point), ctypes.byref(hit_owner))
                    self.assertNotIn(hit_owner.value, owned_ui, "Native hit testing still selects an invisible host")
                except Exception as error:
                    raise AssertionError(
                        f"{error}\nUI state: {self.read_state(marker)}\n"
                        f"Failure state: {self.read_state(failure_path)}\n"
                        f"Native log:\n{log_path.read_text(errors='replace')}"
                    ) from error
                finally:
                    for pid in owned_ui:
                        browser = self.browser_for(pid)
                        self.terminate(pid, executable.name)
                        if browser:
                            self.terminate(browser, "msedgewebview2.exe")
                    child.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
