"""Music composition has no engine back-reference or render-time writes."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.music.feature import MusicFeature
from companion_v01.music.models import MusicTurnContext
from companion_v01.music.context import MusicContextAssembler
from companion_v01.music.models import MusicControl
from companion_v01.prompts.context.activity import build_desktop_activity_prompt
from companion_v01.prompts.context.desktop import build_turn_extra_user_context
from companion_v01.engine import AkaneMemoryEngine
from tests.test_music_context import _InMemoryStore
from tests.test_desktop_activity_runtime_contract import _desktop_context, _qq_context
from tests.test_turn_mainline_contract import _Harness, _speech_output, _tool_round_output


def payload(**activity):
    return {"user_id": "session", "real_user_id": "owner", "desktop_activity": {
        "type": "audio_playback", "title": "窗边的歌", "artist": "歌手", "source_id": "audio_001",
        "status": "running", "progress_seconds": 42, **activity}}


class MusicFeatureTests(unittest.TestCase):

    def test_http_preparation_keeps_identity_and_missing_component_is_unavailable(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from companion_v01.routes.desktop_pet import build_desktop_pet_router
        calls = []
        input_activity = payload()["desktop_activity"]
        music = SimpleNamespace(prepare_timeline=lambda **kwargs: calls.append(kwargs) or {
            "ok": True, "timeline": {"status": "ready"}})
        engine = SimpleNamespace(music_feature=music)
        app = FastAPI()
        app.include_router(build_desktop_pet_router(
            engine=engine, config_module=SimpleNamespace(),
            runtime_metrics=SimpleNamespace(observe_request=lambda *args, **kwargs: None),
            log_event=lambda *args, **kwargs: None,
            resolve_identity_from_query=lambda request: ("query", "query-owner"),
            resolve_identity_from_payload=lambda payload: ("session", "owner")))
        with TestClient(app) as client:
            response = client.post("/desktop-pet/music-timeline/prepare", json={"activity": input_activity})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["ok"])
            self.assertEqual(calls, [{"profile_user_id": "owner", "session_id": "session", "activity": input_activity}])
            engine.music_feature = None
            missing = client.post("/desktop-pet/music-timeline/prepare", json={"activity": input_activity})
            self.assertEqual(missing.json()["error"], "timeline_service_unavailable")
            self.assertEqual(len(calls), 1)
    def setUp(self):
        self.store = _InMemoryStore()
        self.addCleanup(self.store.close)
        self.music = MusicFeature(store=self.store, materials=None, caller=None, background_tasks=None)
        self.music.timeline = Mock()
        self.music.timeline.build_prompt_projection.return_value = "【当前音乐位置】\n- 此刻的词句。"

    def test_render_prepared_facts_repeatedly_has_no_work_or_writes(self):
        data = payload()
        assembler = MusicContextAssembler(store=self.store)
        self.music._assembler = Mock(wraps=assembler)
        facts = self.music.prepare_turn(data, _desktop_context())
        self.music.timeline.prepare_timeline.assert_called_once_with(
            profile_user_id="owner", session_id="session", activity=data["desktop_activity"])
        self.music._assembler.assemble.assert_called_once()
        first = build_turn_extra_user_context(data, _desktop_context(), music_context=facts)
        for _ in range(5):
            self.assertEqual(build_turn_extra_user_context(data, _desktop_context(), music_context=facts), first)
        self.assertEqual(self.music.timeline.prepare_timeline.call_count, 1)
        self.assertEqual(self.music.timeline.build_prompt_projection.call_count, 1)
        self.assertEqual(self.music._assembler.assemble.call_count, 1)
        self.assertIn("此刻的词句", first)

    def test_external_media_lyrics_and_non_audio_never_start_transcription(self):
        for change in ({"source_kind": "system_media"}, {"lyric_current": "前端同步歌词"},
                       {"type": "video_playback"}, {"type": "media_playback"}, {"type": "audio_recommendations"}):
            with self.subTest(change=change):
                facts = self.music.prepare_turn(payload(**change), _desktop_context())
                self.assertEqual(facts.timeline_prompt, "")
        self.music.timeline.prepare_timeline.assert_not_called()
        self.music.timeline.build_prompt_projection.assert_not_called()

    def test_non_desktop_and_without_audio_do_not_construct_history(self):
        for context in (_qq_context(), _desktop_context(with_audio=False), None):
            self.assertEqual(self.music.prepare_turn(payload(), context), MusicTurnContext())
        self.assertIsNone(self.music._assembler)
        self.music.timeline.prepare_timeline.assert_not_called()

    def test_idle_only_reads_timeline_while_paused_still_prepares(self):
        self.music.prepare_turn(payload(status="ready", progress_seconds=0), _desktop_context())
        self.music.timeline.prepare_timeline.assert_not_called()
        self.music.timeline.build_prompt_projection.assert_called_once()
        self.music.prepare_turn(payload(status="paused", progress_seconds=0), _desktop_context())
        self.assertEqual(self.music.timeline.prepare_timeline.call_count, 1)

    def test_preparation_failure_preserves_original_optional_projection(self):
        self.music.timeline.prepare_timeline.side_effect = RuntimeError("optional worker unavailable")
        facts = self.music.prepare_turn(payload(), _desktop_context())
        self.assertIn("此刻的词句", facts.timeline_prompt)

    def test_component_owns_single_timeline_and_existing_runner_callbacks(self):
        runner, files, caller = object(), object(), object()
        music = MusicFeature(store=self.store, materials=files, caller=caller, background_tasks=runner)
        self.assertIs(music.timeline.background_tasks, runner)
        with patch("companion_v01.music.feature.prepare_timeline_vocals"):
            # partials are bound to the real helpers at construction, not hidden engine methods.
            self.assertEqual(music.timeline.vocal_preparer.args, (caller, files))
            self.assertEqual(music.timeline.transcriber.args, (caller, files))
        self.assertIsNone(music._assembler)
        self.assertNotIn(MusicControl.PLAY, music._controls(""))

    def test_tool_rounds_reuse_one_initial_music_context(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                self.music.timeline.reset_mock()
                harness = _Harness([_tool_round_output("检查一下。", "load_images", "call-1"), _speech_output("好了。")])
                engine = harness.engine
                engine.music_feature = self.music
                engine._resolve_client_protocol_context = lambda _: _desktop_context()
                del engine._build_turn_extra_user_context  # Exercise the real pure renderer bridge.
                run = harness.run_stream if streaming else harness.run_sync
                run(harness.payload(desktop_activity=payload()["desktop_activity"]))
                self.assertEqual(self.music.timeline.prepare_timeline.call_count, 1)
                self.assertEqual(len(harness.script.generation_kwargs), 2)
                contexts = [call["extra_user_context"] for call in harness.script.generation_kwargs]
                self.assertTrue(contexts[1].startswith(contexts[0] + "\n\n"))
                self.assertEqual(contexts[1].count("【当前音乐位置】"), 1)
                self.assertIn("此刻的词句", contexts[0])

    def test_no_music_component_keeps_ordinary_chat_tools_and_finalization(self):
        for streaming in (False, True):
            harness = _Harness([_tool_round_output("检查一下。", "load_images", "call-1"), _speech_output("好了。")])
            harness.engine.music_feature = None
            run = harness.run_stream if streaming else harness.run_sync
            run(harness.payload())
            self.assertEqual(len(harness.script.generation_kwargs), 2)
            self.assertEqual(len(harness.rec["record_memcore_tool_batch"].calls), 1)
            self.assertFalse(hasattr(AkaneMemoryEngine, "_get_desktop_music_timeline_service"))
            self.assertFalse(hasattr(AkaneMemoryEngine, "_get_music_context_assembler"))

    def test_missing_timeline_is_clear_without_lazy_fallback_creation(self):
        self.music.timeline = None
        result = self.music.prepare_timeline(profile_user_id="owner", session_id="session", activity={})
        self.assertEqual(result, {"ok": False, "error": "timeline_service_unavailable", "timeline": None})
        self.assertIsNone(self.music.timeline)
