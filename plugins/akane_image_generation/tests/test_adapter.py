"""Adapter contract tests against the public SDK; no provider or paid inference."""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from akane_plugin import CapabilityResult, PluginConnectionResult, Result
from akane_image_generation.plugin import ImageGeneration, CAPABILITY_ID, SERVICE_CAPABILITY_ID
from akane_image_generation.types import ImageError, inspect_image


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_gif_parameters_and_artifact_preserve_frames(self):
        stream = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(stream, format="GIF", save_all=True,
            append_images=[Image.new("RGB", (8, 8), "blue")], duration=200, loop=0)
        image = inspect_image(stream.getvalue())
        with tempfile.TemporaryDirectory() as temporary:
            resources = SimpleNamespace(work_directory=AsyncMock(return_value=Path(temporary)))
            connections = SimpleNamespace(resolve=AsyncMock(return_value=PluginConnectionResult(
                True, "configured", base_url="https://example.invalid/v1", api_key="fixture-key", model="fixture")))
            runtime = Mock(generate=AsyncMock(return_value=SimpleNamespace(images=(image,), requested_count=1,
                notices=(), timings={})), aclose=AsyncMock())
            with patch("akane_image_generation.plugin.ImageClient", return_value=runtime):
                result = await ImageGeneration(resources, connections, None).invoke(SERVICE_CAPABILITY_ID,
                    {"prompt": "fixture", "output_format": "gif", "frame_count": 2, "frame_duration_ms": 200}, None)
            self.assertFalse(result.is_error)
            self.assertEqual(runtime.generate.call_args.kwargs["frame_count"], 2)
            self.assertEqual(runtime.generate.call_args.kwargs["frame_duration_ms"], 200)
            artifact = result.content.artifacts[0]
            self.assertEqual(artifact.mime_type, "image/gif")
            self.assertEqual(artifact.path.read_bytes(), stream.getvalue())
            self.assertEqual(result.content.content.content["images"][0],
                {"width": 8, "height": 8, "format": "gif", "frame_count": 2, "duration_ms": 400})

    async def test_gif_compression_rejected_before_connection_or_network(self):
        connections = SimpleNamespace(resolve=AsyncMock())
        result = await ImageGeneration(None, connections, None).invoke(SERVICE_CAPABILITY_ID,
            {"prompt": "fixture", "output_format": "gif", "compression": 90}, None)
        self.assertTrue(result.is_error)
        self.assertEqual(result.reason, "gif_compression_not_supported")
        connections.resolve.assert_not_awaited()

    async def test_success_chooses_followup_before_artifact_finalization(self):
        stream = io.BytesIO()
        Image.new("RGB", (8, 8), "blue").save(stream, format="PNG")
        image = inspect_image(stream.getvalue())
        timings = {key: index for index, key in enumerate(
            ("request_ms", "response_ms", "decode_ms", "cleanup_ms", "total_ms"))}
        for send in (False, True):
            with self.subTest(send_to_user=send), tempfile.TemporaryDirectory() as temporary:
                resources = SimpleNamespace(work_directory=AsyncMock(return_value=Path(temporary)))
                connections = SimpleNamespace(resolve=AsyncMock(return_value=PluginConnectionResult(
                    True, "configured", base_url="https://example.invalid/v1", api_key="test-private",
                    model="fixture")))
                runtime = Mock(generate=AsyncMock(return_value=SimpleNamespace(
                    images=(image,), requested_count=2,
                    notices=("provider_returned_fewer_images", "provider_output_dimensions_changed"),
                    timings=timings)), aclose=AsyncMock())
                adapter = ImageGeneration(resources, connections, None)
                with patch("akane_image_generation.plugin.ImageClient", return_value=runtime):
                    result = await adapter.invoke(SERVICE_CAPABILITY_ID,
                        {"prompt": "fixture", "send_to_user": send, "n": 2}, None)
                self.assertIsInstance(result, Result)
                self.assertFalse(result.is_error)
                self.assertEqual(result.followup, "none" if send else "required")
                self.assertEqual(len(result.content.artifacts), 1)
                draft = result.content.artifacts[0]
                self.assertEqual(draft.send_to_user, send)
                self.assertIn("实际返回少于请求张数", draft.summary)
                self.assertIn("实际尺寸与请求不一致", draft.summary)
                self.assertEqual(draft.path.read_bytes(), image.data)
                value = result.content.content.content
                self.assertEqual(value["timings"], timings)
                self.assertEqual(value["output_count"], 1)
                self.assertIn("provider_returned_fewer_images", value["notices"])
                self.assertNotIn("test-private", str(result))
                runtime.aclose.assert_awaited_once()
                self.assertFalse(adapter._clients)

    async def test_tool_forwards_exact_service_result_without_changing_receipt(self):
        adapter = ImageGeneration(None, None, None)
        original = Result(value={"output_count": 1}, followup="none")
        adapter.services = SimpleNamespace(call_result=AsyncMock(return_value=original))
        args = {"prompt": "fixture", "send_to_user": True}
        self.assertIs(await adapter.invoke(CAPABILITY_ID, args, None), original)
        adapter.services.call_result.assert_awaited_once_with("image_generation", "generate", args)

    async def test_error_keeps_default_followup_and_timings_without_artifacts(self):
        resources = SimpleNamespace(work_directory=AsyncMock())
        connections = SimpleNamespace(resolve=AsyncMock(return_value=PluginConnectionResult(
            True, "configured", base_url="https://example.invalid/v1", api_key="test-private", model="fixture")))
        error = ImageError("remote_completion_unconfirmed")
        error.timings = {"request_ms": 3, "response_ms": 100, "decode_ms": 0, "cleanup_ms": 0, "total_ms": 103}
        runtime = Mock(generate=AsyncMock(side_effect=error), aclose=AsyncMock())
        with patch("akane_image_generation.plugin.ImageClient", return_value=runtime):
            result = await ImageGeneration(resources, connections, None).invoke(
                SERVICE_CAPABILITY_ID, {"prompt": "fixture", "send_to_user": True}, None)
        self.assertIsInstance(result, CapabilityResult)
        self.assertTrue(result.is_error)
        self.assertIsNone(getattr(result, "followup", None))
        self.assertEqual(result.reason, "remote_completion_unconfirmed")
        self.assertFalse(result.content["retryable"])
        self.assertEqual(result.content["timings"], error.timings)
        resources.work_directory.assert_not_awaited()

    async def test_cancellation_is_not_projected_as_success(self):
        connections = SimpleNamespace(resolve=AsyncMock(return_value=PluginConnectionResult(
            True, "configured", base_url="https://example.invalid/v1", api_key="test-private", model="fixture")))
        runtime = Mock(generate=AsyncMock(side_effect=asyncio.CancelledError()), aclose=AsyncMock())
        with patch("akane_image_generation.plugin.ImageClient", return_value=runtime):
            with self.assertRaises(asyncio.CancelledError):
                await ImageGeneration(None, connections, None).invoke(
                    SERVICE_CAPABILITY_ID, {"prompt": "fixture", "send_to_user": True}, None)
        runtime.aclose.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
