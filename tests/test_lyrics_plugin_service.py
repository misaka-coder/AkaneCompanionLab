"""Lyrics consume the ordinary program service without a second provider registry."""
import asyncio
from dataclasses import replace
import sys
import tempfile
import threading
import time
import unittest
import httpx
from fastapi import FastAPI
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from akane_plugin import Plugin, CapabilityResult
from companion_v01.instances.profiles import PluginSelection
from companion_v01.music.lyrics.provider import LyricsPluginCaller, DEFAULT_LYRICS_PLUGIN_ID, build_music_lyrics_provider_status
from companion_v01.music.lyrics.service import OnlineLyricsService
from companion_v01.plugins.host.runtime import PluginHost
from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
from companion_v01.plugins.host_services.capabilities import EnginePluginCapabilityProvider
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
from tests.support.plugin_host import FakeDistribution, FakeEntryPoint
from tests.support.plugin_engine import EngineFacade

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/akane_lyrics_syncedlyrics/src"))
from akane_lyrics_syncedlyrics import create_plugin


class LyricsPluginServiceTests(unittest.IsolatedAsyncioTestCase):
    async def setup_service(self, *plugins):
        selections = tuple(PluginSelection(p.manifest.plugin_id, True) for p in plugins)
        def entry_point(plugin):
            def create():
                return plugin
            return FakeEntryPoint(
                plugin.manifest.plugin_id,
                create,
                distribution=FakeDistribution(version=plugin.manifest.plugin_version),
            )
        eps = tuple(entry_point(p) for p in plugins)
        host = PluginHost(selections, entry_points_provider=lambda: eps,
            contribution_policy=TrustedStatefulPluginContributionPolicy())
        status = await host.start()
        self.assertEqual(host.state, "active", status)
        self.addAsyncCleanup(host.stop)
        engine = EngineFacade(PluginCapabilityToolBridge(host))
        caller = LyricsPluginCaller(list_services=engine.plugin_capability_source.list_services,
            call_service=EnginePluginCapabilityProvider(engine).call_service)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        service = OnlineLyricsService(base_dir=tmp.name, provider=caller, clock=lambda: 100)
        context = ToolExecutionContext("owner", "session", int(time.time()), {}, client_mode="desktop_pet", result_consumer="program")
        return host, engine, service, context

    async def resolve(self, service, context, **extra):
        return await service.resolve_lyrics_async(profile_user_id=context.profile_user_id,
            payload={"title": "Song", "artist": "Artist", "trackKey": "track", **extra}, context=context)

    async def test_real_host_service_has_no_model_tool_and_reuses_cache(self):
        host, engine, service, context = await self.setup_service(create_plugin())
        lrc = "[00:01]one\n[00:02]two"
        fn = Mock(return_value=lrc)
        module = SimpleNamespace(search=fn)
        with patch("akane_lyrics_syncedlyrics.importlib.import_module", return_value=module):
            first = await self.resolve(service, context)
            second = await self.resolve(service, context, trackKey="new-track")
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["source"], "syncedlyrics")
        self.assertTrue(second["cached"])
        self.assertEqual(second["trackKey"], "new-track")
        self.assertEqual(first["segments"], second["segments"])
        self.assertEqual(fn.call_count, 1)
        fn.assert_called_once_with("Song Artist", synced_only=True, providers=["NetEase"])
        self.assertNotIn(DEFAULT_LYRICS_PLUGIN_ID + ".service.music_lyrics.v1.search", engine._resolve_tool_handlers())
        self.assertEqual(first["segments"][0]["time_seconds"], 1)

    async def test_another_same_contract_provider_needs_no_music_changes(self):
        plugin = Plugin("example.lyrics")
        @plugin.service("music_lyrics").method(output_schema={"type": "object"})
        def search(query: str, providers: list[str]):
            return {"status": "ready", "reason": "", "lrc": "[00:03]other\n[00:04]provider"}
        _, _, service, context = await self.setup_service(plugin)
        first = await self.resolve(service, context)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["provider"], "example.lyrics")
        self.assertTrue((Path(service.base_dir) / "owner/music/lyrics_cache").is_dir())
        cached = await self.resolve(service, context, trackKey="later")
        self.assertEqual(cached["provider"], "example.lyrics")
        self.assertTrue(cached["cached"])

    async def test_stopped_plugin_preserves_existing_cache_but_no_new_query(self):
        host, _, service, context = await self.setup_service(create_plugin())
        with patch("akane_lyrics_syncedlyrics.importlib.import_module", return_value=SimpleNamespace(search=lambda *a, **k: "[00:01]one\n[00:02]two")):
            self.assertTrue((await self.resolve(service, context))["ok"])
        await host.stop()
        self.assertTrue((await self.resolve(service, context))["cached"])
        missing = await self.resolve(service, context, title="Uncached")
        self.assertEqual((missing["status"], missing["reason"]), ("unavailable", "lyrics_service_unavailable"))

    async def test_dependency_failure_not_found_low_confidence_and_disabled(self):
        _, _, service, context = await self.setup_service(create_plugin())
        with patch("akane_lyrics_syncedlyrics.importlib.util.find_spec", return_value=None):
            missing = await self.resolve(service, context)
        self.assertEqual(missing["reason"], "syncedlyrics_missing")
        self.assertFalse(list(Path(service.base_dir).rglob("*.json")))
        with patch("akane_lyrics_syncedlyrics.importlib.import_module", return_value=SimpleNamespace(search=lambda *a, **k: None)):
            self.assertEqual((await self.resolve(service, context))["status"], "not-found")
        low = await self.resolve(service, context, title="Ambiguous", artist="")
        self.assertEqual(low["status"], "low-confidence")
        service.config_module = SimpleNamespace(MUSIC_ONLINE_LYRICS_ENABLED=False)
        self.assertEqual((await self.resolve(service, context))["status"], "disabled")

    async def test_selected_service_status_not_host_library_presence(self):
        _, engine, _, _ = await self.setup_service(create_plugin())
        services = engine.plugin_capability_source.list_services("music_lyrics")
        status = build_music_lyrics_provider_status(services=services)
        self.assertEqual(status["status"], "ready")
        self.assertEqual(status["serviceProviderId"], DEFAULT_LYRICS_PLUGIN_ID)
        self.assertEqual(build_music_lyrics_provider_status()["status"], "unavailable")
        self.assertEqual(build_music_lyrics_provider_status(SimpleNamespace(MUSIC_ONLINE_LYRICS_ENABLED=False), services=services)["status"], "disabled")

    async def test_real_http_route_reaches_bound_program_service_with_request_identity(self):
        from companion_v01.routes.capabilities import build_capabilities_router
        _, engine, service, _ = await self.setup_service(create_plugin())
        app = FastAPI()
        app.include_router(build_capabilities_router(engine=engine, capability_config_base_dir=service.base_dir))
        calls = Mock(return_value="[00:01]one\n[00:02]two")
        with patch("akane_lyrics_syncedlyrics.importlib.import_module", return_value=SimpleNamespace(search=calls)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
                first = await client.post("/capabilities/music/lyrics", json={"profile_user_id": "user-a",
                    "session_id": "session-a", "title": "Song", "artist": "Artist", "trackKey": "http"})
                second = await client.post("/capabilities/music/lyrics", json={"profile_user_id": "user-b",
                    "session_id": "session-b", "title": "Song", "artist": "Artist", "trackKey": "http-other"})
                refreshed = await client.post("/capabilities/music/lyrics", json={"profile_user_id": "user-a",
                    "session_id": "session-a", "title": "Song", "artist": "Artist", "trackKey": "http-refresh", "forceRefresh": True})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["ok"], first.text)
        self.assertEqual(first.json()["trackKey"], "http")
        self.assertTrue(second.json()["ok"], second.text)
        self.assertFalse(second.json()["cached"])
        self.assertTrue(refreshed.json()["ok"], refreshed.text)
        self.assertFalse(refreshed.json()["cached"])
        self.assertEqual(refreshed.json()["trackKey"], "http-refresh")
        self.assertEqual(calls.call_count, 3)
        self.assertTrue(list((service.base_dir / "user-a").rglob("*.json")))
        self.assertTrue(list((service.base_dir / "user-b").rglob("*.json")))

    async def _delayed_query(self, *, retire=False):
        started, release = threading.Event(), threading.Event()
        plugin = Plugin("example.slow-lyrics")
        @plugin.service("music_lyrics").method(output_schema={"type": "object"})
        async def search(query: str, providers: list[str]):
            started.set()
            if not await asyncio.to_thread(release.wait, 5):
                raise RuntimeError("fixture_release_timeout")
            return {"status": "ready", "reason": "", "lrc": "[00:01]one\n[00:02]two"}
        host, _, service, context = await self.setup_service(plugin)
        task = asyncio.create_task(self.resolve(service, context))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            if retire:
                stop = asyncio.create_task(host.stop())
                await asyncio.sleep(0.02)
            else:
                task.cancel()
            release.set()
            result = await task
            if retire:
                await stop
            self.assertFalse(result["ok"], result)
            self.assertIn(result["reason"], ("lyrics_provider_changed", "lyrics_provider_failed") if retire else ("invocation_cancelled",))
            self.assertFalse(list(Path(service.base_dir).rglob("*.json")))
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_cancel_during_service_does_not_cache_late_result(self):
        await self._delayed_query()

    async def test_retiring_service_does_not_cache_late_result(self):
        await self._delayed_query(retire=True)

    async def test_precancel_no_provider_call_or_cache(self):
        _, _, service, context = await self.setup_service(create_plugin())
        context = replace(context, cancel_requested=lambda: True)
        with patch("akane_lyrics_syncedlyrics.search_lrc") as called:
            result = await self.resolve(service, context)
        self.assertFalse(result["ok"])
        called.assert_not_called()
        self.assertFalse(list(Path(service.base_dir).rglob("*.json")))

    async def test_live_suffix_stripped_and_structured_hints_gated_by_plugin_schema(self):
        from companion_v01.music.lyrics.provider import _normalize_title_for_search

        self.assertEqual(_normalize_title_for_search("倒带 (Live)"), "倒带")
        self.assertEqual(_normalize_title_for_search("倒带（现场版）"), "倒带")
        self.assertEqual(_normalize_title_for_search("晴天 - Live"), "晴天")
        self.assertEqual(_normalize_title_for_search("Stay (Alive)"), "Stay (Alive)")
        self.assertEqual(_normalize_title_for_search("Live"), "Live")

        # 1. Default plugin declares optional title/artist/duration_seconds and receives them.
        _, _, service, context = await self.setup_service(create_plugin())
        captured = {}
        def fake_search_lrc(query, providers, *, title="", artist="", duration_seconds=None):
            captured.update(query=query, providers=providers, title=title, artist=artist, duration_seconds=duration_seconds)
            return {"status": "ready", "reason": "", "lrc": "[00:16.67] 我受够了等待\n[00:25.12] 到底多久"}
        with patch("akane_lyrics_syncedlyrics.search_lrc", side_effect=fake_search_lrc):
            res = await service.resolve_lyrics_async(
                profile_user_id="user-a",
                payload={"trackKey": "t-live", "title": "倒带 (Live)", "artist": "周杰伦", "durationSeconds": 276.44},
                context=context,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(captured["query"], "倒带 周杰伦")
        self.assertEqual(captured["title"], "倒带")
        self.assertEqual(captured["artist"], "周杰伦")
        self.assertAlmostEqual(captured["duration_seconds"], 276.44, places=2)

        # 2. Strict third-party plugin accepting only query+providers does NOT receive extra hint fields.
        strict_seen = {}
        strict_plugin = Plugin("example.strict-lyrics")
        @strict_plugin.service("music_lyrics", version=1).method(
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "providers": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["query", "providers"],
                "additionalProperties": False,
            },
            output_schema={"type": "object"},
        )
        def search(arguments: dict):
            strict_seen.update(arguments)
            return {"status": "ready", "reason": "", "lrc": "[00:01] one\n[00:02] two"}

        _, _, strict_service, strict_ctx = await self.setup_service(strict_plugin)
        strict_res = await strict_service.resolve_lyrics_async(
            profile_user_id="user-a",
            payload={"trackKey": "t-strict", "title": "倒带 (Live)", "artist": "周杰伦", "durationSeconds": 276.44},
            context=strict_ctx,
        )
        self.assertTrue(strict_res["ok"], strict_res)
        self.assertEqual(set(strict_seen.keys()), {"query", "providers"})
        self.assertEqual(strict_seen["query"], "倒带 周杰伦")


if __name__ == "__main__":
    unittest.main()
