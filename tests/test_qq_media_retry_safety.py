"""Mock-only transport probes: no QQ service, runtime data or real sends."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import requests
from channelcore_onebot import OutboundTarget

from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.media import QQMediaDelivery
from companion_v01.channels.qq.onebot.transport import OneBotActionTransport
from tests.test_onebot_transport import _Response, _Session, _config


def _rejection():
    return _Response({
        "status": "failed", "retcode": 1200,
        "message": "ENOENT: no such file or directory, open '/private/unshared/media'",
    })


def _success():
    return _Response({"status": "ok", "retcode": 0, "data": {"message_id": 7}})


def _staged():
    return [
        _Response({"status": "ok", "retcode": 0, "data": {"status": "chunk_received"}}),
        _Response({"status": "ok", "retcode": 0, "data": {"status": "file_complete", "file_path": "/remote/staged"}}),
    ]


class _Gateway:
    _channel_config = None

    def __init__(self, session):
        self._onebot_transport = OneBotActionTransport(
            _config(url="http://127.0.0.1:3001", token="", bot_id="1"), session=session
        )

    def _outbound_target(self, context):
        return OutboundTarget("group" if context.is_group else "private", context.target_id)

    def _reply_reference_for_content(self, context, kinds):
        return ""

    def _outbound_plan_failure(self, exc):
        raise AssertionError(str(exc))

    def _call_and_track_outbound(self, action, params, *, timeout):
        return self._onebot_transport.call(action, params, timeout=timeout).as_dict()

    def _send_outbound_plan(self, plan, *, timeout):
        return self._call_and_track_outbound(plan.action, plan.params(), timeout=timeout)


class QQMediaRetrySafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.temp) / "media.bin"
        self.path.write_bytes(b"test media")

    def send(self, kind, responses, *, group=False, shared=False):
        session = _Session(responses)
        gateway = _Gateway(session)
        if shared:
            class SharedPath:
                def project_local_file(self, path):
                    return "/shared/media.bin"
            gateway._channel_config = SharedPath()
        media = QQMediaDelivery(gateway=gateway)
        context = QQMessageContext(True, "test", is_group=group, target_id=2, user_id=2, group_id=2 if group else 0)
        argument = {"image": "image_path", "voice": "audio_path", "file": "file_path"}[kind]
        result = getattr(media, "send_" + kind)(context, **{argument: str(self.path)})
        return result, session

    def test_unknown_and_non_format_failures_stop_at_first_attempt(self):
        class BadJSON(_Response):
            def json(self):
                raise ValueError("private diagnostic")

        cases = [
            requests.ReadTimeout("private diagnostic"), requests.Timeout("private diagnostic"),
            requests.ConnectionError("private diagnostic"), requests.ConnectTimeout("private diagnostic"),
            BadJSON(), _Response({"retcode": 0}), _Response([]),
            _Response({"status": "ok", "data": {"message_id": 9}}, status_code=503),
            _Response({}, status_code=401), _Response({}, status_code=403),
            _Response({}, status_code=302), _Response({}, status_code=400),
            _Response({"status": "failed", "retcode": 1200}),
            _Response({"status": "failed", "retcode": 1200, "message": "QQ send timed out"}),
        ]
        for kind in ("image", "voice", "file"):
            for group in (False, True):
                for response in cases:
                    with self.subTest(kind=kind, group=group, response=type(response).__name__):
                        result, session = self.send(kind, [response, _success()], group=group, shared=True)
                        self.assertFalse(result["ok"])
                        self.assertEqual(len(session.calls), 1)
                        self.assertNotIn("private diagnostic", repr(result))

    def test_success_is_sent_once_without_fallback(self):
        for kind in ("image", "voice", "file"):
            for group in (False, True):
                with self.subTest(kind=kind, group=group):
                    result, session = self.send(kind, [_success()], group=group, shared=True)
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["transport"], "shared_path")
                    self.assertEqual(result["data"], {"message_id": 7})
                    self.assertEqual(len(session.calls), 1)

    def test_explicit_path_rejection_can_change_representation(self):
        for kind in ("image", "voice", "file"):
            with self.subTest(kind=kind):
                result, session = self.send(kind, [_rejection(), _success()], shared=True)
                self.assertTrue(result["ok"])
                self.assertEqual(len(session.calls), 2)
                self.assertEqual(result["transport"], "local_path" if kind == "file" else "file_uri")

    def test_unknown_after_explicit_rejection_still_stops(self):
        for kind in ("image", "voice", "file"):
            with self.subTest(kind=kind):
                result, session = self.send(kind, [_rejection(), requests.ReadTimeout(), _success()], shared=True)
                self.assertEqual((result["ok"], result["status"], result["code"]), (False, "unknown", "timeout"))
                self.assertEqual(len(session.calls), 2)

    def test_staged_send_unknown_does_not_send_inline(self):
        for kind, direct_count in (("voice", 2), ("file", 1)):
            with self.subTest(kind=kind):
                responses = [_rejection() for _ in range(direct_count)] + _staged() + [requests.ReadTimeout(), _success()]
                result, session = self.send(kind, responses)
                self.assertEqual((result["ok"], result["status"], result["code"]), (False, "unknown", "timeout"))
                self.assertEqual(len(session.calls), direct_count + 3)

    def test_staging_unknown_at_chunk_or_finalize_does_not_send_inline(self):
        for kind, direct_count in (("voice", 2), ("file", 1)):
            for finalize in (False, True):
                with self.subTest(kind=kind, finalize=finalize):
                    responses = [_rejection() for _ in range(direct_count)]
                    if finalize:
                        responses += _staged()[:1]
                    responses += [requests.ReadTimeout(), _success()]
                    result, session = self.send(kind, responses)
                    self.assertEqual((result["ok"], result["status"], result["code"]), (False, "unknown", "timeout"))
                    self.assertEqual(result["action"], "upload_file_stream")
                    self.assertEqual(len(session.calls), direct_count + 1 + int(finalize))

    def test_staging_failure_or_incomplete_ack_preserves_real_cause(self):
        cases = [
            (_Response({"status": "failed", "retcode": 1200}), "onebot_status_error", "unknown"),
            (_Response({}, status_code=403), "auth_failed", "failed"),
            (_Response({"status": "ok", "data": {"status": "chunk_received"}}), "stream_upload_incomplete", "unknown"),
        ]
        for kind, direct_count in (("voice", 2), ("file", 1)):
            for response, code, status in cases:
                with self.subTest(kind=kind, code=code):
                    responses = [_rejection() for _ in range(direct_count)] + _staged()[:1] + [response, _success()]
                    result, session = self.send(kind, responses)
                    self.assertEqual((result["ok"], result["status"], result["code"]), (False, status, code))
                    self.assertEqual(result["action"], "upload_file_stream")
                    self.assertEqual(result["staging_reason"], code)
                    self.assertEqual(len(session.calls), direct_count + 2)

    def test_staged_path_rejection_can_use_inline_but_generic_rejection_cannot(self):
        for kind, direct_count in (("voice", 2), ("file", 1)):
            for allowed in (False, True):
                with self.subTest(kind=kind, allowed=allowed):
                    failure = _rejection() if allowed else _Response({"status": "failed", "retcode": 1200})
                    responses = [_rejection() for _ in range(direct_count)] + _staged() + [failure, _success()]
                    result, session = self.send(kind, responses)
                    self.assertEqual(result["ok"], allowed)
                    self.assertEqual(len(session.calls), direct_count + 3 + int(allowed))
                    if allowed:
                        self.assertEqual(result["transport"], "base64")


if __name__ == "__main__":
    unittest.main()
