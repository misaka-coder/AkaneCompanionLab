"""Real-MemCore integration tests for per-generation `<line>` output protocol anchoring."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_v01.channels.protocol import ClientCapability, ClientMode, ClientProtocolContext
from companion_v01.memcore_integration.projection.tool_instructions import (
    OUTPUT_PROTOCOL_KIND,
    OUTPUT_PROTOCOL_PREFIX,
    bookmark_scope_key,
    instructions_visible,
)
from companion_v01.memcore_integration.retrieval.journal_projection import _is_dialogue
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.prompts.context.output_protocol import (
    EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY,
    OUTPUT_PROTOCOL_EXPECT_VOICE_KEY,
    publish_output_protocol_snapshot,
    resolve_output_protocol,
)
from companion_v01.prompts.history.assistant import project_assistant_history_content
from tests.memcore_historical_projection_fixture import capture_test_chat_snapshot


class _FakeEngine:
    def __init__(self, manager: MemcoreManager):
        self._manager = manager

    def _memcore_manager_if_enabled(self):
        return self._manager


def _make_request(
    *,
    profile_user_id: str = "owner",
    session_id: str = "conversation",
    character_pack_id: str = "cecilia",
    current_user_source_id: str = "",
    current_input_transient: bool = False,
    agent_config=None,
):
    return SimpleNamespace(
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
        current_user_source_id=current_user_source_id,
        current_input_transient=current_input_transient,
        agent_config=agent_config,
        request_projection_state={},
    )


def _make_env(
    *,
    client_mode: ClientMode = ClientMode.DESKTOP_PET,
    voice_output: bool = False,
    capabilities=(),
):
    caps = tuple(capabilities) or (ClientCapability.SPEECH_UNITS.value,)
    return SimpleNamespace(
        client_context=ClientProtocolContext(
            requested_mode=client_mode,
            effective_mode=client_mode,
            capabilities=caps,
            voice_output=voice_output,
        )
    )


class OutputProtocolAnchoringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "memcore_test.db"
        self.scope = {"profile_user_id": "owner", "session_id": "conversation", "character_pack_id": "cecilia"}
        self.summary_model = Mock(spec=["call_memcore_json"])
        self.summary_model.call_memcore_json.return_value = {
            "diary_summary": "Earlier dialogue summary.",
            "memory_title": "Earlier dialogue",
            "memory_keywords": ["dialogue"],
            "mood_tags": ["warm"],
            "open_loops": [],
            "memory_importance": 0.4,
            "summary_evidence": [],
        }
        self.manager = MemcoreManager(
            backend="memcore",
            storage_path=self.db_path,
            visible_scope="conversation",
            enable_flavor=False,
            shadow_compare=False,
            llm=self.summary_model,
            embedding_provider=None,
            retrieval_mode="navigation",
        )
        self.addCleanup(self.manager.close)
        self.assertTrue(self.manager.available, self.manager.status())
        self.policy_patch = patch(
            "companion_v01.prompts.context.output_protocol.character_speech_policy",
            return_value={"language": "日语", "style_mode": "description"},
        )
        self.policy_patch.start()
        self.addCleanup(self.policy_patch.stop)
        self._turn_counter = 0

    def _begin_user_turn(self, text: str, *, scope: dict | None = None) -> tuple[str, str]:
        self._turn_counter += 1
        src = f"user-input-{self._turn_counter}"
        target_scope = scope or self.scope
        res = self.manager.begin_input_turn(
            {"source_id": src, "content": text, "timestamp": 100 + self._turn_counter},
            **target_scope,
        )
        self.assertTrue(res.get("ok"), res)
        return str(res["turn_id"]), src

    def _complete_turn(
        self,
        *,
        turn_id: str,
        speech: str,
        raw: str,
        scope: dict | None = None,
    ) -> None:
        self._turn_counter += 1
        target_scope = scope or self.scope
        active = self.manager.build_context_projection(provider_profile="openai_chat", **target_scope)
        self.assertTrue(active["ok"], active)
        res = self.manager.complete_input_turn(
            turn_id=turn_id,
            assistant_record={
                "source_id": f"assistant-final-{self._turn_counter}",
                "content": speech,
                "timestamp": 100 + self._turn_counter,
            },
            memory_metadata={},
            provider_output_raw=raw,
            provider_profile="openai_chat",
            provider_projection={"role": "assistant", "content": raw},
            **target_scope,
        )
        self.assertTrue(res.get("ok"), res)

    def _output_protocol_entries(self, *, scope: dict | None = None):
        target_scope = scope or self.scope
        system = self.manager._get_system(**target_scope)
        entries = list(system.store.list_prompt_visible_entries(namespace=system.namespace))
        return [e for e in entries if getattr(e, "kind", "") == OUTPUT_PROTOCOL_KIND]

    def test_baseline_text_mode_writes_nothing_on_fresh_session(self):
        engine = _FakeEngine(self.manager)
        _, user_src = self._begin_user_turn("你好呀")
        req = _make_request(current_user_source_id=user_src)
        receipt = publish_output_protocol_snapshot(engine, req, _make_env(voice_output=False))
        self.assertTrue(receipt["ok"])
        self.assertFalse(receipt["written"])
        self.assertEqual(receipt["reason"], "matches_baseline")
        self.assertFalse(req.request_projection_state[OUTPUT_PROTOCOL_EXPECT_VOICE_KEY])
        self.assertEqual(self._output_protocol_entries(), [])

    def test_voice_switch_writes_once_idempotent_on_retry_and_supports_toggle_back_and_forth(self):
        engine = _FakeEngine(self.manager)

        # Turn 1: voice ON -> writes seq=1 and appears in active_turn_messages on turn 1
        t1, u1 = self._begin_user_turn("今天过得怎么样")
        req1 = _make_request(current_user_source_id=u1)
        r1 = publish_output_protocol_snapshot(engine, req1, _make_env(voice_output=True))
        self.assertTrue(r1["written"])
        self.assertEqual(r1["seq"], 1)
        self.assertTrue(req1.request_projection_state[OUTPUT_PROTOCOL_EXPECT_VOICE_KEY])
        surf1 = self.manager.build_context_surface(
            provider_profile="openai_chat",
            current_source_id=u1,
            tool_instruction_client_mode="desktop_pet",
            **self.scope,
        )
        self.assertTrue(surf1["ok"], surf1)
        self.assertTrue(
            any("语音双文本模式" in str(m.get("content") or "") for m in surf1.get("active_turn_messages", [])),
            surf1.get("active_turn_messages"),
        )

        # Same turn retry / tool continuation -> idempotent no-op
        r1_retry = publish_output_protocol_snapshot(engine, req1, _make_env(voice_output=True))
        self.assertFalse(r1_retry["written"])
        self.assertEqual(r1_retry["reason"], "matches_anchor")

        # Complete turn 1 with verbatim <line ...><say>...</say></line>
        raw1 = '<line emotion="happy" style="優しく">很不错呀！<say>とてもよかったですよ！</say></line>'
        self._complete_turn(turn_id=t1, speech="很不错呀！", raw=raw1)

        # Turn 2: voice STILL ON -> no new snapshot written
        t2, u2 = self._begin_user_turn("那晚上吃什么")
        req2 = _make_request(current_user_source_id=u2)
        r2 = publish_output_protocol_snapshot(engine, req2, _make_env(voice_output=True))
        self.assertFalse(r2["written"])
        self.assertEqual(r2["reason"], "matches_anchor")
        self._complete_turn(
            turn_id=t2,
            speech="想吃蛋包饭！",
            raw='<line emotion="giggle" style="楽しそうに">想吃蛋包饭！<say>オムライスが食べたいです！</say></line>',
        )

        # Turn 3: voice OFF (e.g. QQ text on same shared namespace!) -> writes seq=2 text switch
        t3, u3 = self._begin_user_turn("我在 QQ 找你啦")
        req3 = _make_request(current_user_source_id=u3)
        r3 = publish_output_protocol_snapshot(
            engine, req3, _make_env(client_mode=ClientMode.QQ_TEXT, voice_output=False)
        )
        self.assertTrue(r3["written"])
        self.assertEqual(r3["seq"], 2)
        self.assertFalse(req3.request_projection_state[OUTPUT_PROTOCOL_EXPECT_VOICE_KEY])
        self._complete_turn(turn_id=t3, speech="收到啦！", raw='<line emotion="happy">收到啦！</line>')

        # Turn 4: voice back ON in same generation -> seq=3, zero source_id collision
        _, u4 = self._begin_user_turn("回到书桌继续语音聊")
        req4 = _make_request(current_user_source_id=u4)
        r4 = publish_output_protocol_snapshot(
            engine, req4, _make_env(client_mode=ClientMode.DESKTOP_PET, voice_output=True)
        )
        self.assertTrue(r4["written"])
        self.assertEqual(r4["seq"], 3)

        entries = self._output_protocol_entries()
        self.assertEqual(len(entries), 3)
        self.assertIn("语音双文本模式", entries[0].semantic_text)
        self.assertIn("<say>", entries[0].semantic_text)
        self.assertIn("纯文字模式", entries[1].semantic_text)
        self.assertIn("语音双文本模式", entries[2].semantic_text)

    def test_visibility_shared_across_client_modes_but_isolated_across_generations_and_namespaces(self):
        system_a = self.manager._get_system(profile_user_id="owner", session_id="sess_a", character_pack_id="cecilia")
        system_b = self.manager._get_system(profile_user_id="owner", session_id="sess_b", character_pack_id="cecilia")
        scope_a = bookmark_scope_key(system_a.namespace)
        scope_b = bookmark_scope_key(system_b.namespace)
        src = f"{OUTPUT_PROTOCOL_PREFIX}1:{scope_a}:1"

        # Same namespace & generation: visible to BOTH desktop_pet and qq_text
        self.assertTrue(instructions_visible([src], generation=1, client_mode="desktop_pet", bookmark_scope=scope_a))
        self.assertTrue(instructions_visible([src], generation=1, client_mode="qq_text", bookmark_scope=scope_a))
        # Different generation (after compaction): hidden
        self.assertFalse(instructions_visible([src], generation=2, client_mode="desktop_pet", bookmark_scope=scope_a))
        # Different namespace (fork / another session): hidden
        self.assertFalse(instructions_visible([src], generation=1, client_mode="desktop_pet", bookmark_scope=scope_b))

    def test_legacy_json_history_triggers_one_time_text_switch_snapshot(self):
        engine = _FakeEngine(self.manager)
        # Simulate pre-upgrade assistant turn persisted as legacy JSON
        t0, _ = self._begin_user_turn("升级前的旧对话")
        self._complete_turn(
            turn_id=t0,
            speech="旧回复",
            raw='{"emotion":"happy","speech":"旧回复"}',
        )

        # First turn after upgrade in pure text mode -> emits one-time text switch snapshot!
        t1, u1 = self._begin_user_turn("升级后的第一句")
        req1 = _make_request(current_user_source_id=u1)
        r1 = publish_output_protocol_snapshot(engine, req1, _make_env(voice_output=False))
        self.assertTrue(r1["written"])
        self.assertEqual(r1["seq"], 1)
        self.assertIn("<line emotion=", self._output_protocol_entries()[0].semantic_text)
        self._complete_turn(turn_id=t1, speech="新回复", raw='<line emotion="happy">新回复</line>')

        # Second turn after upgrade -> anchored, writes nothing
        _, u2 = self._begin_user_turn("升级后的第二句")
        req2 = _make_request(current_user_source_id=u2)
        r2 = publish_output_protocol_snapshot(engine, req2, _make_env(voice_output=False))
        self.assertFalse(r2["written"])
        self.assertEqual(r2["reason"], "matches_anchor")

    def test_verbatim_line_provider_projection_and_clean_semantic_journal(self):
        raw = '<line emotion="happy" style="優しく">欢迎回来！<say>おかえりなさい！</say></line>'
        self.assertEqual(project_assistant_history_content(raw), raw)

        t1, _ = self._begin_user_turn("我回来啦")
        self._complete_turn(turn_id=t1, speech="欢迎回来！", raw=raw)

        proj = self.manager.build_context_surface(
            provider_profile="openai_chat",
            tool_instruction_client_mode="desktop_pet",
            **self.scope,
        )
        self.assertTrue(proj["ok"], proj)
        assistant_msgs = [
            msg for msg in proj.get("history_messages", [])
            if isinstance(msg, dict) and msg.get("role") == "assistant"
        ]
        self.assertEqual(len(assistant_msgs), 1)
        self.assertEqual(assistant_msgs[0]["content"], raw)

        system = self.manager._get_system(**self.scope)
        entries = list(system.store.list_prompt_visible_entries(namespace=system.namespace))
        assistant_journal = [
            e.semantic_text
            for e in entries
            if _is_dialogue(
                e.kind,
                e.origin.value,
                e.compatibility_role,
                e.turn_role.value if e.turn_role else "",
            )
            and e.origin.value == "assistant"
        ]
        self.assertEqual(assistant_journal, ["欢迎回来！"])
        self.assertNotIn("<line", assistant_journal[0])
        self.assertNotIn("<say>", assistant_journal[0])
        # Verify an OUTPUT_PROTOCOL_KIND entry is strictly excluded from journal dialogues
        self.assertFalse(_is_dialogue(OUTPUT_PROTOCOL_KIND, "environment", OUTPUT_PROTOCOL_KIND, "intermediate"))

    def test_compaction_resets_protocol_anchor_for_next_generation_request(self):
        self.manager._memory_config = replace(
            self.manager._memory_config, compaction_request_mode="independent"
        )
        engine = _FakeEngine(self.manager)
        # Generation 0: switch to voice ON and build enough history for compaction
        for idx in range(3):
            tid, uid = self._begin_user_turn(f"对话 {idx}")
            req = _make_request(current_user_source_id=uid)
            rec = publish_output_protocol_snapshot(engine, req, _make_env(voice_output=True))
            if idx == 0:
                self.assertTrue(rec["written"])
            else:
                self.assertFalse(rec["written"])
            speech = ("较长的历史对话正文。" * 80).rstrip() if idx == 0 else f"回复 {idx}。"
            raw = f'<line emotion="happy" style="優しく">{speech}<say>こんにちは！</say></line>'
            self._complete_turn(turn_id=tid, speech=speech, raw=raw)

        system = self.manager._get_system(**self.scope)
        gen_before = int(system.store.get_conversation_generations(namespace=system.namespace)[0])
        capture_test_chat_snapshot(system, input_tokens=system.config.tool_card_input_token_trigger)
        compacted = self.manager.compact_due_sync(provider_profile="openai", **self.scope)
        self.assertTrue(compacted.get("ok"), compacted)
        gen_after = int(system.store.get_conversation_generations(namespace=system.namespace)[0])
        self.assertGreater(gen_after, gen_before)
        # Compaction transcript must see only clean display speech, never <line>/<say> or switch notice
        self.summary_model.call_memcore_json.assert_called_once()
        transcript = self.summary_model.call_memcore_json.call_args.kwargs["user_prompt"]
        self.assertNotIn("<line", transcript)
        self.assertNotIn("<say>", transcript)
        self.assertNotIn("输出协议切换", transcript)

        # First request in new generation with voice STILL ON -> automatically writes a fresh snapshot
        _, u_new = self._begin_user_turn("压缩后的第一句")
        req_new = _make_request(current_user_source_id=u_new)
        rec_new = publish_output_protocol_snapshot(engine, req_new, _make_env(voice_output=True))
        self.assertTrue(rec_new["written"])
        self.assertEqual(rec_new["compaction_generation"], gen_after)
        self.assertEqual(rec_new["seq"], 1)

    def test_transient_turn_uses_ephemeral_snapshot_without_writing_memcore(self):
        engine = _FakeEngine(self.manager)
        req = _make_request(current_user_source_id="", current_input_transient=True)
        receipt = publish_output_protocol_snapshot(engine, req, _make_env(voice_output=True))
        self.assertFalse(receipt["written"])
        self.assertEqual(receipt["reason"], "no_turn_anchor")
        self.assertIn("语音双文本模式", req.request_projection_state[EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY])
        self.assertEqual(self._output_protocol_entries(), [])

    def test_working_agent_skips_output_protocol_anchoring(self):
        engine = _FakeEngine(self.manager)
        req = _make_request(agent_config=SimpleNamespace(name="worker"))
        receipt = publish_output_protocol_snapshot(engine, req, _make_env(voice_output=True))
        self.assertFalse(receipt["written"])
        self.assertEqual(receipt["reason"], "working_agent_skipped")

    def test_voice_provider_switch_changes_fingerprint(self):
        engine = _FakeEngine(self.manager)
        req = _make_request()
        env = _make_env(voice_output=True)
        with patch(
            "companion_v01.prompts.context.output_protocol.character_speech_policy",
            return_value={"language": "日语", "style_mode": "description"},
        ):
            spec_irodori = resolve_output_protocol(engine, req, env)
        with patch(
            "companion_v01.prompts.context.output_protocol.character_speech_policy",
            return_value={
                "language": "日语",
                "default_style": "gentle",
                "styles": {
                    "gentle": {"profile_id": "p1", "description": "温柔"},
                    "happy": {"profile_id": "p2", "description": "开心"},
                },
            },
        ):
            spec_gsv = resolve_output_protocol(engine, req, env)
        self.assertNotEqual(spec_irodori.fingerprint, spec_gsv.fingerprint)
        self.assertIn("gentle（温柔）", spec_gsv.snapshot_text)
        self.assertIn("不超过 80 字符", spec_irodori.snapshot_text)


if __name__ == "__main__":
    unittest.main()
