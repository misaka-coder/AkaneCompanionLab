"""Windows Job Object helper for hard process-tree isolation and termination.

Non-Windows hosts degrade cleanly to an inactive handle with explicit status
metadata rather than pretending OS-level limits are active.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import subprocess
from typing import Any

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    _JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL

    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
else:
    ctypes = None
    _kernel32 = None


@dataclass(frozen=True)
class WindowsJobStatus:
    """Observable metadata describing whether a Windows Job Object is enforcing limits."""

    active: bool
    process_memory_limit_bytes: int | None = None
    active_process_limit: int | None = None
    kill_on_job_close: bool = False
    error: str | None = None


class WindowsJobHandle:
    """Owns a Windows Job Object handle attached to a single worker process."""

    def __init__(self, handle: Any, status: WindowsJobStatus) -> None:
        self._handle = handle
        self._status = status
        self._closed = False

    @property
    def status(self) -> WindowsJobStatus:
        return self._status

    @property
    def active(self) -> bool:
        return self._status.active and self._handle is not None and not self._closed

    @classmethod
    def create_and_assign(
        cls,
        pid: int,
        *,
        max_process_memory_bytes: int | None = None,
        max_active_processes: int | None = 1,
        kill_on_job_close: bool = True,
    ) -> "WindowsJobHandle":
        if os.name != "nt" or _kernel32 is None:
            return cls(
                None,
                WindowsJobStatus(
                    active=False,
                    error="non_windows_platform",
                ),
            )

        job_handle = _kernel32.CreateJobObjectW(None, None)
        if not job_handle:
            err = ctypes.get_last_error()
            return cls(
                None,
                WindowsJobStatus(
                    active=False,
                    error=f"CreateJobObjectW failed (winerror={err})",
                ),
            )

        proc_handle = None
        try:
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = 0
            if kill_on_job_close:
                flags |= _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if max_active_processes is not None and max_active_processes > 0:
                flags |= _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                info.BasicLimitInformation.ActiveProcessLimit = int(max_active_processes)
            if max_process_memory_bytes is not None and max_process_memory_bytes > 0:
                flags |= _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                info.ProcessMemoryLimit = int(max_process_memory_bytes)
            info.BasicLimitInformation.LimitFlags = flags

            if flags:
                ok = _kernel32.SetInformationJobObject(
                    job_handle,
                    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                )
                if not ok:
                    err = ctypes.get_last_error()
                    _kernel32.CloseHandle(job_handle)
                    return cls(
                        None,
                        WindowsJobStatus(
                            active=False,
                            error=f"SetInformationJobObject failed (winerror={err})",
                        ),
                    )

            proc_handle = _kernel32.OpenProcess(
                _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION,
                False,
                int(pid),
            )
            if not proc_handle:
                err = ctypes.get_last_error()
                _kernel32.CloseHandle(job_handle)
                return cls(
                    None,
                    WindowsJobStatus(
                        active=False,
                        error=f"OpenProcess failed (winerror={err})",
                    ),
                )

            ok = _kernel32.AssignProcessToJobObject(job_handle, proc_handle)
            if not ok:
                err = ctypes.get_last_error()
                _kernel32.CloseHandle(job_handle)
                return cls(
                    None,
                    WindowsJobStatus(
                        active=False,
                        error=f"AssignProcessToJobObject failed (winerror={err})",
                    ),
                )

            return cls(
                job_handle,
                WindowsJobStatus(
                    active=True,
                    process_memory_limit_bytes=max_process_memory_bytes,
                    active_process_limit=max_active_processes,
                    kill_on_job_close=kill_on_job_close,
                    error=None,
                ),
            )
        finally:
            if proc_handle:
                _kernel32.CloseHandle(proc_handle)

    def terminate(self, exit_code: int = 1) -> bool:
        if os.name != "nt" or _kernel32 is None or self._closed or not self._handle:
            return False
        return bool(_kernel32.TerminateJobObject(self._handle, int(exit_code)))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if os.name == "nt" and _kernel32 is not None and self._handle:
            _kernel32.CloseHandle(self._handle)
            self._handle = None


def windows_creationflags() -> int:
    """Return process creation flags appropriate for hidden isolated workers."""

    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
