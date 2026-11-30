from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from companion_v01.channels.qq.turns.availability import qq_delivery_unavailable_reason


class QQProactiveAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_confirmed_qq_connection_admits_work(self):
        for response, expected in (
            ({"ok": True, "status": "connected"}, ""),
            ({"ok": False, "status": "account_offline"}, "qq_delivery_account_offline"),
            ({"ok": False, "status": "unreachable"}, "qq_delivery_unreachable"),
            ({"ok": False, "status": "timeout"}, "qq_delivery_timeout"),
            ({"ok": False, "status": "auth_failed"}, "qq_delivery_auth_failed"),
            ({"ok": True, "status": "online"}, "qq_delivery_status_unknown"),
            ({"ok": False, "status": "connected"}, "qq_delivery_status_unknown"),
            ({"ok": True}, "qq_delivery_status_unknown"),
            ({"ok": False, "status": ["invalid"]}, "qq_delivery_status_unknown"),
            (None, "qq_delivery_status_unknown"),
        ):
            with self.subTest(response=response):
                gateway = SimpleNamespace(self_check=Mock(return_value=response))
                self.assertEqual(await qq_delivery_unavailable_reason(gateway), expected)
                gateway.self_check.assert_called_once_with()

    async def test_transport_exception_does_not_leak_into_reason(self):
        gateway = SimpleNamespace(self_check=Mock(side_effect=RuntimeError("private endpoint")))
        self.assertEqual(await qq_delivery_unavailable_reason(gateway), "qq_delivery_check_failed")
