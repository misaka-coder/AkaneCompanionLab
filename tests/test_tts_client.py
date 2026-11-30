from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

from companion_v01.voice.tts.providers import (
    EDGE_TTS_PROVIDER_ID,
    GPT_SOVITS_PROVIDER_ID,
    resolve_character_tts_client,
)
from services.tts_client import GptSovitsTTSClient


class FakeTtsResponse:
    status_code = 200
    content = b"wav-audio"
    headers = {"content-type": "audio/wav"}


class FakeTtsSession:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def post(self, url: str, *, json: dict, timeout: float):  # noqa: A002
        self.calls.append({"url": url, "json": dict(json), "timeout": timeout})
        return FakeTtsResponse()


class GptSovitsTTSClientTests(unittest.TestCase):
    def test_gpt_sovits_client_sends_latency_tuning_parameters(self) -> None:
        session = FakeTtsSession()
        client = GptSovitsTTSClient(
            "http://127.0.0.1:9880",
            session=session,
            timeout_seconds=12,
            streaming_mode=True,
            parallel_infer=True,
            split_bucket=False,
            batch_size=64,
            speed_factor=1.15,
            fragment_interval=0.0,
            text_split_method="cut5",
        )

        result = asyncio.run(
            client.synthesize(
                "你好。",
                voice_profile_id="reimu_main",
                profile={
                    "textLang": "zh",
                    "promptLang": "zh",
                    "mediaType": "wav",
                    "streamingMode": False,
                    "speedFactor": 1.05,
                    "promptText": "主人，今天也要一起努力。",
                    "refAudioPath": r"C:\voices\reimu_ref.wav",
                },
            )
        )

        self.assertEqual(result.audio, b"wav-audio")
        self.assertEqual(result.media_type, "audio/wav")
        self.assertEqual(len(session.calls), 1)
        payload = session.calls[0]["json"]
        self.assertEqual(payload["text"], "你好。")
        self.assertEqual(payload["voice_profile_id"], "reimu_main")
        self.assertEqual(payload["streaming_mode"], False)
        self.assertEqual(payload["parallel_infer"], True)
        self.assertEqual(payload["split_bucket"], False)
        self.assertEqual(payload["batch_size"], 32)
        self.assertEqual(payload["speed_factor"], 1.05)
        self.assertEqual(payload["fragment_interval"], 0.0)
        self.assertEqual(payload["text_split_method"], "cut5")
        self.assertEqual(payload["prompt_text"], "主人，今天也要一起努力。")
        self.assertEqual(payload["ref_audio_path"], r"C:\voices\reimu_ref.wav")

    def test_character_runtime_resolves_each_segment_through_public_service(self) -> None:
        from types import SimpleNamespace
        from companion_v01.voice.tts.service import SynthesizedTTSResult
        preference = {"provider": "gpt_sovits", "profileId": "first"}
        engine = SimpleNamespace(desktop_pet_character_resources=SimpleNamespace(
            build_character_voice_preference=lambda _: dict(preference)))
        calls = []
        async def public_service(**request):
            calls.append(request)
            return SynthesizedTTSResult(b"fixture", "audio/wav", request["voice"]["provider"],
                request["voice"]["profile_id"], "", "", "")
        resolved = resolve_character_tts_client(engine=engine, profile_user_id="master", session_id="desktop", character_pack_id="reimu")
        with patch('companion_v01.voice.tts.providers.synthesize_tts_service', side_effect=public_service):
            self.assertEqual(asyncio.run(resolved.synthesize("第一句")).voice_profile_id, "first")
            preference["profileId"] = "second"
            self.assertEqual(asyncio.run(resolved.synthesize("第二句")).voice_profile_id, "second")
        self.assertEqual([call["voice"]["profile_id"] for call in calls], ["first", "second"])
        self.assertTrue(all(call["context"].character_pack_id == "reimu" for call in calls))

    def test_character_runtime_refuses_edge_when_gpt_sovits_was_requested(self) -> None:
        with patch(
            'companion_v01.voice.tts.providers.resolve_tts_runtime_provider',
            return_value={
                "status": "degraded",
                "reason": "requested_provider_unreachable",
                "requestedProviderId": GPT_SOVITS_PROVIDER_ID,
                "activeProviderId": EDGE_TTS_PROVIDER_ID,
                "voiceProfileId": "reimu_main",
                "client": None,
            },
        ):
            resolved = resolve_character_tts_client(
                engine=object(),
                profile_user_id="master",
                session_id="desktop",
                character_pack_id="reimu",
            )

        self.assertIsNone(resolved)


if __name__ == "__main__":
    unittest.main()
