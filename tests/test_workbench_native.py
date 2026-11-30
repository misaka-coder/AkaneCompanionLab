"""Opt-in real WebView2 window lifecycle, using a unique disposable instance."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import uuid

from tests import test_desktop_webview_recovery as fixtures

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt" and os.environ.get("AKANE_NATIVE_UI_EXE"),
                     "Set AKANE_NATIVE_UI_EXE to the built Windows desktop EXE")
class WorkbenchNativeTests(unittest.TestCase):
    setUp = fixtures.DesktopWebviewRecoveryTests.setUp
    processes = fixtures.DesktopWebviewRecoveryTests.processes
    terminate = fixtures.DesktopWebviewRecoveryTests.terminate
    browser_for = fixtures.DesktopWebviewRecoveryTests.browser_for
    read_state = fixtures.DesktopWebviewRecoveryTests.read_state
    visible_main_windows = fixtures.DesktopWebviewRecoveryTests.visible_main_windows

    def workbench_windows(self, pid):
        found=[]
        @self.window_callback
        def visit(hwnd, _):
            owner=wintypes.DWORD()
            self.user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
            title=ctypes.create_unicode_buffer(256)
            self.user.GetWindowTextW(hwnd,title,256)
            if owner.value==pid and "Agent 工作台" in title.value and self.user.IsWindowVisible(hwnd):
                found.append(int(hwnd))
            return True
        self.user.EnumWindows(visit,0)
        return found

    def test_cold_open_duplicate_activation_close_and_reopen_keep_original_process(self):
        source=Path(os.environ["AKANE_NATIVE_UI_EXE"]).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="akane-workbench-native-",ignore_cleanup_errors=True) as temporary:
            root=Path(temporary)
            instance="workbench-"+uuid.uuid4().hex[:12]
            env={key:value for key,value in os.environ.items() if not key.startswith(("AKANE_","COMPANION_","WEBVIEW2_"))}
            helper=str(ROOT/"scripts/akane_data_root.ps1").replace("'","''")
            initialization=("$ErrorActionPreference='Stop'; "+f". '{helper}'; "
                f"Initialize-AkaneDataRoot -ProjectRoot '{str(ROOT).replace(chr(39),chr(39)*2)}' -InstanceId '{instance}' -DataRoot '{root}' | Out-Null")
            subprocess.run(["powershell","-NoProfile","-Command",initialization],check=True,env=env,capture_output=True,timeout=30)
            binary=root/"bin/akane_desktop_pet_next.exe"
            binary.parent.mkdir(exist_ok=True)
            shutil.copy2(source,binary)
            env.update({"AKANE_DATA_ROOT":str(root),"AKANE_INSTANCE_ID":instance,"AKANE_BOUND_BOT_ID":instance,
                "AKANE_BACKEND_URL":"http://127.0.0.1:9","AKANE_OPEN_WORKBENCH":"1",
                "AKANE_DESKTOP_EXECUTOR_EXTERNAL":"1","AKANE_DESKTOP_DEVICE_TOKEN":"",
                "WEBVIEW2_USER_DATA_FOLDER":str(root/"webview")})
            with (root/"native.log").open("wb") as output:
                process=subprocess.Popen([str(binary)],cwd=binary.parent,env=env,stdin=subprocess.DEVNULL,
                    stdout=output,stderr=output,creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    windows=fixtures.wait_until(lambda:self.workbench_windows(process.pid))
                    self.assertEqual(len(windows),1)
                    self.assertFalse(self.visible_main_windows(process.pid),"Direct workbench launch revealed the pet")
                    def activate():
                        # Use the real launcher entry. It must return after
                        # activation, without probing or restarting port 9.
                        result=subprocess.run(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-File",
                            str(ROOT/"start_akane_next.ps1"),"-OpenWorkbench","-InstanceId",instance,
                            "-DataRoot",str(root),"-BackendPort","9","-NoBuild"],
                            env=env,capture_output=True,text=True,timeout=20)
                        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                        self.assertIn("existing instance",result.stdout)
                    activate()
                    self.assertEqual(self.workbench_windows(process.pid),windows)
                    self.user.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
                    self.assertTrue(self.user.PostMessageW(windows[0],0x0010,0,0))
                    fixtures.wait_until(lambda:not self.workbench_windows(process.pid))
                    self.assertIsNone(process.poll(),"Closing the viewer killed its host")
                    activate()
                    reopened=fixtures.wait_until(lambda:self.workbench_windows(process.pid))
                    self.assertEqual(len(reopened),1)
                    self.assertFalse(self.visible_main_windows(process.pid))
                    stopped=subprocess.run(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-File",
                        str(ROOT/"start_akane_next.ps1"),"-Action","Stop","-SkipBackend","-InstanceId",instance,
                        "-DataRoot",str(root),"-BackendPort","9","-NoBuild"],
                        env=env,capture_output=True,text=True,timeout=25)
                    self.assertEqual(stopped.returncode,0,stopped.stdout+stopped.stderr)
                    process.wait(timeout=15)
                    self.assertFalse(self.workbench_windows(process.pid))
                finally:
                    if process.poll() is None:
                        subprocess.run(["taskkill","/PID",str(process.pid),"/T","/F"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=12)
                    process.wait(timeout=12)
