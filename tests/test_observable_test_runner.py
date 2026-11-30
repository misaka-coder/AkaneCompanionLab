"""Real subprocess checks; the callable suites are only loaded by explicit target."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "run_tests.py"


def slow_case():
    def slow():
        print("fixture-live-output", flush=True)
        time.sleep(.8)
    return unittest.TestSuite([unittest.FunctionTestCase(slow)])


def failing_case():
    def fail():
        raise AssertionError("fixture deliberate failure")
    return unittest.TestSuite([unittest.FunctionTestCase(fail)])


def blocked_case():
    def blocked():
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        print("fixture-child=" + str(child.pid), flush=True)
        child.wait()
    return unittest.TestSuite([unittest.FunctionTestCase(blocked)])


class ObservableTestRunnerTests(unittest.TestCase):
    def command(self, target, *options):
        return [sys.executable, "-I", "-u", "-X", "utf8", str(RUNNER),
                "tests.test_observable_test_runner." + target, *options]

    def test_live_output_tee_heartbeat_and_slow_phase_diagnosis(self):
        with tempfile.TemporaryDirectory() as temporary:
            log = Path(temporary) / "run.log"
            process = subprocess.Popen(self.command("slow_case", "--heartbeat", ".1", "--slow-seconds", ".2", "--log", str(log)),
                                       cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                lines = []
                live_seen = False
                for line in process.stdout:
                    lines.append(line)
                    if "fixture-live-output" in line:
                        live_seen = True
                        self.assertIsNone(process.poll(), "live output must arrive before worker exit")
                self.assertEqual(process.wait(timeout=10), 0)
                text = "".join(lines)
                self.assertTrue(live_seen)
                self.assertIn("[heartbeat] test", text)
                self.assertIn("[diagnostic] Current Python thread stacks", text)
                self.assertIn("[test end]", text)
                self.assertEqual(log.read_text(encoding="utf-8"), text)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=10)
                process.stdout.close()

    def test_failure_exit_code_and_reason_are_preserved(self):
        result = subprocess.run(self.command("failing_case"), cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 1)
        self.assertIn("fixture deliberate failure", result.stdout)
        self.assertIn("exit=1", result.stdout)

    @unittest.skipUnless(os.name == "nt", "Windows process-tree check")
    def test_explicit_deadline_stops_worker_and_child(self):
        result = subprocess.run(self.command("blocked_case", "--timeout", "2", "--heartbeat", ".2"), cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", timeout=20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 124)
        child = int(next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("fixture-child=")))
        listing = subprocess.check_output(["tasklist", "/FI", f"PID eq {child}", "/FO", "CSV"],
                                          text=True, errors="replace", timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertNotIn(f'"{child}"', listing)
        finally:
            if f'"{child}"' in listing:
                subprocess.run(["taskkill", "/PID", str(child), "/T", "/F"], capture_output=True, timeout=10,
                               creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
