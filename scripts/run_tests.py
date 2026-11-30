"""Run selected unittest targets with live output, phase diagnostics and a deadline."""
from __future__ import annotations

import argparse
import faulthandler
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class Progress:
    def __init__(self, interval: float, slow_seconds: float):
        self.interval = interval
        self.slow_seconds = slow_seconds
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.phase = "starting"
        self.started = time.monotonic()
        self.diagnosed = False
        self.thread = threading.Thread(target=self.report, daemon=True)

    def enter(self, phase: str):
        with self.lock:
            self.phase, self.started, self.diagnosed = phase, time.monotonic(), False
        print(f"[phase] {phase}", flush=True)

    def report(self):
        while not self.done.wait(self.interval):
            with self.lock:
                elapsed = time.monotonic() - self.started
                line = f"[heartbeat] {self.phase}; phase_elapsed={elapsed:.1f}s"
                diagnose = elapsed >= self.slow_seconds and not self.diagnosed
                self.diagnosed |= diagnose
            print(line, file=sys.__stderr__, flush=True)
            if diagnose:
                print("[diagnostic] Current Python thread stacks (elapsed threshold; not a hang verdict):",
                      file=sys.__stderr__, flush=True)
                faulthandler.dump_traceback(file=sys.__stderr__, all_threads=True)


def worker(target: str, interval: float, slow_seconds: float) -> int:
    # -I excludes inherited PYTHONPATH; add only the repository being tested.
    sys.path.insert(0, str(ROOT))
    progress = Progress(interval, slow_seconds)
    progress.thread.start()

    class Result(unittest.TextTestResult):
        def startTest(self, test):
            super().startTest(test)
            self.test_started = time.monotonic()
            progress.enter("test " + test.id())

        def stopTest(self, test):
            print(f"[test end] {test.id()}; elapsed={time.monotonic() - self.test_started:.2f}s", flush=True)
            super().stopTest(test)
            progress.enter("fixtures / next test in " + target)

    try:
        progress.enter("load " + target)
        suite = unittest.defaultTestLoader.loadTestsFromName(target)
        progress.enter("fixtures / run " + target)
        result = unittest.TextTestRunner(verbosity=0, stream=sys.__stderr__, resultclass=Result).run(suite)
        return 0 if result.wasSuccessful() else 1
    finally:
        progress.done.set()
        progress.thread.join(timeout=2)


def stop_process_tree(process: subprocess.Popen):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=15)


def run_target(target: str, args, log) -> int:
    started = time.monotonic()

    def write(data: bytes):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        if log is not None:
            log.write(data)
            log.flush()

    write(f"[module] START {target}; deadline={args.timeout:g}s\n".encode())
    with tempfile.TemporaryDirectory(prefix="akane-tests-") as temporary:
        root = Path(temporary)
        env_file = root / "empty.env"
        env_file.write_text("", encoding="utf-8")
        env = {key: value for key, value in os.environ.items()
               if not key.upper().endswith(("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD"))}
        env.update(AKANE_ENV_FILE=str(env_file), AKANE_DATA_ROOT=str(root / "data"),
                   AKANE_INSTANCE_ID="local-default", PYTHONUNBUFFERED="1", PYTHONUTF8="1")
        command = [sys.executable, "-I", "-u", "-B", "-X", "utf8", str(Path(__file__).resolve()),
                   "--worker", "--heartbeat", str(args.heartbeat), "--slow-seconds", str(args.slow_seconds), target]
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                                   start_new_session=os.name != "nt")
        read_errors = []

        def stream():
            try:
                while data := process.stdout.read1(8192):
                    write(data)
            except Exception as error:
                read_errors.append(error)

        reader = threading.Thread(target=stream, daemon=True)
        reader.start()
        deadline = time.monotonic() + args.timeout
        try:
            while True:
                try:
                    code = process.wait(timeout=min(.25, max(.001, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if read_errors:
                        stop_process_tree(process)
                        code = 1
                        break
                    if time.monotonic() >= deadline:
                        raise
        except subprocess.TimeoutExpired:
            stop_process_tree(process)
            code = 124
            write(f"[deadline] {target} exceeded {args.timeout:g}s; stopped its process tree\n".encode())
        except KeyboardInterrupt:
            stop_process_tree(process)
            code = 130
        finally:
            reader.join(timeout=5)
            if reader.is_alive():
                # A descendant still owns the output pipe; don't report a clean run.
                write(b"[error] output pipe still open after worker exit\n")
            if not reader.is_alive():
                process.stdout.close()
        if read_errors:
            print(f"[error] test output capture failed: {read_errors[0]}", file=sys.stderr, flush=True)
        if read_errors or reader.is_alive():
            code = code or 1
        write(f"[module] END {target}; exit={code}; elapsed={time.monotonic() - started:.2f}s\n".encode())
        return code


def positive_seconds(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", nargs="+", help="unittest dotted modules, classes or test methods")
    parser.add_argument("--timeout", type=positive_seconds, default=600, help="deadline per target in seconds (default: 600)")
    parser.add_argument("--heartbeat", type=positive_seconds, default=15, help="phase heartbeat interval (default: 15)")
    parser.add_argument("--slow-seconds", type=positive_seconds, default=60, help="one thread dump per slow phase (default: 60)")
    parser.add_argument("--log", type=Path, help="tee live output into this UTF-8 log file")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return worker(args.targets[0], args.heartbeat, args.slow_seconds)
    log = args.log.open("wb") if args.log else None
    code = 0
    try:
        for target in args.targets:
            result = run_target(target, args, log)
            code = code or result
            if result == 130:
                break
        return code
    finally:
        if log is not None:
            log.close()


if __name__ == "__main__":
    raise SystemExit(main())
