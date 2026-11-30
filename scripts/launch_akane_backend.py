"""Launch the configured backend independently of a terminal's process lifetime."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any


def launch_backend(*, project_root: Path, stdout_log: Path, stderr_log: Path) -> subprocess.Popen[bytes]:
    project_root = project_root.resolve(strict=True)
    entry = project_root / "launch_akane_memory_v01.py"
    if not entry.is_file():
        raise FileNotFoundError("backend_entry_not_found")
    stdout_log, stderr_log = stdout_log.resolve(), stderr_log.resolve()
    if stdout_log == stderr_log or entry in (stdout_log, stderr_log):
        raise ValueError("backend_log_paths_must_be_distinct")
    for path in (stdout_log, stderr_log):
        path.parent.mkdir(parents=True, exist_ok=True)
    options: dict[str, Any] = {}
    if os.name == "nt":
        # Hiding a window or assigning a new process group does not leave a
        # KILL_ON_JOB_CLOSE job. Do not retry attached if breakaway is denied.
        options["creationflags"] = (
            subprocess.CREATE_BREAKAWAY_FROM_JOB
            | subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        options["start_new_session"] = True
    with stdout_log.open("ab", buffering=0) as output, stderr_log.open("ab", buffering=0) as errors:
        process = subprocess.Popen(
            [sys.executable, "-u", str(entry)],
            cwd=project_root,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            close_fds=True,
            **options,
        )
    return process


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--stdout-log", required=True, type=Path)
    parser.add_argument("--stderr-log", required=True, type=Path)
    args = parser.parse_args()
    try:
        process = launch_backend(**vars(args))
    except (OSError, ValueError, RuntimeError) as error:
        # Never dump the inherited environment or a command containing credentials.
        print(f"independent_backend_launch_failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"process_id": process.pid, "independent": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
