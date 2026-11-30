from __future__ import annotations

import logging
import os
import unittest
from unittest.mock import patch

from companion_v01.host.access_log import (
    WorkbenchPollingAccessFilter,
    install_uvicorn_access_log_filter,
    is_quiet_polling_access,
)


class AccessLogFilterTests(unittest.TestCase):
    def test_filters_only_successful_workbench_polling_gets(self) -> None:
        self.assertTrue(
            is_quiet_polling_access("GET", "/api/bots/local-qq-test/workbench/events?after=123", 200)
        )
        self.assertTrue(is_quiet_polling_access("GET", "/workbench/state?agent_id=sub1", 200))
        self.assertTrue(is_quiet_polling_access("GET", "/api/bots/b1/workbench/questions", 304))
        self.assertTrue(is_quiet_polling_access("GET", "/api/bots/b1/workbench/goal", 200))
        self.assertTrue(is_quiet_polling_access("GET", "/api/bots/b1/workbench/sessions", 200))

        # Errors, writes, and non-polling endpoints remain visible.
        self.assertFalse(is_quiet_polling_access("GET", "/api/bots/b1/workbench/events?after=1", 401))
        self.assertFalse(is_quiet_polling_access("GET", "/api/bots/b1/workbench/events?after=1", 500))
        self.assertFalse(is_quiet_polling_access("POST", "/api/bots/b1/workbench/messages", 200))
        self.assertFalse(is_quiet_polling_access("GET", "/api/bots/b1/workbench/skills", 200))
        self.assertFalse(is_quiet_polling_access("GET", "/api/bots/b1/workbench/memory/cards", 200))
        self.assertFalse(is_quiet_polling_access("POST", "/api/bots/b1/think", 200))

    def test_filter_handles_uvicorn_tuple_args_and_formatted_fallback(self) -> None:
        flt = WorkbenchPollingAccessFilter()
        quiet_record = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:50000", "GET", "/api/bots/local-qq-test/workbench/events?after=10", "1.1", 200),
            exc_info=None,
        )
        error_record = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:50000", "GET", "/api/bots/local-qq-test/workbench/events?after=10", "1.1", 401),
            exc_info=None,
        )
        fallback_record = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='127.0.0.1:50000 - "GET /api/bots/b1/workbench/sessions HTTP/1.1" 200 OK',
            args=(),
            exc_info=None,
        )
        self.assertFalse(flt.filter(quiet_record))
        self.assertTrue(flt.filter(error_record))
        self.assertFalse(flt.filter(fallback_record))

    def test_install_is_idempotent_and_respects_env_opt_out(self) -> None:
        logger_name = "test.uvicorn.access.filter"
        test_logger = logging.getLogger(logger_name)
        test_logger.filters.clear()
        try:
            with patch.dict(os.environ, {"AKANE_LOG_POLLING_ACCESS": "1"}, clear=False):
                self.assertFalse(install_uvicorn_access_log_filter(logger_name))
                self.assertEqual(len(test_logger.filters), 0)

            with patch.dict(os.environ, {"AKANE_LOG_POLLING_ACCESS": ""}, clear=False):
                self.assertTrue(install_uvicorn_access_log_filter(logger_name))
                self.assertFalse(install_uvicorn_access_log_filter(logger_name))
                self.assertEqual(len(test_logger.filters), 1)
        finally:
            test_logger.filters.clear()


if __name__ == "__main__":
    unittest.main()
