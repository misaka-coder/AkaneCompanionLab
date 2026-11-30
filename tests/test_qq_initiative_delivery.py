"""The QQ turn runner settles a wake-up from its real delivery receipt."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.channels.qq.turns.runner import QQTurnRunner
from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
from companion_v01.initiative import InitiativeOutcomeMixin
from companion_v01.initiative.service import InitiativeRuleService
from companion_v01.store import MemoryStore
from tests.test_qq_voice_delivery import FakeQQGateway

SESSION = "qq_pri_900060006"


class _Engine(InitiativeOutcomeMixin):
    def __init__(self, store: MemoryStore) -> None:
        self.store = store
        self.initiative_scheduler = None
        self.delivered: list[dict] = []
        self.guard = {"ok": True, "applicable": True}

    def initiative_wake_is_current(self, **_kwargs):
        return dict(self.guard)

    def mark_generated_file_delivery(self, **_kwargs):
        return None

    def prefetch_remote_media_links_for_message(self, **_kwargs):
        raise AssertionError("a prepared frame must skip media prefetch")


class _Attention:
    def __init__(self) -> None:
        self.engaged: list[dict] = []

    def mark_engaged(self, _context, result):
        self.engaged.append(result)

    def can_continue(self, _ticket, _context):
        return True


class RunnerDeliverySettlementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self._tmp.name))
        self.service = InitiativeRuleService(store=self.store)
        self.engine = _Engine(self.store)
        self.attention = _Attention()
        self.delivery = {"frame": {}, "send_result": {"ok": True}, "reply_messages": ["我醒着。"], "final_frame_received": True}
        self.runner = QQTurnRunner(
            engine=self.engine,
            config_module=object(),
            qq_gateway=object(),
            log_event=lambda *_args, **_kwargs: None,
            turn_coordinator=object(),
            tts_client=None,
            settings=object(),
            plugin_conversation_ref_issuer=None,
            plugin_inputs=SimpleNamespace(settle=lambda *_args, **_kwargs: None),
            plugin_turn_router=None,
            attention=self.attention,
            session_queue=object(),
            stream_processor=self._stream,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _stream(self, **_kwargs):
        return dict(self.delivery)

    def _rule(self):
        return self.service.add_rule(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            trigger={"kind": "condition", "fact": "hunger", "op": "below", "value": 30},
            reason="中午没吃东西",
            persistence="once",
            now_ts=1_760_000_000 - 60,
        )

    def _pending(self, rule_id: str) -> str:
        decision = self.store.record_initiative_decision(
            rule_id=rule_id,
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            outcome="pending",
            now_ts=1_760_000_000,
        )
        return str(decision["decision_id"])

    def _payload(self, rule_id: str, decision_id: str) -> dict:
        return {
            "initiative_rule_id": rule_id,
            "initiative_fire": {
                "rule_id": rule_id,
                "decision_id": decision_id,
                "revision": 1,
                "persistence": "once",
                "sent_at": 1_760_000_000,
            },
            "turn_kind": "qq_initiative",
            "message": "到点了",
            "qq_delivery_context": {},
        }

    def _decision(self, decision_id):
        return self.store.get_initiative_decision(decision_id, profile_user_id="master",
            session_id=SESSION, character_pack_id="cecilia", channel="qq_private")

    def _context(self):
        return SimpleNamespace(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            user_id=900060006,
            group_id=0,
            is_group=False,
            source_message_id="",
            chat_model_override="",
            reason="host_initiative",
            clean_message="",
            raw_message="",
        )

    async def _run(self, payload: dict):
        return await self.runner.run_unlocked(
            context=self._context(),
            event={"time": 1_760_000_000},
            turn_payload=payload,
            prepared_frame={"status": "ready"},
        )

    def _real_delivery(self, *, stream=False, mode="both", gateway=None, frame=None):
        frame = frame if frame is not None else {"speech": "下午好。", "tool_events": []}
        events = []
        if stream:
            events.extend((
                {"type": "speech_segment", "text": frame["speech"]},
                {"type": "assistant_stage_decision", "has_tool_call": False},
            ))
        events.append({"type": "final_ui", "payload": frame})
        context = self._context()
        context.reply_mode = mode
        return _process_qq_turn_streaming(
            engine=SimpleNamespace(process_turn_stream=lambda _payload: iter(events)),
            qq_gateway=gateway or FakeQQGateway(), context=context,
            turn_payload={"message": "到点了", "turn_kind": "qq_initiative"},
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=stream),
        )

    async def test_sent_text_with_failed_voice_consumes_wake_without_retry(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                rule = self._rule()
                decision_id = self._pending(rule["rule_id"])
                self.engine.initiative_scheduler = SimpleNamespace(note_retry=Mock())
                with patch("companion_v01.channels.qq.delivery.replies.prepare_qq_reply_audio",
                           return_value={"ok": False, "reason": "tts_irodori_connection_failed"}):
                    self.delivery = self._real_delivery(stream=stream)
                self.assertFalse(self.delivery["send_result"]["ok"])
                self.assertTrue(self.delivery["delivery_summary"]["partial_delivery"])
                self.assertEqual(self.delivery["delivery_summary"]["text_sent_count"], 1)
                await self._run(self._payload(rule["rule_id"], decision_id))
                stored = self.store.get_initiative_rule(profile_user_id="master", session_id=SESSION,
                    character_pack_id="cecilia", channel="qq_private", rule_id=rule["rule_id"])
                self.assertEqual(stored["state"], "fired")
                decision = self._decision(decision_id)
                self.assertEqual(decision["outcome"], "spoke")
                self.assertEqual(decision["note"], "下午好。")
                self.engine.initiative_scheduler.note_retry.assert_not_called()
                self.assertEqual(self.delivery["send_result"]["delivery"]["voice_reason"],
                                 "tts_irodori_connection_failed")

    async def test_confirmed_voice_only_reply_is_spoke(self):
        rule = self._rule()
        decision_id = self._pending(rule["rule_id"])
        gateway = FakeQQGateway()
        with patch("companion_v01.channels.qq.delivery.replies.prepare_qq_reply_audio",
                   return_value={"ok": True, "path": "unused"}), patch.object(
                       gateway, "send_voice", return_value={"ok": True, "status": "sent"}):
            self.delivery = self._real_delivery(mode="voice", gateway=gateway)
        self.assertFalse(self.delivery["reply_messages"])
        await self._run(self._payload(rule["rule_id"], decision_id))
        self.assertEqual(self._decision(decision_id)["outcome"], "spoke")

    async def test_unconfirmed_text_or_host_notice_does_not_consume_wake(self):
        for status in ("failed", "unknown"):
            with self.subTest(status=status):
                rule = self._rule()
                decision_id = self._pending(rule["rule_id"])
                gateway = FakeQQGateway()
                with patch.object(gateway, "send_replies", return_value={"ok": False, "count": 1,
                    "results": [{"ok": False, "status": status, "reason": "transport_error"}]}):
                    self.delivery = self._real_delivery(mode="text", gateway=gateway)
                self.assertFalse(self.delivery["delivery_summary"]["reply_delivered"])
                self.assertEqual(self.delivery["delivery_summary"]["any_delivered"], status == "failed")
                await self._run(self._payload(rule["rule_id"], decision_id))
                self.assertEqual(self._decision(decision_id)["outcome"], "failed")

    async def test_incomplete_or_cancelled_model_keeps_failed_outcome_despite_partial_text(self):
        for flag in ("_transient_final_failure", "_turn_stopped"):
            with self.subTest(flag=flag):
                rule = self._rule()
                decision_id = self._pending(rule["rule_id"])
                self.delivery = self._real_delivery(stream=True, mode="text",
                    frame={"speech": "已经发出的半句。", "tool_events": [], flag: True})
                self.assertTrue(self.delivery["delivery_summary"]["reply_delivered"])
                await self._run(self._payload(rule["rule_id"], decision_id))
                self.assertEqual(self._decision(decision_id)["outcome"], "failed")

    async def test_deliberate_silence_with_no_primary_delivery_still_consumes_wake(self):
        rule = self._rule()
        decision_id = self._pending(rule["rule_id"])
        self.delivery = self._real_delivery(mode="text",
            frame={"speech": "", "tool_events": [], "_deliberate_silence": True})
        self.assertFalse(self.delivery["delivery_summary"]["any_delivered"])
        await self._run(self._payload(rule["rule_id"], decision_id))
        self.assertEqual(self._decision(decision_id)["outcome"], "silent")

    async def test_delivered_wake_settles_the_rule(self) -> None:
        rule = self._rule()
        decision_id = self._pending(rule["rule_id"])
        with patch.object(self.store, "settle_initiative_fire", wraps=self.store.settle_initiative_fire) as settle:
            await self._run(self._payload(rule["rule_id"], decision_id))
        self.assertTrue(settle.called, "the runner must settle from the delivery receipt")
        stored = self.store.get_initiative_rule(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id=rule["rule_id"],
        )
        self.assertEqual(stored["state"], "fired")

    async def test_failed_transport_leaves_the_rule_armed(self) -> None:
        rule = self._rule()
        decision_id = self._pending(rule["rule_id"])
        self.delivery = {
            "frame": {},
            "send_result": {"ok": False, "reason": "qq_http_500"},
            "reply_messages": [],
        }
        await self._run(self._payload(rule["rule_id"], decision_id))
        stored = self.store.get_initiative_rule(
            profile_user_id="master",
            session_id=SESSION,
            character_pack_id="cecilia",
            channel="qq_private",
            rule_id=rule["rule_id"],
        )
        self.assertEqual(stored["state"], "armed")
        self.assertEqual(stored["fire_count"], 0)

    async def test_ordinary_turn_never_touches_initiative_rules(self) -> None:
        await self._run({"turn_kind": "qq_private_text", "message": "普通聊天", "qq_delivery_context": {}})
        self.assertEqual(
            self.store.list_initiative_decisions(
                profile_user_id="master",
                session_id=SESSION,
                character_pack_id="cecilia",
                channel="qq_private",
                include_pending=True,
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
