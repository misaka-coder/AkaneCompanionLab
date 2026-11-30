"""SDK-only provider tests: no host imports, network or SDK replacements."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from akane_lyrics_syncedlyrics import MAX_LRC_CHARS, create_plugin, search_lrc


class LyricsTests(unittest.TestCase):
    def call(self, search, query="歌曲 歌手", providers=None):
        with patch("akane_lyrics_syncedlyrics.importlib.util.find_spec", return_value=object()), \
             patch("akane_lyrics_syncedlyrics.importlib.import_module", return_value=SimpleNamespace(search=search)):
            return search_lrc(query, providers or ["Lrclib", "NetEase"])

    def test_default_contract_declares_service_without_model_tool(self):
        plugin = create_plugin()
        self.assertEqual(plugin.manifest.plugin_id, "akane.lyrics.syncedlyrics")
        self.assertEqual(plugin.manifest.permissions, ("network.read", "service.provide"))

    def test_exact_query_and_provider_order_are_preserved(self):
        lrc = "[00:01]一\n[00:02]二"
        search = Mock(side_effect=[None, lrc])
        self.assertEqual(self.call(search, providers=["NetEase", "Lrclib"]), {"status": "ready", "reason": "", "lrc": lrc})
        self.assertEqual(
            [call.args + (call.kwargs,) for call in search.call_args_list],
            [
                ("歌曲 歌手", {"synced_only": True, "providers": ["NetEase"]}),
                ("歌曲 歌手", {"synced_only": True, "providers": ["Lrclib"]}),
            ],
        )

    def test_first_provider_hit_short_circuits_and_error_falls_back(self):
        lrc = "[00:01]一\n[00:02]二"
        fast_hit = Mock(return_value=lrc)
        self.assertEqual(self.call(fast_hit, providers=["NetEase", "Lrclib"]), {"status": "ready", "reason": "", "lrc": lrc})
        fast_hit.assert_called_once_with("歌曲 歌手", synced_only=True, providers=["NetEase"])

        fallback = Mock(side_effect=[OSError("first provider down"), lrc])
        self.assertEqual(self.call(fallback, providers=["NetEase", "Lrclib"]), {"status": "ready", "reason": "", "lrc": lrc})
        self.assertEqual(fallback.call_count, 2)

    def test_old_keyword_compatibility_order(self):
        search = Mock(side_effect=[TypeError(), "text"])
        self.assertEqual(self.call(search, providers=["NetEase"])["lrc"], "text")
        self.assertEqual(search.call_args.kwargs, {"allow_plain_format": False, "providers": ["NetEase"]})
        search = Mock(side_effect=[TypeError(), TypeError(), "text"])
        self.assertEqual(self.call(search, providers=["NetEase"])["lrc"], "text")
        self.assertEqual(search.call_args.kwargs, {"providers": ["NetEase"]})

    def test_missing_dependency_is_structured_not_empty_lyrics(self):
        with patch("akane_lyrics_syncedlyrics.importlib.util.find_spec", return_value=None):
            self.assertEqual(search_lrc("query", []),
                {"status": "unavailable", "reason": "syncedlyrics_missing", "lrc": ""})

    def test_empty_is_not_found_and_invalid_is_not_truncated(self):
        for value in (None, ""):
            self.assertEqual(self.call(Mock(return_value=value))["status"], "not-found")
        for value in ([], {}, 1, "x" * (MAX_LRC_CHARS + 1)):
            self.assertEqual(self.call(Mock(return_value=value)),
                {"status": "unavailable", "reason": "lyrics_provider_result_invalid", "lrc": ""})

    def test_error_body_and_provider_prints_do_not_escape(self):
        def search(*args, **kwargs):
            print("private query trace")
            print("private provider trace", file=sys.stderr)
            raise OSError("private endpoint or credential")
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            result = self.call(search)
        self.assertEqual(sink.getvalue(), "")
        self.assertEqual(result, {"status": "unavailable", "reason": "lyrics_provider_failed", "lrc": ""})

    def test_missing_search_is_not_a_false_not_found(self):
        self.assertEqual(self.call(None)["reason"], "syncedlyrics_search_missing")

    def test_verified_netease_rejects_wrong_title_and_covers_and_picks_duration_match(self):
        from akane_lyrics_syncedlyrics import _search_netease_verified, _score_title_match

        class FakeResp:
            def __init__(self, payload):
                self.ok = True
                self._payload = payload

            def json(self):
                return self._payload

        class FakeNetEase:
            API_ENDPOINT_METADATA = "https://example.invalid/search"

            def __init__(self, songs, lyrics_by_id):
                self._songs = songs
                self._lyrics = lyrics_by_id
                self.fetched_ids = []
                self.session = SimpleNamespace(get=lambda *a, **k: FakeResp({"result": {"songs": self._songs}}))

            def get_lrc_by_id(self, track_id):
                self.fetched_ids.append(track_id)
                return SimpleNamespace(synced=self._lyrics.get(str(track_id)))

        # 1. Wrong song "默 (Live)" + wrong artist "蔡依林" must all be rejected for "倒带" / "周杰伦".
        wrong_only = FakeNetEase(
            songs=[
                {"id": 1, "name": "默 (Live)", "artists": [{"name": "李荣浩"}, {"name": "周杰伦"}], "duration": 295000},
                {"id": 2, "name": "倒带", "artists": [{"name": "蔡依林"}], "duration": 265000},
                {"id": 3, "name": "倒带人生", "artists": [{"name": "周杰伦"}], "duration": 270000},
                {"id": 4, "name": "倒带(治愈版)", "artists": [{"name": "周杰伦."}], "duration": 120000},
                {"id": 5, "name": "倒带(原唱：周杰伦)", "artists": [{"name": "孙颖"}], "duration": 250000},
            ],
            lyrics_by_id={"1": "[00:01.00] 默", "2": "[00:01.00] 蔡依林", "4": "[00:01.00] 治愈"},
        )
        self.assertIsNone(_search_netease_verified(
            wrong_only, query="倒带 周杰伦", title="倒带", artist="周杰伦", duration_seconds=276.44
        ))
        self.assertEqual(wrong_only.fetched_ids, [])

        # 2. Skips #0 piano cover and picks closest-duration real match.
        mixed = FakeNetEase(
            songs=[
                {"id": 10, "name": "千里之外 (钢琴版) [原唱: 周杰伦]", "artists": [{"name": "贵族钢琴"}], "duration": 261000},
                {"id": 11, "name": "千里之外", "artists": [{"name": "周杰伦"}, {"name": "费玉清"}], "duration": 210000},
                {"id": 12, "name": "千里之外", "artists": [{"name": "周杰伦"}, {"name": "费玉清"}], "duration": 256400},
            ],
            lyrics_by_id={"11": "[00:01.00] short", "12": "[00:01.00] 屋檐如悬崖"},
        )
        lrc = _search_netease_verified(
            mixed, query="千里之外 周杰伦 费玉清", title="千里之外", artist="周杰伦/费玉清", duration_seconds=256.0
        )
        self.assertEqual(lrc, "[00:01.00] 屋檐如悬崖")
        self.assertEqual(mixed.fetched_ids, ["12"])

        # 3. Short CJK titles must never fuzzy-match unrelated titles.
        self.assertEqual(_score_title_match("枫", "默", ["周杰伦"]), 0.0)
        self.assertGreater(_score_title_match("倒带", "倒带 (Live)", ["周杰伦"]), 0.9)

    def test_verified_lrclib_skips_unsynced_and_picks_exact_duration_match(self):
        from akane_lyrics_syncedlyrics import _search_lrclib_verified

        class FakeResp:
            ok = True

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        tracks = [
            {"id": 1, "trackName": "倒带 周杰伦", "artistName": "GM Lyric", "duration": 276.0, "syncedLyrics": "[00:01.00] wrong"},
            {"id": 2, "trackName": "倒带", "artistName": "周杰伦", "duration": 276.44, "syncedLyrics": ""},
            {"id": 3, "trackName": "倒带", "artistName": "周杰伦", "duration": 220.0, "syncedLyrics": "[00:10.00] studio"},
            {"id": 4, "trackName": "倒带 (Live)", "artistName": "周杰伦", "duration": 276.0, "syncedLyrics": "[00:16.67] 我受够了等待"},
        ]
        provider = SimpleNamespace(
            SEARCH_ENDPOINT="https://example.invalid/lrclib",
            session=SimpleNamespace(get=lambda *a, **k: FakeResp(tracks)),
        )
        lrc = _search_lrclib_verified(
            provider, query="倒带 周杰伦", title="倒带", artist="周杰伦", duration_seconds=276.44
        )
        self.assertEqual(lrc, "[00:16.67] 我受够了等待")

    def test_cjk_variant_bilingual_subtitle_and_tv_size_rejection(self):
        from akane_lyrics_syncedlyrics import (
            _search_lrclib_verified,
            _search_netease_verified,
            _score_artist_match,
            _score_title_match,
        )

        class FakeResp:
            ok = True

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        # Simplified vs Japanese Kanji artist & character CV alias match
        self.assertGreater(_score_artist_match("雨宫天", ["雨宮天"]), 0.95)
        self.assertGreater(_score_artist_match("雨宫天", ["藤宮香織 (CV:雨宮天)"]), 0.8)
        self.assertGreater(_score_artist_match("高桥李依", ["高橋李依"]), 0.95)
        self.assertGreater(_score_title_match("奏(かなで) (想唱的叙事诗)", "奏 (かなで)", ["雨宮天"]), 0.9)
        self.assertEqual(_score_title_match("奏(かなで) (想唱的叙事诗)", "奏 (かなで) ~TV Size Ver.~", ["雨宮天"]), 0.0)

        # NetEase returns only TV Size (110.2s) -> must be rejected when full song is 307s
        tv_only = SimpleNamespace(
            API_ENDPOINT_METADATA="https://example.invalid/netease",
            session=SimpleNamespace(
                get=lambda *a, **k: FakeResp({
                    "result": {
                        "songs": [
                            {"id": 1, "name": "奏 (かなで) ~TV Size Ver.~", "artists": [{"name": "雨宮天"}], "duration": 110200},
                            {"id": 2, "name": "奏 (かなで)", "artists": [{"name": "山谷祥生"}], "duration": 304200},
                        ]
                    }
                })
            ),
            get_lrc_by_id=lambda _id: SimpleNamespace(synced="[00:01.00] tv"),
        )
        self.assertIsNone(_search_netease_verified(
            tv_only,
            query="奏(かなで) (想唱的叙事诗) 雨宫天",
            title="奏(かなで) (想唱的叙事诗)",
            artist="雨宫天",
            duration_seconds=307.0,
        ))

        # Lrclib returns [] for simplified "雨宫天", then title-only fallback hits Japanese "雨宮天"
        seen_queries = []

        def fake_lrclib_get(_url, params=None):
            q = (params or {}).get("q", "")
            seen_queries.append(q)
            if "雨宫天" in q:
                return FakeResp([])
            if q == "奏(かなで)":
                return FakeResp([
                    {"trackName": "奏 (かなで)", "artistName": "スキマスイッチ", "duration": 329.0, "syncedLyrics": "[00:01.00] orig"},
                    {"trackName": "奏 (かなで)", "artistName": "藤宮香織 (CV:雨宮天)", "duration": 307.0, "syncedLyrics": "[00:15.00] 改札の前"},
                    {"trackName": "奏 (かなで)", "artistName": "雨宮天", "duration": 307.3, "syncedLyrics": "[00:15.20] 改札の前つなぐ手と手"},
                ])
            return FakeResp([])

        lrclib = SimpleNamespace(
            SEARCH_ENDPOINT="https://example.invalid/lrclib",
            session=SimpleNamespace(get=fake_lrclib_get),
        )
        lrc = _search_lrclib_verified(
            lrclib,
            query="奏(かなで) (想唱的叙事诗) 雨宫天",
            title="奏(かなで) (想唱的叙事诗)",
            artist="雨宫天",
            duration_seconds=307.0,
        )
        self.assertEqual(lrc, "[00:15.20] 改札の前つなぐ手と手")
        self.assertIn("奏(かなで)", seen_queries)

    def test_plugin_schema_accepts_optional_structured_hints(self):
        from akane_lyrics_syncedlyrics import INPUT_SCHEMA, PLUGIN_VERSION

        plugin = create_plugin()
        self.assertEqual(plugin.manifest.plugin_version, PLUGIN_VERSION)
        props = INPUT_SCHEMA["properties"]
        self.assertIn("title", props)
        self.assertIn("artist", props)
        self.assertIn("duration_seconds", props)
        self.assertEqual(INPUT_SCHEMA["required"], ["query", "providers"])


if __name__ == "__main__":
    unittest.main()
