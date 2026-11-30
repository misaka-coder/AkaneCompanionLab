"""Behaviour tests for the image transport optimizer.

These cover the properties a caller depends on, not encoder internals: what
survives untouched, what is explicitly reported as changed, and what fails with
a reason instead of silently disappearing.
"""

from __future__ import annotations

import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from companion_v01.materials.references import image_normalize as normalize_module
from companion_v01.materials.references.image_normalize import (
    ImageSource,
    OptimizeFailure,
    OptimizeLimits,
    clear_derived_cache,
    detect_unsupported_container,
    estimate_image_json_bytes,
    image_load_notice,
    limits_from_config,
    optimize_image,
    optimize_set,
    reason_label,
)


def _png(image: Image.Image, **kwargs) -> bytes:
    out = BytesIO()
    image.save(out, format="PNG", **kwargs)
    return out.getvalue()


def _rgb(width: int, height: int, colour=(120, 30, 200)) -> Image.Image:
    return Image.new("RGB", (width, height), colour)


def _text_like(width: int = 900, height: int = 600) -> Image.Image:
    """A flat image with hard edges: what a screenshot's pixels look like."""
    image = Image.new("RGB", (width, height), (250, 250, 250))
    pixels = image.load()
    for y in range(40, height - 40, 24):
        for x in range(40, width - 40):
            if (x // 3) % 7 < 4:
                pixels[x, y] = (20, 20, 20)
    return image


def _gradient(width: int, height: int) -> Image.Image:
    """Smooth tone ramp: compresses like a photograph, unlike noise."""
    image = Image.new("RGB", (width, height))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = (x * 255 // max(1, width), y * 255 // max(1, height), 160)
    return image


def _noise(width: int = 400, height: int = 300) -> Image.Image:
    """High-entropy pixels: incompressible, so budget failures stay genuine."""
    image = Image.new("RGB", (width, height))
    pixels = image.load()
    seed = 12345
    for y in range(height):
        for x in range(width):
            seed = (1103515245 * seed + 12345) & 0x7FFFFFFF
            pixels[x, y] = (seed >> 16 & 0xFF, seed >> 8 & 0xFF, seed & 0xFF)
    return image


class PassthroughTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_small_accepted_image_is_byte_identical(self) -> None:
        data = _png(_rgb(320, 240))
        outcome = optimize_image(data)
        self.assertIsInstance(outcome, type(outcome))
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertEqual(outcome.data, data)
        self.assertEqual(outcome.steps, ("passthrough",))
        self.assertFalse(outcome.reencoded)
        self.assertFalse(outcome.lost_detail)

    def test_gif_is_passed_through_for_first_frame_handling(self) -> None:
        out = BytesIO()
        Image.new("P", (64, 64)).save(out, format="GIF")
        data = out.getvalue()
        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertEqual(outcome.media_type, "image/gif")
        self.assertEqual(outcome.data, data)
        self.assertFalse(outcome.gif_flattened)

    def test_oversized_gif_keeps_the_first_frame_instead_of_the_animation(self) -> None:
        """A GIF past the ceiling must be flattened here, not dropped later.

        model_runtime/requests/images.py replaces an over-budget GIF with an
        "unavailable" notice, so passing the animation through would spend the
        request budget on bytes that never reach the model as a picture.
        """
        ceiling = 128 * 1024
        out = BytesIO()
        _noise(360, 300).save(out, format="GIF")
        data = out.getvalue()
        self.assertGreater(len(data), ceiling)
        limits = OptimizeLimits(max_output_bytes=ceiling, target_output_bytes=ceiling)
        outcome = optimize_image(data, limits=limits)
        self.assertFalse(isinstance(outcome, OptimizeFailure), outcome)
        self.assertNotEqual(outcome.media_type, "image/gif")
        self.assertLessEqual(outcome.output_bytes, ceiling)
        self.assertTrue(outcome.gif_flattened)
        self.assertIn("gif_first_frame", outcome.steps)
        self.assertIn("动画仅保留首帧", outcome.loss_note())

    def test_disallowed_source_format_is_converted(self) -> None:
        data = _png(_rgb(320, 240))
        limits = OptimizeLimits(allowed_output_media_types=("image/webp",))
        outcome = optimize_image(data, limits=limits)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertEqual(outcome.media_type, "image/webp")


class ScreenshotTextTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_flat_text_image_is_never_downgraded_to_jpeg_by_default(self) -> None:
        """A screenshot that fits must not be rewritten as lossy JPEG.

        The optimizer cannot know the picture is a screenshot, so the guarantee
        is structural: the first attempt keeps the working resolution and, when
        it already fits the budget, nothing else is attempted.
        """
        data = _png(_text_like())
        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertNotEqual(outcome.media_type, "image/jpeg")
        if outcome.reencoded:
            self.assertEqual(outcome.media_type, "image/webp")
            self.assertGreaterEqual(outcome.quality, 88)

    def test_resolution_is_not_reduced_when_the_budget_is_already_met(self) -> None:
        data = _png(_text_like(1800, 1200))
        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertFalse(outcome.resampled)
        self.assertEqual((outcome.width, outcome.height), (1800, 1200))


class ExifTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_orientation_six_is_baked_into_pixels(self) -> None:
        image = _rgb(600, 300)
        exif = image.getexif()
        exif[0x0112] = 6  # rotate 90 CW
        out = BytesIO()
        image.save(out, format="JPEG", exif=exif, quality=95)
        data = out.getvalue()

        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertTrue(outcome.exif_baked)
        # 600x300 rotated by 90 degrees becomes 300x600.
        self.assertEqual((outcome.width, outcome.height), (300, 600))
        reopened = Image.open(BytesIO(outcome.data))
        self.assertEqual(reopened.size, (300, 600))
        self.assertEqual(int(reopened.getexif().get(0x0112, 1) or 1), 1)


class TransparencyTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_alpha_is_kept_when_a_format_with_alpha_is_allowed(self) -> None:
        data = _png(Image.new("RGBA", (300, 200), (0, 0, 0, 0)))
        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertFalse(outcome.alpha_flattened)
        self.assertEqual(outcome.media_type, "image/png")

    def test_alpha_loss_is_recorded_when_only_jpeg_is_allowed(self) -> None:
        data = _png(Image.new("RGBA", (2000, 1500), (10, 200, 30, 128)))
        limits = OptimizeLimits(
            allowed_output_media_types=("image/jpeg",),
            target_output_bytes=200 * 1024,
            max_output_bytes=300 * 1024,
        )
        outcome = optimize_image(data, limits=limits)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertEqual(outcome.media_type, "image/jpeg")
        self.assertTrue(outcome.alpha_flattened)
        self.assertIn("透明", outcome.loss_note())

    def test_palette_transparency_is_detected(self) -> None:
        image = Image.new("P", (120, 120))
        image.info["transparency"] = 0
        data = _png(image)
        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertFalse(outcome.alpha_flattened)


class BudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_oversized_output_is_brought_under_the_ceiling(self) -> None:
        # A smooth gradient compresses well, so a 1200x900 input must fit 150 KiB
        # without dropping below the minimum useful size.
        data = _png(_gradient(1200, 900))
        limits = OptimizeLimits(max_output_bytes=150 * 1024, target_output_bytes=100 * 1024)
        outcome = optimize_image(data, limits=limits)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertLessEqual(outcome.output_bytes, 150 * 1024)
        self.assertGreaterEqual(max(outcome.width, outcome.height), 512)

    def test_impossible_budget_fails_with_a_reason(self) -> None:
        data = _png(_noise(600, 480))
        # A 1 KiB ceiling cannot hold even a 512px noise image.
        limits = OptimizeLimits(
            max_output_bytes=1024,
            target_output_bytes=1024,
            max_dimension=0,
        )
        outcome = optimize_image(data, limits=limits)
        self.assertIsInstance(outcome, OptimizeFailure)
        self.assertEqual(outcome.reason, "image_compress_exceeded")
        self.assertTrue(outcome.detail)

    def test_input_ceiling_rejects_before_decoding(self) -> None:
        data = _png(_rgb(64, 64))
        limits = OptimizeLimits(max_input_bytes=64)
        outcome = optimize_image(data, limits=limits)
        self.assertIsInstance(outcome, OptimizeFailure)
        self.assertEqual(outcome.reason, "image_input_size_limit")

    def test_pixel_ceiling_is_reported(self) -> None:
        data = _png(_rgb(600, 600))
        limits = OptimizeLimits(max_pixels=100_000)
        outcome = optimize_image(data, limits=limits)
        self.assertIsInstance(outcome, OptimizeFailure)
        self.assertEqual(outcome.reason, "image_pixel_limit")

    def test_configured_dimension_ceiling_is_applied_when_set(self) -> None:
        data = _png(_text_like(2400, 1600))
        limits = OptimizeLimits(max_dimension=1024)
        outcome = optimize_image(data, limits=limits)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertTrue(outcome.resampled)
        self.assertLessEqual(max(outcome.width, outcome.height), 1024)

    def test_low_gain_keeps_the_original(self) -> None:
        """A re-encode that saves nothing must not replace the pixels."""
        data = _png(_rgb(200, 150))
        outcome = optimize_image(data)
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertEqual(outcome.data, data)


class FailureTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_corrupt_bytes_report_decode_failure(self) -> None:
        outcome = optimize_image(b"not an image at all")
        self.assertIsInstance(outcome, OptimizeFailure)
        self.assertEqual(outcome.reason, "image_decode_failed")

    def test_empty_file_reports_empty(self) -> None:
        outcome = optimize_image(b"")
        self.assertIsInstance(outcome, OptimizeFailure)
        self.assertEqual(outcome.reason, "image_empty")

    def test_heif_container_is_identified_without_a_plugin(self) -> None:
        header = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 16
        self.assertEqual(detect_unsupported_container(header), "image/heif")
        avif = b"\x00\x00\x00\x18ftypavif" + b"\x00" * 16
        self.assertEqual(detect_unsupported_container(avif), "image/avif")
        self.assertEqual(detect_unsupported_container(_png(_rgb(8, 8))), "")

    def test_undecodable_but_recognisable_image_is_forwarded_unverified(self) -> None:
        """A header Pillow rejects must not block a provider that accepts it.

        The old pipeline forwarded bytes untouched, so refusing here would be a
        regression; instead the original is sent and the loss ledger says nothing
        was validated.
        """
        data = _png(_rgb(8, 8))[:29]
        outcome = optimize_image(data, declared_media_type="image/png")
        self.assertFalse(isinstance(outcome, OptimizeFailure))
        self.assertEqual(outcome.data, data)
        self.assertFalse(outcome.decode_verified)
        self.assertEqual(outcome.steps, ("passthrough:undecoded",))
        self.assertFalse(outcome.losses()["decode_verified"])

    def test_unrecognisable_bytes_still_fail(self) -> None:
        outcome = optimize_image(b"not an image at all", declared_media_type="image/png")
        self.assertIsInstance(outcome, OptimizeFailure)
        self.assertEqual(outcome.reason, "image_decode_failed")

    def test_reason_labels_are_human_readable(self) -> None:
        self.assertIn("HEIF", reason_label("image_heif_unsupported"))
        self.assertEqual(reason_label("some_future_code"), "some_future_code")


class DeterminismTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_same_input_produces_identical_bytes(self) -> None:
        data = _png(_text_like(1400, 900))
        first = optimize_image(data)
        clear_derived_cache()
        second = optimize_image(data)
        self.assertFalse(isinstance(first, OptimizeFailure))
        self.assertFalse(isinstance(second, OptimizeFailure))
        self.assertEqual(first.data, second.data)
        self.assertEqual(first.output_bytes, second.output_bytes)

    def test_repeated_call_hits_the_derived_cache(self) -> None:
        data = _png(_text_like(1200, 800))
        first = optimize_image(data)
        second = optimize_image(data)
        self.assertFalse(isinstance(first, OptimizeFailure))
        self.assertFalse(isinstance(second, OptimizeFailure))
        self.assertEqual(first.data, second.data)
        self.assertEqual(second.elapsed_ms, 0.0)

    def test_original_detail_keeps_higher_fidelity_than_auto(self) -> None:
        data = _png(_text_like(1600, 1000))
        clear_derived_cache()
        auto = optimize_image(data, detail="auto")
        clear_derived_cache()
        original = optimize_image(data, detail="original")
        self.assertFalse(isinstance(auto, OptimizeFailure))
        self.assertFalse(isinstance(original, OptimizeFailure))
        self.assertGreaterEqual(original.output_bytes, auto.output_bytes)
        self.assertFalse(original.resampled)


class SetTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_derived_cache()

    def test_partial_failure_is_reported_per_image(self) -> None:
        good = _png(_text_like(800, 600))
        results = optimize_set(
            [
                ImageSource(identity="img_001", data=good),
                ImageSource(identity="img_002", data=b"broken"),
            ]
        )
        by_id = {identity: (item, failure) for identity, item, failure in results}
        self.assertIsNotNone(by_id["img_001"][0])
        self.assertIsNone(by_id["img_002"][0])
        self.assertEqual(by_id["img_002"][1]["reason"], "image_decode_failed")

    def test_all_failures_leave_no_images(self) -> None:
        results = optimize_set([ImageSource(identity="img_001", data=b"junk")])
        self.assertTrue(all(item is None for _identity, item, _failure in results))
        self.assertTrue(all(failure is not None for _identity, _item, failure in results))

    def test_request_body_overflow_drops_the_heaviest(self) -> None:
        wide = _png(_noise(700, 500))
        results = optimize_set(
            [
                ImageSource(identity="a", data=wide),
                ImageSource(identity="b", data=wide),
            ],
            limits=OptimizeLimits(
                max_output_bytes=400 * 1024,
                target_output_bytes=300 * 1024,
                max_request_body_bytes=320 * 1024,
                request_body_reserve_bytes=32 * 1024,
            ),
        )
        sent = [item for _identity, item, _failure in results if item is not None]
        dropped = [failure for _identity, _item, failure in results if failure is not None]
        self.assertTrue(dropped)
        # Either the set-level drop or a per-image budget failure is acceptable;
        # what matters is that nothing over budget is claimed as sent.
        self.assertTrue(
            all(
                failure["reason"] in {"image_total_size_limit", "image_compress_exceeded"}
                for failure in dropped
            )
        )
        blocks = [{"data_url": "x" * (len(item.data) * 4 // 3 + 2)} for item in sent]
        self.assertLessEqual(estimate_image_json_bytes(blocks) + 32 * 1024, 320 * 1024)


class NoticeTests(unittest.TestCase):
    def test_notice_lists_sent_and_dropped_with_reasons(self) -> None:
        notice = image_load_notice(
            images=[
                {"attachment_handle": "img_001", "optimized": {"lossy": True, "quality": 95, "resampled": False}},
            ],
            failures=[{"target": "img_002", "reason": "image_compress_exceeded"}],
        )
        self.assertIn("已送入模型 1 张", notice)
        self.assertIn("img_001", notice)
        self.assertIn("未送入 1 张", notice)
        self.assertIn("img_002", notice)
        self.assertIn("压缩后仍超出体积上限", notice)
        self.assertIn("不要据此作答", notice)
        self.assertIn("有损 q95", notice)

    def test_notice_mentions_resampling_loss(self) -> None:
        notice = image_load_notice(
            images=[
                {
                    "attachment_handle": "img_003",
                    "optimized": {"resampled": True, "resolution": "3000x2000->1500x1000"},
                }
            ],
            failures=[],
        )
        self.assertIn("分辨率", notice)
        self.assertIn("3000x2000→1500x1000", notice)

    def test_notice_is_empty_for_no_images(self) -> None:
        self.assertEqual(image_load_notice(images=[], failures=[]), "")


class LargeCanvasTests(unittest.TestCase):
    """A huge canvas must not walk a quality ladder that costs seconds a rung."""

    def setUp(self) -> None:
        clear_derived_cache()

    def tearDown(self) -> None:
        clear_derived_cache()

    def _encode_sizes(self, data: bytes, limits: OptimizeLimits, *, large_threshold: int) -> list[tuple[int, int]]:
        sizes: list[tuple[int, int]] = []
        real_encode = normalize_module._encode
        clear_derived_cache()

        def counting(image: Image.Image, media: str, *, quality: int, lossless: bool) -> bytes:
            sizes.append(image.size)
            return real_encode(image, media, quality=quality, lossless=lossless)

        with patch.object(normalize_module, "LARGE_IMAGE_PIXELS", large_threshold):
            with patch.object(normalize_module, "_encode", counting):
                outcome = optimize_image(data, limits=limits)
        self.assertFalse(isinstance(outcome, OptimizeFailure), outcome)
        return sizes

    def test_large_canvas_skips_the_quality_ladder_and_jumps_resolution(self) -> None:
        data = _png(_noise(1200, 900))
        limits = OptimizeLimits(target_output_bytes=64 * 1024)
        baseline = self._encode_sizes(data, limits, large_threshold=normalize_module.LARGE_IMAGE_PIXELS)
        jumped = self._encode_sizes(data, limits, large_threshold=1)
        # Below the threshold each quality rung is re-encoded at full resolution.
        self.assertGreaterEqual(len([size for size in baseline if size == (1200, 900)]), 2)
        # Above it, only the first attempt keeps the canvas; the rest is smaller.
        self.assertEqual(len([size for size in jumped if size == (1200, 900)]), 1)
        self.assertTrue(any(size != (1200, 900) for size in jumped))


class ConfigTests(unittest.TestCase):
    def test_limits_track_config_attributes(self) -> None:
        class _Stub:
            VISION_MAX_IMAGE_INPUT_BYTES = 12 * 1024 * 1024
            VISION_MAX_IMAGE_BYTES = 4 * 1024 * 1024
            VISION_IMAGE_TARGET_BYTES = 1024 * 1024
            VISION_IMAGE_MAX_PIXELS = 20 * 1024 * 1024
            VISION_IMAGE_MAX_DIMENSION = 1280
            VISION_IMAGE_LOSSLESS_MAX_PIXELS = 1000000
            VISION_IMAGE_MIN_GAIN_RATIO = 0.25
            VISION_MAX_REQUEST_BODY_BYTES = 8 * 1024 * 1024
            VISION_REQUEST_BODY_RESERVE_BYTES = 1024 * 1024
            VISION_IMAGE_OUTPUT_FORMATS = "webp,jpg"

        limits = limits_from_config(_Stub)
        self.assertEqual(limits.max_input_bytes, 12 * 1024 * 1024)
        self.assertEqual(limits.max_output_bytes, 4 * 1024 * 1024)
        self.assertEqual(limits.target_output_bytes, 1024 * 1024)
        self.assertEqual(limits.max_dimension, 1280)
        self.assertEqual(limits.lossless_max_pixels, 1000000)
        self.assertAlmostEqual(limits.min_gain_ratio, 0.25)
        self.assertEqual(limits.allowed_output_media_types, ("image/webp", "image/jpeg"))

    def test_defaults_apply_for_missing_attributes(self) -> None:
        class _Empty:
            pass

        limits = limits_from_config(_Empty)
        self.assertEqual(limits.max_dimension, 0)
        self.assertEqual(limits.lossless_max_pixels, 0)
        self.assertIn("image/png", limits.allowed_output_media_types)


if __name__ == "__main__":
    unittest.main()
