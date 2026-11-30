from __future__ import annotations

import unittest

import requests

from companion_v01.host.security.deployment import QQChannelRuntimeConfig
from companion_v01.channels.qq.onebot.transport import OneBotActionTransport


class _Response:
    def __init__(self, body=None, *, status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code

    def json(self):
        return self._body


class _Session:
    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.calls = []
        self.trust_env = True

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _config(*, url: str, token: str, bot_id: str) -> QQChannelRuntimeConfig:
    return QQChannelRuntimeConfig(
        enabled=True,
        profile_ref=bot_id,
        bot_id=bot_id,
        onebot_http_url=url,
        webhook_secret="",
        onebot_access_token=token,
        require_webhook_auth=False,
        require_self_id=True,
    )


class OneBotActionTransportTests(unittest.TestCase):
    def test_session_isolated_token_redirect_and_proxy_policy(self) -> None:
        first_session = _Session([_Response({"status": "ok", "retcode": "0", "data": {"message_id": 1}})])
        second_session = _Session([_Response({"status": "ok", "retcode": 0, "data": {"message_id": 2}})])
        first = OneBotActionTransport(
            _config(url="http://localhost:3001", token="token-a", bot_id="1"),
            session=first_session,  # type: ignore[arg-type]
        )
        second = OneBotActionTransport(
            _config(url="http://127.0.0.1:3002", token="token-b", bot_id="2"),
            session=second_session,  # type: ignore[arg-type]
        )

        self.assertTrue(first.call("send_private_msg", {"user_id": 3, "message": "hi"}).ok)
        self.assertTrue(second.call("send_private_msg", {"user_id": 4, "message": "hi"}).ok)
        self.assertFalse(first_session.trust_env)
        self.assertFalse(second_session.trust_env)
        self.assertEqual(first_session.calls[0][1], "http://127.0.0.1:3001/send_private_msg")
        self.assertEqual(first_session.calls[0][2]["headers"], {"Authorization": "Bearer token-a"})
        self.assertEqual(second_session.calls[0][2]["headers"], {"Authorization": "Bearer token-b"})
        self.assertFalse(first_session.calls[0][2]["allow_redirects"])

    def test_redirect_http_and_onebot_failures_are_distinct(self) -> None:
        session = _Session(
            [
                _Response({}, status_code=302),
                _Response({}, status_code=503),
                _Response({"status": "ok", "retcode": 1404, "data": {"secret": "not returned"}}),
                _Response({"status": "failed", "retcode": 0, "data": {}}),
                _Response({"retcode": 0, "data": {}}),
            ]
        )
        transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="secret", bot_id="1"),
            session=session,  # type: ignore[arg-type]
        )

        self.assertEqual(transport.call("get_file", {"file": "a"}).code, "redirect_rejected")
        self.assertEqual(transport.call("get_file", {"file": "a"}).code, "http_error")
        retcode = transport.call("get_file", {"file": "a"})
        self.assertEqual(retcode.code, "onebot_retcode_error")
        self.assertEqual(retcode.data, {})
        self.assertEqual(transport.call("get_file", {"file": "a"}).code, "onebot_status_error")
        self.assertEqual(transport.call("get_file", {"file": "a"}).code, "onebot_status_error")

    def test_allowlist_and_safe_transport_failure(self) -> None:
        session = _Session([requests.ConnectionError("token=secret http://private/path")])
        transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="secret", bot_id="1"),
            session=session,  # type: ignore[arg-type]
        )
        rejected = transport.call("../admin", {})
        self.assertEqual(rejected.code, "action_not_allowed")
        self.assertEqual(session.calls, [])
        failed = transport.call("get_image", {"file": r"C:\\NapCat\\cache\\cat.jpg"})
        serialized = repr(failed)
        self.assertEqual(failed.code, "connection_error")
        self.assertNotIn("secret", serialized)
        self.assertNotIn(r"C:\\NapCat", serialized)

    def test_outbound_result_projects_only_safe_acknowledgement(self) -> None:
        session = _Session(
            [
                _Response(
                    {
                        "status": "ok",
                        "retcode": 0,
                        "data": {
                            "message_id": 7,
                            "file": r"C:\\private\\voice.wav",
                            "url": "http://127.0.0.1:3001/private",
                            "token": "secret",
                        },
                    }
                )
            ]
        )
        transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="secret", bot_id="1"),
            session=session,  # type: ignore[arg-type]
        )

        result = transport.call("send_private_msg", {"user_id": 2, "message": "hello"}).as_dict()

        self.assertEqual(result["data"], {"message_id": 7})
        serialized = repr(result)
        self.assertNotIn(r"C:\\private", serialized)
        self.assertNotIn("127.0.0.1", serialized)
        self.assertNotIn("secret", serialized)

    def test_unknown_execution_keeps_original_code_and_does_not_project_diagnostics(self) -> None:
        class BadJSON(_Response):
            def json(self):
                raise ValueError("secret path")

        cases = [
            (requests.ConnectTimeout("secret"), "timeout", "failed"),
            (requests.ReadTimeout("secret"), "timeout", "unknown"),
            (requests.Timeout("secret"), "timeout", "unknown"),
            (requests.ConnectionError("secret"), "connection_error", "unknown"),
            (requests.RequestException("secret"), "connection_error", "unknown"),
            (RuntimeError("secret"), "transport_error", "unknown"),
            (_Response({"status": "ok", "data": {"message_id": 7}}, status_code=503), "http_error", "unknown"),
            (_Response({}, status_code=400), "http_error", "unknown"),
            (BadJSON(), "invalid_json", "unknown"),
            (_Response([]), "invalid_response", "unknown"),
            (_Response({"retcode": 0}), "onebot_status_error", "unknown"),
            (_Response({"status": "failed", "retcode": 0}), "onebot_status_error", "unknown"),
            (_Response({}, status_code=401), "auth_failed", "failed"),
        ]
        for response, code, status in cases:
            with self.subTest(code=code, status=status, response=type(response).__name__):
                session = _Session([response])
                transport = OneBotActionTransport(_config(url="http://127.0.0.1:3001", token="", bot_id="1"), session=session)
                result = transport.call("send_private_msg", {"message": [{"type": "image", "data": {"file": "unused"}}]}).as_dict()
                self.assertFalse(result["ok"])
                self.assertEqual((result["code"], result["status"]), (code, status))
                self.assertEqual(result["data"], {})
                self.assertNotIn("secret", repr(result))
                self.assertEqual(len(session.calls), 1)

    def test_only_explicit_file_open_rejection_can_authorize_media_fallback(self) -> None:
        diagnostic = "ENOENT: no such file or directory, open '/secret/private/file'"
        cases = [
            ({"status": "failed", "retcode": 1200, "message": diagnostic}, True),
            ({"status": "failed", "retcode": 1200, "wording": diagnostic}, True),
            ({"status": "failed", "retcode": 1200}, False),
            ({"status": "failed", "retcode": 1200, "message": "timeout while sending"}, False),
            ({"status": "failed", "retcode": 1200, "message": "send failed: " + diagnostic}, False),
            ({"status": "failed", "retcode": 1200, "message": "ENOENT: no such file or directory, unlink '/secret'"}, False),
            ({"status": "failed", "retcode": 0, "message": diagnostic}, False),
            ({"retcode": 1200, "message": diagnostic}, False),
            ({"status": "ok", "retcode": 1200, "message": diagnostic}, False),
            ({"status": "failed", "retcode": "bad", "message": diagnostic}, False),
            ({"status": "failed", "retcode": True, "message": diagnostic}, False),
        ]
        for body, allowed in cases:
            with self.subTest(body=body):
                transport = OneBotActionTransport(
                    _config(url="http://127.0.0.1:3001", token="", bot_id="1"), session=_Session([_Response(body)])
                )
                result = transport.call("upload_group_file", {}).as_dict()
                self.assertEqual(result["data"].get("media_fallback_allowed", False), allowed)
                self.assertNotIn("/secret", repr(result))

    def test_generic_onebot_failure_is_unknown_only_for_media_writes(self) -> None:
        body = {"status": "failed", "retcode": 1200, "message": "QQ send timed out"}
        cases = [
            ("upload_group_file", {}, "unknown"),
            ("upload_private_file", {}, "unknown"),
            ("send_group_msg", {"message": [{"type": "image", "data": {}}]}, "unknown"),
            ("send_private_msg", {"message": [{"type": "record", "data": {}}]}, "unknown"),
            ("send_private_msg", {"message": [{"type": "text", "data": {"text": "hi"}}]}, "failed"),
            ("get_file", {}, "failed"),
            ("get_image", {}, "failed"),
        ]
        for action, params, status in cases:
            with self.subTest(action=action, status=status):
                transport = OneBotActionTransport(
                    _config(url="http://127.0.0.1:3001", token="", bot_id="1"), session=_Session([_Response(body)])
                )
                result = transport.call(action, params)
                self.assertEqual((result.ok, result.status, result.code), (False, status, "onebot_status_error"))
                self.assertEqual(result.public_reason, "OneBot action was not successful.")
                self.assertEqual(result.data, {})

    def test_model_chat_actions_are_allowed_by_the_bound_transport(self) -> None:
        session = _Session(
            [
                _Response({"status": "ok", "retcode": 0, "data": {}}),
                _Response({"status": "ok", "retcode": 0, "data": {"messages": [{"message_id": 7}]}}),
            ]
        )
        transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="secret", bot_id="1"),
            session=session,  # type: ignore[arg-type]
        )

        self.assertTrue(transport.call("delete_msg", {"message_id": 7}).ok)
        history = transport.call("get_group_msg_history", {"group_id": 8, "count": 20})

        self.assertTrue(history.ok)
        self.assertEqual(history.data, {"messages": [{"message_id": 7}]})
        self.assertEqual(session.calls[0][0], "POST")
        self.assertEqual(session.calls[1][1], "http://127.0.0.1:3001/get_group_msg_history")

    def test_list_shaped_read_result_is_not_dropped(self) -> None:
        session = _Session(
            [_Response({"status": "ok", "retcode": 0, "data": [{"group_id": 8}, {"group_id": 9}]})]
        )
        transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="secret", bot_id="1"),
            session=session,  # type: ignore[arg-type]
        )

        result = transport.call("get_group_list", {})

        self.assertTrue(result.ok)
        self.assertEqual(result.data, {"items": [{"group_id": 8}, {"group_id": 9}]})


if __name__ == "__main__":
    unittest.main()
