from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest

from companion_v01.music.lyrics.service import OnlineLyricsService
from companion_v01.music.lyrics.lrc import parse_lrc_segments
from companion_v01.music.lyrics.provider import DEFAULT_ONLINE_LYRICS_PROVIDERS


class OnlineLyricsDesktopContractTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.searches = []
        self.now = 100
        self.lrc = "[00:02.50]第一句测试\n[00:05.00]第二句测试"
        self.service = OnlineLyricsService(
            base_dir=self.root,
            config_module=SimpleNamespace(MUSIC_ONLINE_LYRICS_ENABLED=True),
            search_func=self.search,
            clock=lambda: self.now,
        )
        self.payload = {"trackKey": "track", "title": "测试歌曲", "artist": "测试歌手"}

    def search(self, query, providers):
        self.searches.append(query)
        return self.lrc

    def test_fresh_and_cached_results_use_desktop_timestamps_and_keep_original_fields(self):
        first = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        cached = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(first["ok"])
        self.assertFalse(first["cached"])
        self.assertTrue(cached["cached"])
        self.assertEqual(first["segments"], cached["segments"])
        self.assertEqual(len(self.searches), 1)
        self.assertEqual(first["lineCount"], 2)
        for segment, original in zip(first["segments"], parse_lrc_segments(self.lrc)):
            self.assertEqual(segment, {**original, "time_seconds": original["start"]})

    def test_legacy_cache_is_adapted_without_refetching_or_rewriting(self):
        self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        path = next((self.root / "owner/music/lyrics_cache").glob("*.json"))
        raw = path.read_bytes()
        stored = json.loads(raw)
        self.assertNotIn("time_seconds", stored["segments"][0])
        result = self.service.resolve_lyrics(
            profile_user_id="owner", payload={**self.payload, "trackKey": "new-track-key"},
        )
        self.assertEqual(result["trackKey"], "new-track-key")
        self.assertEqual(result["segments"][0]["time_seconds"], 2.5)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(len(self.searches), 1)

    def test_missing_lyrics_and_provider_failures_remain_empty(self):
        self.lrc = ""
        missing = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertEqual(missing["status"], "not-found")
        self.assertEqual(missing["segments"], [])
        cached = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertEqual(cached["segments"], [])
        self.assertTrue(cached["cached"])

        def failed(query, providers):
            raise RuntimeError("test provider unavailable")

        self.service.search_func = failed
        unavailable = self.service.resolve_lyrics(profile_user_id="other-owner", payload=self.payload)
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertEqual(unavailable["reason"], "lyrics_provider_failed")
        self.assertEqual(unavailable["segments"], [])

    def test_low_confidence_and_other_profiles_keep_their_own_outcomes(self):
        low = self.service.resolve_lyrics(profile_user_id="owner", payload={"title": "unknown"})
        self.assertEqual(low["status"], "low-confidence")
        self.assertEqual(low["segments"], [])
        ready = self.service.resolve_lyrics(profile_user_id="other-owner", payload=self.payload)
        ready["segments"][0]["text"] = "caller mutation"
        cached = self.service.resolve_lyrics(profile_user_id="other-owner", payload=self.payload)
        self.assertEqual(cached["segments"][0]["text"], "第一句测试")

    def test_default_provider_order_prefers_netease_then_lrclib(self):
        self.assertEqual(DEFAULT_ONLINE_LYRICS_PROVIDERS, ("NetEase", "Lrclib"))
        result = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertEqual(result["providers"], ["NetEase", "Lrclib"])

    def test_negative_cache_expires_after_ttl_and_recovers(self):
        self.lrc = ""
        first = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertEqual(first["status"], "not-found")
        self.assertEqual(len(self.searches), 1)

        self.now += 1800
        still_cached = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(still_cached["cached"])
        self.assertEqual(still_cached["status"], "not-found")
        self.assertEqual(len(self.searches), 1)

        self.now += 1800
        self.lrc = "[00:01.00]恢复第一句\n[00:03.00]恢复第二句"
        recovered = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(recovered["ok"])
        self.assertFalse(recovered["cached"])
        self.assertEqual(recovered["segments"][0]["text"], "恢复第一句")
        self.assertEqual(len(self.searches), 2)

        # Positive ready cache remains valid well beyond negative TTL.
        self.now += 86400 * 30
        positive_cached = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(positive_cached["ok"])
        self.assertTrue(positive_cached["cached"])
        self.assertEqual(len(self.searches), 2)

    def test_low_confidence_and_legacy_untimestamped_negative_cache_expire(self):
        self.lrc = "[00:01.00]只有一句"
        first = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertEqual(first["status"], "low-confidence")
        self.assertEqual(first["reason"], "insufficient_synced_lines")
        self.assertEqual(len(self.searches), 1)

        self.now += 301
        self.lrc = "[00:01.00]第一句\n[00:04.00]第二句"
        retried = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(retried["ok"])
        self.assertFalse(retried["cached"])
        self.assertEqual(len(self.searches), 2)

        # Legacy negative cache without timestamps must self-heal instead of locking forever.
        path = next((self.root / "owner/music/lyrics_cache").glob("*.json"))
        legacy_neg = json.loads(path.read_text(encoding="utf-8"))
        legacy_neg["status"] = "not-found"
        legacy_neg["segments"] = []
        legacy_neg.pop("createdAt", None)
        legacy_neg.pop("updatedAt", None)
        path.write_text(json.dumps(legacy_neg, ensure_ascii=False), encoding="utf-8")

        healed = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(healed["ok"])
        self.assertFalse(healed["cached"])
        self.assertEqual(len(self.searches), 3)

    def test_force_refresh_bypasses_cache_and_preserves_existing_cache_on_error(self):
        first = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(first["ok"])
        self.assertEqual(len(self.searches), 1)

        # String "false" must not trigger force refresh.
        still_cached = self.service.resolve_lyrics(
            profile_user_id="owner",
            payload={**self.payload, "forceRefresh": "false"},
        )
        self.assertTrue(still_cached["cached"])
        self.assertEqual(len(self.searches), 1)

        # Transient error during force refresh must return unavailable without wiping ready cache.
        original_search = self.service.search_func
        self.service.search_func = lambda *_: (_ for _ in ()).throw(RuntimeError("network_down"))
        failed = self.service.resolve_lyrics(
            profile_user_id="owner",
            payload={**self.payload, "forceRefresh": True},
        )
        self.assertEqual(failed["status"], "unavailable")
        self.service.search_func = original_search

        preserved = self.service.resolve_lyrics(profile_user_id="owner", payload=self.payload)
        self.assertTrue(preserved["ok"])
        self.assertTrue(preserved["cached"])
        self.assertEqual(preserved["segments"][0]["text"], "第一句测试")

        # Successful force refresh overwrites cache with updated lyrics.
        self.lrc = "[00:01.20]新版第一句\n[00:04.20]新版第二句"
        refreshed = self.service.resolve_lyrics(
            profile_user_id="owner",
            payload={**self.payload, "force_refresh": True},
        )
        self.assertTrue(refreshed["ok"])
        self.assertFalse(refreshed["cached"])
        self.assertEqual(refreshed["segments"][0]["text"], "新版第一句")

    def test_audio_extension_is_stripped_from_local_track_titles(self):
        result = self.service.resolve_lyrics(
            profile_user_id="owner",
            payload={"trackKey": "local-1", "title": "徐佳莹 - 一样的月光.flac"},
        )
        self.assertTrue(result["ok"])
        self.assertEqual(self.searches[-1], "徐佳莹 一样的月光")


if __name__ == "__main__":
    unittest.main()
