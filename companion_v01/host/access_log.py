"""Suppress noisy 200 OK workbench polling lines from uvicorn.access logs."""

from __future__ import annotations

import logging
import os
import re
from typing import Any

_POLLING_PATH_RE = re.compile(
    r"^(?:/api/bots/[^/]+)?/workbench/(?:events|state|questions|goal|sessions)$"
)
_COLLABORATION_POLLING_PATH_RE = re.compile(
    r"(?:/api/bots/[^/]+)?/workbench/collaboration/(?:rooms(?:/[^/]+/(?:messages|wakes))?|p2p/threads)"
)
_FALLBACK_ACCESS_RE = re.compile(r'"GET\s+([^"\s]+)\s+HTTP/[^"]+"\s+(\d{3})\b')
_FILTER_ATTR = "_akane_polling_access_filter"


def _strip_query(path: str) -> str:
    idx = path.find("?")
    return path[:idx] if idx >= 0 else path


def is_quiet_polling_access(method: str, full_path: str, status_code: Any) -> bool:
    """Return True only for successful GETs against high-frequency workbench polling routes."""
    if str(method or "").upper() != "GET":
        return False
    try:
        code = int(status_code)
    except (TypeError, ValueError):
        return False
    path = _strip_query(str(full_path or ""))
    if code == 200 and _COLLABORATION_POLLING_PATH_RE.fullmatch(path):
        return True
    return code in (200, 204, 304) and bool(_POLLING_PATH_RE.match(path))


class WorkbenchPollingAccessFilter(logging.Filter):
    """Drop routine 200 OK workbench polling access log records to prevent log bloat and sync I/O."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            if is_quiet_polling_access(str(args[1]), str(args[2]), args[4]):
                return False
            return True
        message = record.getMessage()
        match = _FALLBACK_ACCESS_RE.search(message)
        if match and is_quiet_polling_access("GET", match.group(1), match.group(2)):
            return False
        return True


def install_uvicorn_access_log_filter(logger_name: str = "uvicorn.access") -> bool:
    """Idempotently attach the polling access filter unless AKANE_LOG_POLLING_ACCESS is truthy."""
    flag = str(os.getenv("AKANE_LOG_POLLING_ACCESS", "") or "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return False
    access_logger = logging.getLogger(logger_name)
    if any(getattr(flt, _FILTER_ATTR, False) for flt in access_logger.filters):
        return False
    flt = WorkbenchPollingAccessFilter()
    setattr(flt, _FILTER_ATTR, True)
    access_logger.addFilter(flt)
    return True
