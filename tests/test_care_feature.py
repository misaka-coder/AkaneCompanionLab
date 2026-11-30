"""Care is an explicit optional turn participant, not an engine-discovery layer."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_v01.care.feature import CareFeature
from companion_v01.care.runtime import CareModulePort
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.conversation.private.scope import PrivateTurnScope


def context(mode):
    return ClientProtocolContext(requested_mode=mode, effective_mode=mode)


class CareFeatureTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Mock()
        self.runtime.settle_turn.return_value = {"energy": 9}
        self.feature = CareFeature(module=CareModulePort(True, self.runtime), resources=None)
        self.kwargs = dict(scope=None, profile_user_id="master", character_pack_id="cecilia", now_ts=1)
        self.qq = context(ClientMode.QQ_TEXT)
        self.desktop = context(ClientMode.DESKTOP_PET)

    def test_disabled_module_never_touches_runtime_or_resources(self):
        feature = CareFeature(module=CareModulePort(False, self.runtime), resources=object())
        output = {"speech": "hi", "state_request": {"affinity": 1}, "care_state": {"coins": 99}}
        payload = feature.prepare_turn({"message": "hi", "desktop_care": {"coins": 99}}, self.qq, **self.kwargs)
        feature.settle_turn(output, self.qq, **self.kwargs)
        self.assertEqual(payload, {"message": "hi"})
        self.assertEqual(output, {"speech": "hi"})
        self.assertEqual(self.runtime.mock_calls, [])
        self.assertFalse(feature.enabled_for_context(character_pack_id="cecilia", client_context=self.desktop))

    def test_service_role_never_reads_or_settles_character_wallet(self):
        kwargs = {**self.kwargs, "character_pack_id": "service:shopkeeper:cecilia"}
        output = {"speech": "hi", "state_request": {"affinity": 1}}
        before = deepcopy(output)
        prepared = self.feature.prepare_turn({"care_state": {"coins": 10}}, self.qq, **kwargs)
        self.feature.settle_turn(output, self.qq, **kwargs)
        self.assertEqual(prepared, {})
        self.assertEqual(output, before)
        self.assertEqual(self.runtime.mock_calls, [])

    def test_skipped_terminal_flags_leave_output_and_store_untouched(self):
        for flag in ("_transient_final_failure", "_deliberate_silence", "_notification_suppressed"):
            with self.subTest(flag=flag):
                output = {flag: True, "state_request": {"affinity": 4}}
                before = deepcopy(output)
                self.feature.settle_turn(output, self.qq, **self.kwargs)
                self.assertEqual(output, before)
        self.runtime.settle_turn.assert_not_called()

    def test_absent_client_does_not_settle(self):
        self.feature.settle_turn({"state_request": {"affinity": 1}}, None, **self.kwargs)
        self.runtime.settle_turn.assert_not_called()

    def test_scope_is_supplied_per_call_not_captured_by_component(self):
        shared = PrivateTurnScope(SimpleNamespace(master_qq="123"), "master", "desktop-one", "cecilia", "desktop", True)
        with patch.object(self.feature, "_load_desktop_care_config", return_value={"enabled": True}):
            self.feature.settle_turn({}, self.desktop, **{**self.kwargs, "scope": shared}, payload={"user_id": "desktop-one"})
            first = self.runtime.settle_turn.call_args.kwargs
            self.feature.settle_turn({}, self.desktop, **self.kwargs, payload={"user_id": "guest-desktop"})
            second = self.runtime.settle_turn.call_args.kwargs
        self.assertEqual((first["conversation_id"], first["relation_user_id"], first["shared_body"]), ("master", "qq:123", True))
        self.assertEqual(second["conversation_id"], 'desktop:["master","guest-desktop"]')
        self.assertEqual((second["relation_user_id"], second["shared_body"]), ("master", False))

    def test_qq_settlement_preserves_actor_event_and_consumed_tier(self):
        pending = {"id": "tier-one"}
        output = {"state_request": {"affinity": 2}}
        self.feature.settle_turn(output, self.qq, **self.kwargs,
            payload={"user_id": "group-1", "qq_delivery_context": {"user_id": 987},
                     "desktop_care": {"pending_tier_event": pending}}, event_id="source-1")
        self.runtime.settle_turn.assert_called_once_with(
            profile_user_id="master", character_pack_id="cecilia", conversation_id="group-1",
            relation_user_id="qq:987", client_mode="qq_text", shared_body=False,
            energy_cost=1, coin_reward=1, affinity_delta=2,
            event_id="source-1", consumed_tier_event=pending, now_ms=1000)
        self.assertEqual(output["care_state"], {"energy": 9})

    def test_desktop_turn_kind_costs_are_still_character_owned(self):
        for turn_kind, expected in (("desktop_pet_chat", 3), ("desktop_pet_proactive", 4), ("desktop_pet_care_feed", 0)):
            with self.subTest(turn_kind=turn_kind), patch.object(self.feature, "_load_desktop_care_config",
                    return_value={"enabled": True, "decay": {"energy_per_reply": 3, "energy_per_proactive": 4}}):
                self.feature.settle_turn({}, self.desktop, **self.kwargs, payload={"turn_kind": turn_kind})
                self.assertEqual(self.runtime.settle_turn.call_args.kwargs["energy_cost"], expected)
                self.assertEqual(self.runtime.settle_turn.call_args.kwargs["coin_reward"], 0)

    def test_settlement_failure_retains_original_safe_error(self):
        self.runtime.settle_turn.side_effect = OSError("private path")
        output = {"speech": "hi"}
        self.feature.settle_turn(output, self.qq, **self.kwargs)
        self.assertEqual(output, {"speech": "hi", "care_state_error": "care_settlement_failed"})

    def test_prepare_failure_keeps_unrelated_payload_content(self):
        self.runtime.snapshot_for_client.side_effect = OSError("fixture failure")
        payload = {"message": "hi"}
        self.assertEqual(self.feature.prepare_turn(payload, self.qq, **self.kwargs), payload)

    def test_snapshot_exceptions_cannot_promote_client_values_to_host_prompt(self):
        from companion_v01.prompts.context.desktop import build_turn_extra_user_context
        for client in (self.desktop, self.qq):
            with self.subTest(client=client.effective_mode):
                payload = {"message": "keep this message", "user_id": "session-one", "extra_context": "keep context",
                           "desktop_care": {"hunger": 97, "energy": 96, "affection": 95}, "care_state": {"coins": 456789}}
                before = deepcopy(payload)
                self.runtime.reset_mock()
                self.runtime.snapshot_for_client.side_effect = OSError("private/path token=do-not-log")
                with patch.object(self.feature, "build_desktop_care_snapshot", side_effect=OSError("private/path token=do-not-log")), self.assertLogs("akane.engine", level="WARNING") as captured:
                    prepared = self.feature.prepare_turn(payload, client, **self.kwargs)
                self.assertEqual(prepared, {"message": "keep this message", "user_id": "session-one", "extra_context": "keep context"})
                self.assertEqual(payload, before)
                prompt = build_turn_extra_user_context(prepared, client)
                self.assertEqual(prompt, "keep context")
                self.assertNotIn("宿主当前值", prompt)
                self.assertNotIn("private/path", "\n".join(captured.output))
                self.assertNotIn("do-not-log", "\n".join(captured.output))
                if client is self.desktop:
                    self.runtime.sync_from_client.assert_not_called()
                self.runtime.settle_turn.assert_not_called()

    def test_missing_snapshot_clears_both_client_fields_for_qq_and_desktop(self):
        from companion_v01.prompts.context.desktop import build_turn_extra_user_context
        payload = {"message": "hi", "desktop_care": {"hunger": 97}, "care_state": {"coins": 12}}
        for client in (self.qq, self.desktop):
            for missing in (None, [], "unavailable"):
                with self.subTest(mode=client.effective_mode, missing=missing):
                    self.runtime.snapshot_for_client.return_value = missing
                    with patch.object(self.feature, "build_desktop_care_snapshot", return_value=missing):
                        prepared = self.feature.prepare_turn(payload, client, **self.kwargs)
                    self.assertEqual(prepared, {"message": "hi"})
                    self.assertEqual(build_turn_extra_user_context(prepared, client), "")

    def test_character_care_disabled_clears_client_fields_without_state_reads(self):
        with patch.object(self.feature, "_load_desktop_care_config", return_value={"enabled": False}):
            prepared = self.feature.prepare_turn({"message": "hi", "desktop_care": {"hunger": 97}, "care_state": {"coins": 12}}, self.desktop, **self.kwargs)
        self.assertEqual(prepared, {"message": "hi"})
        self.assertEqual(self.runtime.mock_calls, [])

    def test_success_after_snapshot_failure_and_session_switch_uses_only_current_snapshot(self):
        from companion_v01.prompts.context.desktop import build_turn_extra_user_context
        for client in (self.desktop, self.qq):
            with self.subTest(mode=client.effective_mode):
                payload = {"message": "hi", "user_id": "old-session", "desktop_care": {"hunger": 97}}
                snapshots = [OSError("fixture"), {"hunger": 42, "energy": 41, "affection": 40}]
                if client is self.desktop:
                    snapshots[1] = {"snapshot": snapshots[1]}
                with patch.object(self.feature, "build_desktop_care_snapshot", side_effect=snapshots) as desktop_snapshot:
                    self.runtime.snapshot_for_client.side_effect = list(snapshots)
                    first = self.feature.prepare_turn(payload, client, **self.kwargs)
                    self.assertNotIn("desktop_care", first)
                    payload["user_id"] = "new-session"
                    prepared = self.feature.prepare_turn(payload, client, **self.kwargs)
                    self.assertEqual(prepared["desktop_care"], {"hunger": 42, "energy": 41, "affection": 40})
                    prompt = build_turn_extra_user_context(prepared, client)
                    self.assertIn("宿主当前值", prompt)
                    self.assertNotIn("97", prompt)
                    called = desktop_snapshot if client is self.desktop else self.runtime.snapshot_for_client
                    self.assertEqual(called.call_args.kwargs["session_id" if client is self.desktop else "conversation_id"], "new-session")

    def test_disabled_service_and_repeated_prepare_never_invent_host_state(self):
        from companion_v01.prompts.context.desktop import build_turn_extra_user_context
        for client in (self.desktop, self.qq):
            for disabled, character in ((True, "cecilia"), (False, "service:shopkeeper:cecilia")):
                with self.subTest(mode=client.effective_mode, disabled=disabled):
                    runtime = Mock()
                    feature = CareFeature(module=CareModulePort(not disabled, runtime), resources=None)
                    prepared = {"message": "hi", "extra_context": "keep", "desktop_care": {"hunger": 97}, "care_state": {"energy": 96}}
                    for _ in range(2):
                        prepared = feature.prepare_turn(prepared, client, **{**self.kwargs, "character_pack_id": character})
                        self.assertEqual(prepared, {"message": "hi", "extra_context": "keep"})
                        self.assertEqual(build_turn_extra_user_context(prepared, client), "keep")
                    self.assertEqual(runtime.mock_calls, [])

    def test_common_sync_and_stream_prepare_render_only_verified_context_after_failure(self):
        from companion_v01.prompts.context.desktop import build_turn_extra_user_context
        from tests.test_turn_mainline_contract import _Harness, _speech_output
        for client in (self.desktop, self.qq):
            for streaming in (False, True):
                with self.subTest(mode=client.effective_mode, streaming=streaming):
                    harness = _Harness([_speech_output("正常回复。")], client_mode=client.effective_mode)
                    harness.engine.care_feature = self.feature
                    harness.engine._resolve_client_protocol_context = lambda payload: client
                    seen = []
                    def render(payload, context, **kwargs):
                        result = build_turn_extra_user_context(payload, context, **kwargs)
                        seen.append((dict(payload), result))
                        return result
                    harness.engine._build_turn_extra_user_context = render
                    self.runtime.snapshot_for_client.side_effect = OSError("fixture")
                    with patch.object(self.feature, "build_desktop_care_snapshot", side_effect=OSError("fixture")), patch.object(self.feature, "_load_desktop_care_config", return_value={"enabled": True}):
                        payload = harness.payload(desktop_care={"hunger": 97}, care_state={"coins": 12}, extra_context="keep context")
                        result = harness.run_stream(payload) if streaming else harness.run_sync(payload)
                    self.assertTrue(result)
                    self.assertEqual(len(harness.script.generation_kwargs), 1)
                    self.assertEqual(len(seen), 1)
                    self.assertEqual(seen[0][1], "keep context")
                    self.assertNotIn("desktop_care", seen[0][0])
                    self.assertNotIn("care_state", seen[0][0])

    def test_component_can_be_omitted_in_both_shared_entrypoints(self):
        from tests.test_turn_mainline_contract import _Harness, _speech_output
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                harness = _Harness([_speech_output("普通聊天正常。")])
                del harness.engine.care_feature
                result = harness.run_stream(harness.payload()) if streaming else harness.run_sync(harness.payload())
                self.assertTrue(result)
                self.assertEqual(len(harness.rec["apply_care_state_request"].calls), 0)
                self.assertEqual(len(harness.script.generation_kwargs), 1)

    def test_omitted_component_never_promotes_client_state_in_four_turn_paths(self):
        from companion_v01.prompts.context.desktop import build_turn_extra_user_context
        from tests.test_turn_mainline_contract import _Harness, _speech_output
        for client in (self.desktop, self.qq):
            for streaming in (False, True):
                for absent in (True, False):
                    with self.subTest(mode=client.effective_mode, streaming=streaming, absent=absent):
                        harness = _Harness([_speech_output("正常回复。")], client_mode=client.effective_mode)
                        if absent:
                            del harness.engine.care_feature
                        else:
                            harness.engine.care_feature = None
                        harness.engine._resolve_client_protocol_context = lambda payload: client
                        seen = []
                        def render(payload, context, **kwargs):
                            result = build_turn_extra_user_context(payload, context, **kwargs)
                            seen.append((dict(payload), result))
                            return result
                        harness.engine._build_turn_extra_user_context = render
                        payload = harness.payload(desktop_care={"hunger": 97}, care_state={"coins": 12},
                                                  extra_context="keep context")
                        before = deepcopy(payload)
                        with patch("companion_v01.care.runtime.CareRuntimeStore", side_effect=AssertionError("no store")):
                            result = harness.run_stream(payload) if streaming else harness.run_sync(payload)
                        self.assertTrue(result)
                        self.assertEqual(payload, before)
                        self.assertEqual(len(harness.script.generation_kwargs), 1)
                        self.assertEqual(len(seen), 1)
                        self.assertEqual(seen[0][1], "keep context")
                        self.assertNotIn("desktop_care", seen[0][0])
                        self.assertNotIn("care_state", seen[0][0])
                        self.assertEqual(len(harness.rec["apply_care_state_request"].calls), 0)

    def test_omitted_component_public_adapters_report_disabled_without_constructing_store(self):
        from companion_v01.engine import AkaneMemoryEngine
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        with patch("companion_v01.care.runtime.CareRuntimeStore", side_effect=AssertionError("no store")):
            self.assertEqual(engine.care_feature_status()["reason"], "not_configured")
            self.assertFalse(engine.care_enabled_for_context(character_pack_id="cecilia", client_context=self.desktop))
            self.assertEqual(engine.build_desktop_care_snapshot(profile_user_id="master", character_pack_id="cecilia")["status"], "disabled")
            self.assertEqual(engine.manage_desktop_care_action(profile_user_id="master", character_pack_id="cecilia", action="feed")["status"], "disabled")


if __name__ == "__main__":
    unittest.main()
