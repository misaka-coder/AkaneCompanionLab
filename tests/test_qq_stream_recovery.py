"""Real provider parsing/generation recovery through QQ, without network or DB."""
from companion_v01.prompts.contracts import ContextRequest

import json
import unittest
from types import SimpleNamespace

import httpx

from companion_v01.channels.qq.delivery.stream import QQTextReplyStream
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from tests.test_model_failure_facts import (
    GENERATION_ARGS, content_chunk, generation_engine, make_runtime,
)
from tests.test_qq_voice_delivery import FakeQQGateway


class ScriptStream:
    def __init__(self, speech, failure=None):
        self.wire = json.dumps({"speech": speech, "tool_call": None}, ensure_ascii=False)
        self.failure = failure
        self.count = 0
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        self.count += 1
        if self.count == 1:
            return content_chunk(self.wire)
        if self.count == 2 and self.failure is not None:
            raise self.failure
        raise StopIteration

    def close(self):
        self.closed = True


class QQStreamRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(session_id="isolated", profile_user_id="test",
                                       character_pack_id="", reply_mode="text")
        self.config = SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True)

    def run_recovery(self, old, new, failure):
        first, second = ScriptStream(old, failure), ScriptStream(new)
        runtime = make_runtime([first, second])
        generation = generation_engine(runtime)
        gateway = FakeQQGateway()
        events, finals = [], []

        class Adapter:
            def process_turn_stream(self, payload):
                iterator = generation._stream_model_response(
                    inputs=ContextRequest(
                        **GENERATION_ARGS,
                    ),
                )
                final = yield from forward(iterator)
                finals.append(final)
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {"type": "final_ui", "payload": final}

            def process_turn(self, payload):
                raise AssertionError("A delivered stream must not rerun the whole turn")

        def forward(iterator):
            while True:
                try:
                    event = next(iterator)
                except StopIteration as done:
                    return done.value
                events.append(event)
                yield event

        result = _process_qq_turn_streaming(
            engine=Adapter(), qq_gateway=gateway, context=self.context,
            turn_payload={"message": "probe"}, config_module=self.config,
        )
        self.assertTrue(first.closed)
        return runtime, gateway, events, finals[0], second, result

    def test_public_partial_never_replays_even_if_next_script_has_a_safe_looking_tail(self):
        cases = (
            ("文件已经保存！", "文件已经保存。发送仍待处理。"),
            ("文件已经保存！备份也已完成！", "文件已经保存，备份也已完成。发送仍待处理。"),
            ("文件已经保存，备份也已完成！", "文件已经保存。备份也已完成。发送仍待处理。"),
        )
        for old, new in cases:
            with self.subTest(old=old, new=new):
                runtime, gateway, events, _, second, result = self.run_recovery(
                    old, new, httpx.RemoteProtocolError("disconnected"),
                )
                self.assertEqual(len(runtime.provider_calls), 1)
                self.assertFalse(second.closed)
                self.assertEqual(sum(e["type"] == "speech_reset" for e in events), 0)
                visible = "\n".join(text for send in gateway.text_sends for text in send)
                self.assertEqual(visible.count("文件已经保存"), 1)
                if "备份" in old:
                    self.assertEqual(visible.count("备份也已完成"), 1)
                self.assertEqual(visible.count("发送仍待处理"), 0)
                self.assertTrue(result["send_result"]["transport_ok"], result)
                self.assertFalse(result["send_result"]["ok"])
                self.assertTrue(result["send_result"]["partial_delivery"])

    def test_exact_public_prefix_does_not_authorize_another_request(self):
        runtime, gateway, _, _, second, _ = self.run_recovery(
            "文件已经保存。", "文件已经保存。发送仍待处理。",
            httpx.RemoteProtocolError("disconnected"),
        )
        self.assertEqual(len(runtime.provider_calls), 1)
        self.assertFalse(second.closed)
        self.assertEqual(gateway.text_sends, [["文件已经保存。"]])

    def test_true_timeout_keeps_partial_delivery_without_a_retry(self):
        runtime, gateway, events, final, second, _ = self.run_recovery(
            "文件已经保存。", "不应重新请求。", httpx.ReadTimeout(""),
        )
        self.assertEqual(len(runtime.provider_calls), 1)
        self.assertFalse(second.closed)
        self.assertTrue(final["_transient_final_failure"])
        self.assertFalse(any(e["type"] == "speech_reset" for e in events))
        self.assertEqual(gateway.text_sends, [["文件已经保存。"]])

    def test_reset_preserves_failed_and_deferred_text_without_finalizing(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                gateway = FakeQQGateway()
                if failed:
                    gateway.send_reply = lambda *_: {"ok": False, "reason": "fixture_failure"}
                config = SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True,
                                         QQ_STREAM_IMMEDIATE_SEGMENTS=1 if not failed else 0)
                stream = QQTextReplyStream(qq_gateway=gateway, context=self.context, config_module=config)
                for text in ("已生成第一句。", "已生成第二句。"):
                    stream.consume({"type": "speech_segment", "text": text})
                before = stream.snapshot()
                stream.consume({"type": "speech_reset", "reason": "attempt_not_deliverable"})
                after = stream.snapshot()
                for key in ("pending", "deferred", "streamed", "results", "stage_count",
                            "tool_preface_delivered", "final_streamed_text_delivered"):
                    self.assertEqual(after[key], before[key], key)
                self.assertFalse(after["final_streamed_text_delivered"])
                self.assertEqual(after["replay"]["current"], "")
                self.assertTrue(after["replay"]["previous"])
                stream.consume({"type": "speech_segment", "text": "已生成第一句！已生成第二句！"})
                self.assertEqual(stream.deferred, before["deferred"])
                self.assertEqual(stream.remaining(["已生成第一句。已生成第二句。"]),
                                 ["\n".join(before["deferred"])])

    def test_same_attempt_repeated_sentences_are_not_deduplicated(self):
        runtime, gateway, events, _, second, _ = self.run_recovery(
            "收到。收到。", "unused", None,
        )
        self.assertEqual(len(runtime.provider_calls), 1)
        self.assertFalse(second.closed)
        self.assertFalse(any(e["type"] == "speech_reset" for e in events))
        self.assertEqual(gateway.text_sends, [["收到。"], ["收到。"]])

    def test_replay_accounting_survives_snapshot_without_faking_delivery(self):
        gateway = FakeQQGateway()
        stream = QQTextReplyStream(qq_gateway=gateway, context=self.context, config_module=self.config)
        stream.consume({"type": "speech_segment", "text": "文件已保存！"})
        stream.consume({"type": "speech_reset"})
        stream.consume({"type": "speech_segment", "text": "文件已保存。"})
        saved = stream.snapshot()
        self.assertEqual(saved["streamed"], ["文件已保存！"])
        self.assertEqual(len(saved["results"]), 1)
        self.assertEqual(saved["recovery_replayed"], ["文件已保存"])
        stream = QQTextReplyStream(qq_gateway=gateway, context=self.context,
                                   config_module=self.config, state=saved)
        # The next equal sentence in this attempt is a real second occurrence.
        stream.consume({"type": "speech_segment", "text": "文件已保存。"})
        stream.consume({"type": "assistant_stage_decision", "has_tool_call": False})
        self.assertEqual(gateway.text_sends, [["文件已保存！"], ["文件已保存。"]])
        self.assertEqual(stream.remaining(["文件已保存！文件已保存。文件已保存。"]), [])

    def test_failed_stream_does_not_replace_visible_result_with_a_second_script(self):
        _, gateway, _, _, _, _ = self.run_recovery(
            "文件发送成功！", "文件发送失败，请稍后再试。",
            httpx.RemoteProtocolError("disconnected"),
        )
        visible = "\n".join(text for send in gateway.text_sends for text in send)
        self.assertIn("文件发送成功", visible)
        self.assertNotIn("文件发送失败", visible)


if __name__ == "__main__":
    unittest.main()
