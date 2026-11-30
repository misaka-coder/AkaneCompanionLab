"""Transport optimization for images that are about to enter a model request.

The preprocessor never decides what an image *is*. It cannot know whether a PNG
is a code screenshot, a phone photo, a maths exercise or an illustration, and a
guessed content class would silently apply the wrong quality rule to the wrong
task. What it does know is measurable: pixel size, byte size, colour mode,
transparency, what a re-encode costs, and what the target model accepts.

So the only inputs are budgets and the only outputs are bytes plus an explicit
account of what was lost:

* resolution resampled,
* lossy encoding and its quality,
* EXIF orientation baked in,
* alpha flattened,
* the target size missed.

Every irreversible step is recorded in :meth:`OptimizedImage.losses` and
surfaced to the model, so a task that needs fine text can ask for the original
again instead of reasoning about a picture the system already shrank.

Original materials are never modified on disk; this module only produces an
in-memory, provider-bound representation.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import threading
import time
import warnings
from dataclasses import dataclass, replace
from io import BytesIO
from typing import Any, Iterable, Sequence

from PIL import Image, UnidentifiedImageError

logger = logging.getLogger("akane.image_normalize")

MiB = 1024 * 1024

DEFAULT_MAX_INPUT_BYTES = 30 * MiB
DEFAULT_MAX_OUTPUT_BYTES = 8 * MiB
DEFAULT_TARGET_OUTPUT_BYTES = 2 * MiB
DEFAULT_MAX_PIXELS = 40 * 1024 * 1024
DEFAULT_MAX_REQUEST_BODY_BYTES = 24 * MiB
DEFAULT_REQUEST_BODY_RESERVE_BYTES = 4 * MiB
DEFAULT_ALLOWED_OUTPUT_MEDIA_TYPES = ("image/png", "image/webp", "image/jpeg")

# A re-encode that saves less than this is not worth the generation of a
# different pixel set; the original is sent instead.
DEFAULT_MIN_GAIN_RATIO = 0.15

# Highest quality rungs tried first, in preference order. Lossless comes first
# because it costs nothing in fidelity; it simply may not compress much.
HIGH_QUALITY_LADDER = (95, 92, 88)
# Only reached when the working size cannot meet the budget at high quality.
FALLBACK_RESOLUTION_STEP = 0.85
MAX_ENCODE_ATTEMPTS = 10

# Refuse to shrink below this: past here the picture stops being usable
# evidence and an explicit failure is more honest than a thumbnail.
MIN_DIMENSION = 512

# Above this canvas size one high-quality encode costs seconds, so walking the
# quality ladder at full resolution is a bad trade: a 5040x3360 source spent
# 20.5 s on rungs that saved little. Past this size the ladder is skipped and
# the resolution the target needs is estimated and jumped to instead.
LARGE_IMAGE_PIXELS = 8 * 1024 * 1024

# Derived bytes are reused across turns; capped like a small LRU so a long
# session cannot grow without bound.
DERIVED_CACHE_BYTES = 64 * MiB
DERIVED_CACHE_ENTRIES = 64

_FORMAT_TO_MEDIA = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "MPO": "image/jpeg",
}

_MEDIA_TO_TOKEN = {
    "image/png": "png",
    "image/webp": "webp",
    "image/jpeg": "jpeg",
    "image/gif": "gif",
}

# ISO-BMFF brands for HEIF/AVIF family containers, which Pillow cannot decode
# without an extra plugin. Reported explicitly rather than guessed at.
_MODERN_CONTAINER_BRANDS = frozenset(
    {
        b"heic",
        b"heix",
        b"hevc",
        b"hevx",
        b"heim",
        b"heis",
        b"hevm",
        b"hevs",
        b"mif1",
        b"msf1",
        b"avif",
        b"avis",
    }
)

REASON_LABELS = {
    "image_not_found": "未找到该图片",
    "image_unreadable": "文件读取失败",
    "image_empty": "文件为空",
    "image_input_size_limit": "原图超出输入体积上限",
    "image_size_limit": "单图超出输出体积上限",
    "image_total_size_limit": "本轮图片总量超出上限",
    "image_count_limit": "超出本轮张数上限",
    "image_pixel_limit": "像素规模超出上限",
    "image_decode_failed": "图片数据损坏，无法解码",
    "image_compress_exceeded": "压缩后仍超出体积上限",
    "image_output_format_unsupported": "目标输出格式未被允许",
    "image_heif_unsupported": "HEIF/AVIF 暂不支持，请转成 JPEG/PNG/WebP 后再发",
    "image_not_materialized": "附件尚未落盘",
    "missing_attachment": "附件不存在",
    "unsupported_image_type": "不支持的图片格式",
}


def reason_label(reason: str) -> str:
    """Model-facing sentence for a machine reason code; unknown codes pass through."""
    code = str(reason or "").strip()
    return REASON_LABELS.get(code, code or "未知原因")


def _mib(value: int) -> str:
    return f"{max(0, int(value)) / MiB:.1f} MiB"


@dataclass(frozen=True)
class OptimizeLimits:
    """Budgets for one model-bound image set.

    ``max_output_bytes`` is the hard per-image ceiling; ``target_output_bytes``
    is the soft goal that decides how much work is worth doing. ``max_dimension``
    defaults to 0 (off): resolution is only reduced when the byte budget demands
    it, never as a blanket downscale, because some tasks need the pixels.
    """

    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    target_output_bytes: int = DEFAULT_TARGET_OUTPUT_BYTES
    max_pixels: int = DEFAULT_MAX_PIXELS
    max_dimension: int = 0
    # Pixel-exact WebP is only attempted at or below this size, because its cost
    # grows far faster than its byte saving. 0 disables it.
    lossless_max_pixels: int = 0
    min_gain_ratio: float = DEFAULT_MIN_GAIN_RATIO
    max_request_body_bytes: int = DEFAULT_MAX_REQUEST_BODY_BYTES
    request_body_reserve_bytes: int = DEFAULT_REQUEST_BODY_RESERVE_BYTES
    allowed_output_media_types: tuple[str, ...] = DEFAULT_ALLOWED_OUTPUT_MEDIA_TYPES


@dataclass(frozen=True)
class OptimizedImage:
    data: bytes
    media_type: str
    source_media_type: str
    width: int
    height: int
    source_width: int
    source_height: int
    source_bytes: int
    output_bytes: int
    elapsed_ms: float
    reencoded: bool = False
    lossy: bool = False
    quality: int = 0
    resampled: bool = False
    exif_baked: bool = False
    alpha_flattened: bool = False
    target_met: bool = True
    decode_verified: bool = True
    # True when an animated GIF was reduced to its first frame to fit the budget.
    gif_flattened: bool = False
    steps: tuple[str, ...] = ()

    @property
    def byte_gain(self) -> float:
        if self.source_bytes <= 0:
            return 0.0
        return max(0.0, 1.0 - (self.output_bytes / float(self.source_bytes)))

    @property
    def lost_detail(self) -> bool:
        """True when the model is looking at fewer or softer pixels than the original."""
        return bool(self.lossy or self.resampled)

    def losses(self) -> dict[str, Any]:
        """The full account of what this optimization changed."""
        return {
            "reencoded": self.reencoded,
            "lossy": self.lossy,
            "quality": self.quality,
            "resampled": self.resampled,
            "resolution": (
                f"{self.source_width}x{self.source_height}->{self.width}x{self.height}"
                if self.resampled
                else f"{self.width}x{self.height}"
            ),
            "exif_baked": self.exif_baked,
            "alpha_flattened": self.alpha_flattened,
            "gif_flattened": self.gif_flattened,
            "target_met": self.target_met,
            "decode_verified": self.decode_verified,
            "source_bytes": self.source_bytes,
            "output_bytes": self.output_bytes,
            "byte_gain": round(self.byte_gain, 4),
            "media_type": self.media_type,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "steps": list(self.steps),
        }

    def loss_note(self) -> str:
        """One short sentence naming the irreversible steps, for the model."""
        changes: list[str] = []
        if self.resampled:
            changes.append(f"长边由 {max(self.source_width, self.source_height)} 缩到 {max(self.width, self.height)}")
        if self.lossy and self.quality:
            changes.append(f"改用有损 {_MEDIA_TO_TOKEN.get(self.media_type, self.media_type)} q{self.quality}")
        elif self.reencoded:
            changes.append(f"无损重编码为 {_MEDIA_TO_TOKEN.get(self.media_type, self.media_type)}")
        if self.exif_baked:
            changes.append("已按 EXIF 方向摆正")
        if self.alpha_flattened:
            changes.append("透明通道已丢弃")
        if self.gif_flattened:
            changes.append("动画仅保留首帧")
        if not changes:
            return ""
        note = "、".join(changes)
        if self.source_bytes > 0:
            note += f"；体积 {_mib(self.source_bytes)} → {_mib(self.output_bytes)}"
        return note


@dataclass(frozen=True)
class OptimizeFailure:
    reason: str
    detail: str = ""
    elapsed_ms: float = 0.0

    def as_skip(self) -> dict[str, str]:
        return {"reason": self.reason, "detail": self.detail or reason_label(self.reason)}


@dataclass(frozen=True)
class ImageSource:
    """One caller-identified image, before any transport work."""

    identity: str
    data: bytes
    declared_media_type: str = ""
    detail: str = "auto"


def limits_from_config(config_module: Any) -> OptimizeLimits:
    """Build limits from the runtime config module; every bound stays overridable."""

    def _int(name: str, default: int) -> int:
        try:
            value = int(getattr(config_module, name, default) or 0)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    def _allow_zero(name: str, default: int) -> int:
        try:
            return max(0, int(getattr(config_module, name, default) or 0))
        except (TypeError, ValueError):
            return default

    raw_formats = str(getattr(config_module, "VISION_IMAGE_OUTPUT_FORMATS", "") or "").strip()
    resolved_formats: tuple[str, ...] = DEFAULT_ALLOWED_OUTPUT_MEDIA_TYPES
    if raw_formats:
        tokens: list[str] = []
        for token in raw_formats.replace(";", ",").split(","):
            key = token.strip().lower().lstrip(".")
            if key == "jpg":
                key = "jpeg"
            media = f"image/{key}"
            if _MEDIA_TO_TOKEN.get(media, "gif") != "gif":
                tokens.append(media)
        if tokens:
            resolved_formats = tuple(dict.fromkeys(tokens))
    try:
        min_gain = float(getattr(config_module, "VISION_IMAGE_MIN_GAIN_RATIO", DEFAULT_MIN_GAIN_RATIO) or 0.0)
    except (TypeError, ValueError):
        min_gain = DEFAULT_MIN_GAIN_RATIO
    return OptimizeLimits(
        max_input_bytes=_int("VISION_MAX_IMAGE_INPUT_BYTES", DEFAULT_MAX_INPUT_BYTES),
        max_output_bytes=_int("VISION_MAX_IMAGE_BYTES", DEFAULT_MAX_OUTPUT_BYTES),
        target_output_bytes=_int("VISION_IMAGE_TARGET_BYTES", DEFAULT_TARGET_OUTPUT_BYTES),
        max_pixels=_int("VISION_IMAGE_MAX_PIXELS", DEFAULT_MAX_PIXELS),
        max_dimension=_allow_zero("VISION_IMAGE_MAX_DIMENSION", 0),
        lossless_max_pixels=_allow_zero("VISION_IMAGE_LOSSLESS_MAX_PIXELS", 0),
        min_gain_ratio=max(0.0, min(0.95, min_gain)),
        max_request_body_bytes=_int("VISION_MAX_REQUEST_BODY_BYTES", DEFAULT_MAX_REQUEST_BODY_BYTES),
        request_body_reserve_bytes=_allow_zero(
            "VISION_REQUEST_BODY_RESERVE_BYTES", DEFAULT_REQUEST_BODY_RESERVE_BYTES
        ),
        allowed_output_media_types=resolved_formats,
    )


def detect_unsupported_container(data: bytes) -> str:
    """Return the media type of a modern container Pillow cannot decode here."""
    head = bytes(data[:32])
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in _MODERN_CONTAINER_BRANDS:
            return "image/avif" if brand in {b"avif", b"avis"} else "image/heif"
    return ""


def per_image_output_budget(*, image_count: int, limits: OptimizeLimits) -> int:
    """Raw-byte ceiling for one image so the whole set fits the request body.

    Base64 inflates by 4/3 and each block carries JSON metadata, so the share is
    converted back into raw bytes before it becomes an encode target.
    """
    configured = max(64 * 1024, int(limits.max_output_bytes or 0))
    count = max(1, int(image_count or 1))
    available = max(0, int(limits.max_request_body_bytes or 0) - int(limits.request_body_reserve_bytes or 0))
    if available <= 0:
        return configured
    raw_share = int((available // count) * 3 / 4) - 2048
    return max(64 * 1024, min(configured, raw_share))


def estimate_image_json_bytes(images: Sequence[dict[str, Any]]) -> int:
    """Exact JSON payload size of the image blocks, base64 included."""
    import json

    total = 0
    for item in images or []:
        if not isinstance(item, dict):
            continue
        total += len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
    total += max(0, len(images or []) - 1) * 2
    return total


def _orientation(image: Image.Image) -> int:
    try:
        return int(image.getexif().get(0x0112, 1) or 1)
    except Exception:  # noqa: BLE001 - malformed EXIF must not fail an upload
        return 1


def _has_alpha(image: Image.Image) -> bool:
    if image.mode in {"RGBA", "LA", "PA"}:
        return True
    return image.mode == "P" and "transparency" in image.info


def _prepare_mode(image: Image.Image, *, keep_alpha: bool) -> tuple[Image.Image, bool]:
    """Normalize the colour mode; report whether alpha had to be dropped."""
    has_alpha = _has_alpha(image)
    if keep_alpha and has_alpha:
        return (image if image.mode == "RGBA" else image.convert("RGBA")), False
    if image.mode in {"RGB", "L"}:
        return image, False
    if image.mode == "P" and not has_alpha:
        return image.convert("RGB"), False
    if image.mode in {"I", "I;16", "I;16B", "F", "CMYK", "YCbCr", "LAB", "HSV"}:
        return image.convert("RGB"), False
    if has_alpha:
        # Flatten onto white: an opaque matte is the least surprising result.
        from PIL import Image as _Image

        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        canvas = _Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[-1])
        return canvas, True
    return image.convert("RGB"), False


def _resize(image: Image.Image, width: int, height: int) -> Image.Image:
    if (width, height) == image.size:
        return image
    return image.resize((width, height), Image.Resampling.LANCZOS, reducing_gap=3.0)


def _fit_within(width: int, height: int, max_dimension: int) -> tuple[int, int]:
    longest = max(width, height)
    if longest <= max_dimension or longest <= 0:
        return width, height
    scale = max_dimension / float(longest)
    return max(1, round(width * scale)), max(1, round(height * scale))


def _scaled(width: int, height: int, factor: float, floor: int) -> tuple[int, int]:
    next_width = max(1, round(width * factor))
    next_height = max(1, round(height * factor))
    longest = max(next_width, next_height)
    if longest < floor:
        overshoot = floor / float(longest)
        next_width = max(1, round(next_width * overshoot))
        next_height = max(1, round(next_height * overshoot))
    return next_width, next_height


def _encode(image: Image.Image, media_type: str, *, quality: int, lossless: bool) -> bytes:
    out = BytesIO()
    if media_type == "image/png":
        image.save(out, format="PNG", optimize=True, compress_level=6)
    elif media_type == "image/webp":
        if lossless:
            image.save(out, format="WEBP", lossless=True, quality=100, method=3)
        else:
            # method=1 measured within 1% of method=4 on 4 MP inputs at a third
            # of the wall time, which is what keeps the turn responsive.
            image.save(out, format="WEBP", lossless=False, quality=int(quality), method=1)
    elif media_type == "image/jpeg":
        target = image if image.mode in {"RGB", "L"} else image.convert("RGB")
        target.save(out, format="JPEG", quality=int(quality), optimize=True, progressive=True, subsampling="4:2:0")
    else:
        raise ValueError(f"unsupported output media type:{media_type}")
    return out.getvalue()


def _quality_candidates(allowed: tuple[str, ...], *, allow_lossless: bool) -> list[tuple[str, bool]]:
    """Encoding rungs for the first attempt, best fidelity that is still fast.

    Lossy WebP at high quality leads because it keeps the working resolution:
    measured on this machine a 4 MP input goes from 3.4 MiB to 0.46 MiB in about
    0.5 s, while a pixel-exact WebP needs about 9 s for the same image and only
    reaches 2.08 MiB. A 9 s stall before the model even starts is a worse
    outcome than a high-quality frame with the original still reachable, so
    lossless is gated behind ``allow_lossless`` and its pixel budget.
    """
    candidates: list[tuple[str, bool]] = []
    if "image/webp" in allowed:
        if allow_lossless:
            candidates.append(("image/webp", True))
        candidates.append(("image/webp", False))
    if "image/jpeg" in allowed:
        candidates.append(("image/jpeg", False))
    if "image/png" in allowed:
        candidates.append(("image/png", True))
    return candidates


# ---------------------------------------------------------------------------
# derived-result cache
# ---------------------------------------------------------------------------

_cache_lock = threading.Lock()
_cache: dict[str, OptimizedImage] = {}
_cache_order: list[str] = []
_cache_bytes = 0


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cache_signature(limits: OptimizeLimits, detail: str, ceiling: int, target: int) -> str:
    return "|".join(
        [
            detail,
            str(ceiling),
            str(target),
            str(limits.max_dimension),
            str(limits.max_pixels),
            ",".join(limits.allowed_output_media_types),
            f"{limits.min_gain_ratio:.3f}",
        ]
    )


def _cache_get(key: str) -> OptimizedImage | None:
    with _cache_lock:
        return _cache.get(key)


def _cache_put(key: str, value: OptimizedImage) -> None:
    global _cache_bytes
    with _cache_lock:
        if key in _cache:
            return
        size = len(value.data)
        if size > DERIVED_CACHE_BYTES // 4:
            return
        _cache[key] = value
        _cache_order.append(key)
        _cache_bytes += size
        while _cache_order and (_cache_bytes > DERIVED_CACHE_BYTES or len(_cache_order) > DERIVED_CACHE_ENTRIES):
            evicted = _cache_order.pop(0)
            removed = _cache.pop(evicted, None)
            if removed is not None:
                _cache_bytes -= len(removed.data)


def clear_derived_cache() -> None:
    """Test hook: derived bytes are never authoritative state."""
    global _cache_bytes
    with _cache_lock:
        _cache.clear()
        _cache_order.clear()
        _cache_bytes = 0


# ---------------------------------------------------------------------------
# core
# ---------------------------------------------------------------------------


def _looks_like_allowed_image(data: bytes, allowed: tuple[str, ...]) -> str:
    """Identify an allowed image by magic bytes alone, without decoding it."""
    head = bytes(data[:16])
    if "image/png" in allowed and head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if "image/jpeg" in allowed and head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if "image/webp" in allowed and head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if "image/gif" in allowed and head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return ""


def _failure(reason: str, detail: str, started: float) -> OptimizeFailure:
    return OptimizeFailure(reason=reason, detail=detail, elapsed_ms=(time.perf_counter() - started) * 1000)


def optimize_image(
    data: bytes,
    *,
    declared_media_type: str = "",
    limits: OptimizeLimits | None = None,
    detail: str = "auto",
    output_ceiling_bytes: int | None = None,
    target_bytes: int | None = None,
) -> OptimizedImage | OptimizeFailure:
    """Return provider-bound bytes plus a loss ledger, or an explicit failure.

    ``detail="auto"`` works to ``target_bytes`` and degrades only as far as the
    ceiling forces. ``detail="original"`` is the precision channel: it keeps the
    highest fidelity that fits the ceiling and ignores the soft target, so a task
    that needs fine text can re-read the picture without it being shrunk again.
    """
    started = time.perf_counter()
    limits = limits or OptimizeLimits()
    mode = "original" if str(detail or "").strip().lower() == "original" else "auto"
    ceiling = max(64 * 1024, min(int(limits.max_output_bytes or 0), int(output_ceiling_bytes or 0) or int(limits.max_output_bytes or 0)))
    target = max(64 * 1024, int(target_bytes or 0) or int(limits.target_output_bytes or 0))
    if mode == "original":
        target = ceiling
    allowed = tuple(limits.allowed_output_media_types or DEFAULT_ALLOWED_OUTPUT_MEDIA_TYPES)

    if not data:
        return _failure("image_empty", "原图为空文件", started)
    source_bytes = len(data)
    if source_bytes > int(limits.max_input_bytes or DEFAULT_MAX_INPUT_BYTES):
        return _failure(
            "image_input_size_limit",
            f"原图 {_mib(source_bytes)} 超过输入上限 {_mib(limits.max_input_bytes)}",
            started,
        )

    cache_key = ""
    if source_bytes > 0:
        cache_key = f"{_digest(data)}::{_cache_signature(limits, mode, ceiling, target)}"
        cached = _cache_get(cache_key)
        if cached is not None:
            return replace(cached, elapsed_ms=0.0)

    modern = detect_unsupported_container(data)
    if modern and str(declared_media_type or "").lower() not in _MEDIA_TO_TOKEN:
        return _failure("image_heif_unsupported", f"{modern} 容器需要转码插件，当前不可直接读取", started)

    try:
        image = Image.open(BytesIO(data))
    except Image.DecompressionBombError:
        return _failure("image_pixel_limit", f"像素规模超过 {limits.max_pixels} 上限", started)
    except (UnidentifiedImageError, OSError, ValueError):
        # The header claims an allowed image but Pillow will not decode it. The
        # old pipeline forwarded such bytes untouched, and the provider may well
        # accept a variant this Pillow build cannot read, so forward it too --
        # but mark that no optimization or validation happened.
        # Magic bytes only: a declared MIME type alone must not justify sending
        # bytes that neither this build nor the provider can read.
        fallback_media = _looks_like_allowed_image(data, allowed)
        if fallback_media:
            return OptimizedImage(
                data=data,
                media_type=fallback_media,
                source_media_type=fallback_media,
                width=0,
                height=0,
                source_width=0,
                source_height=0,
                source_bytes=source_bytes,
                output_bytes=source_bytes,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                decode_verified=False,
                steps=("passthrough:undecoded",),
            )
        return _failure("image_decode_failed", "无法识别图片格式或数据已损坏", started)

    width, height = image.size
    source_format = (image.format or "").upper()
    source_media_type = _FORMAT_TO_MEDIA.get(source_format, "") or str(declared_media_type or "").lower()

    try:
        gif_flattened = False
        if source_format == "GIF":
            # Animated first-frame handling and its notice live in
            # model_runtime/requests/images.py, so a GIF that already fits the
            # ceiling passes through untouched and keeps that notice. An
            # oversized GIF cannot: that layer would replace it with an
            # "unavailable" notice, losing the picture entirely while still
            # spending the request budget on its bytes. Keep the first frame
            # instead and record the animation loss.
            if source_bytes <= ceiling:
                result = OptimizedImage(
                    data=data,
                    media_type="image/gif",
                    source_media_type="image/gif",
                    width=width,
                    height=height,
                    source_width=width,
                    source_height=height,
                    source_bytes=source_bytes,
                    output_bytes=source_bytes,
                    elapsed_ms=(time.perf_counter() - started) * 1000,
                    steps=("gif_passthrough",),
                )
                if cache_key:
                    _cache_put(cache_key, result)
                return result
            gif_flattened = True

        if width <= 0 or height <= 0:
            return _failure("image_decode_failed", "图片尺寸无效", started)
        if width * height > int(limits.max_pixels or DEFAULT_MAX_PIXELS):
            return _failure(
                "image_pixel_limit",
                f"{width}×{height} 超过 {limits.max_pixels // MiB} MP 上限",
                started,
            )

        orientation = _orientation(image)
        source_allowed = source_media_type in allowed
        dimension_ceiling = max(0, int(limits.max_dimension or 0))
        fits_dimensions = dimension_ceiling <= 0 or max(width, height) <= dimension_ceiling

        # Zero-work path: already small, already acceptable, needs no rotation.
        if (
            source_allowed
            and source_bytes <= min(ceiling, target)
            and orientation in (0, 1)
            and fits_dimensions
        ):
            result = OptimizedImage(
                data=data,
                media_type=source_media_type,
                source_media_type=source_media_type,
                width=width,
                height=height,
                source_width=width,
                source_height=height,
                source_bytes=source_bytes,
                output_bytes=source_bytes,
                elapsed_ms=(time.perf_counter() - started) * 1000,
                steps=("passthrough",),
            )
            if cache_key:
                _cache_put(cache_key, result)
            return result

        working = image
        steps: list[str] = []
        if gif_flattened:
            steps.append("gif_first_frame")
        resampled = False
        exif_baked = False

        if orientation not in (0, 1):
            from PIL import ImageOps

            working = ImageOps.exif_transpose(working)
            exif_baked = True
            steps.append(f"exif:{orientation}")
        if not fits_dimensions:
            next_size = _fit_within(working.width, working.height, dimension_ceiling)
            working = _resize(working, *next_size)
            resampled = True
            steps.append(f"resize:{next_size[0]}x{next_size[1]}")

        keep_alpha = True
        prepared, alpha_flattened = _prepare_mode(working, keep_alpha=keep_alpha)
        # Alpha can still be dropped later if only a format without an alpha
        # channel is allowed; the ledger belongs to the finished image, so it
        # stays mutable until the encode settles.
        alpha_flattened_state = [alpha_flattened]
        lossless_budget = max(0, int(limits.lossless_max_pixels or 0))
        allow_lossless = lossless_budget > 0 and prepared.width * prepared.height <= lossless_budget
        candidates = _quality_candidates(allowed, allow_lossless=allow_lossless)
        if not candidates:
            return _failure("image_output_format_unsupported", "允许的输出格式为空", started)

        def _finish(blob: bytes, media: str, quality: int, lossy: bool, target_met: bool) -> OptimizedImage:
            return OptimizedImage(
                data=blob,
                media_type=media,
                source_media_type=source_media_type,
                width=prepared.width,
                height=prepared.height,
                source_width=width,
                source_height=height,
                source_bytes=source_bytes,
                output_bytes=len(blob),
                elapsed_ms=(time.perf_counter() - started) * 1000,
                reencoded=True,
                lossy=lossy,
                quality=quality,
                resampled=resampled,
                exif_baked=exif_baked,
                alpha_flattened=alpha_flattened_state[0],
                gif_flattened=gif_flattened,
                target_met=target_met,
                steps=tuple(steps),
            )

        attempts = 0
        best_under_ceiling: OptimizedImage | None = None
        smallest_seen = source_bytes

        def _attempt(
            current: Image.Image, media: str, lossless: bool, quality: int, *, accept_on_ceiling: bool = False
        ) -> OptimizedImage | None:
            nonlocal attempts, best_under_ceiling, smallest_seen
            if attempts >= MAX_ENCODE_ATTEMPTS:
                return None
            try:
                if media == "image/jpeg" and _has_alpha(current):
                    current, flattened = _prepare_mode(current, keep_alpha=False)
                    alpha_flattened_state[0] = alpha_flattened_state[0] or flattened
                attempts += 1
                blob = _encode(current, media, quality=quality, lossless=lossless)
            except (OSError, ValueError):
                return None
            smallest_seen = min(smallest_seen, len(blob))
            if len(blob) > ceiling:
                return None
            outcome = _finish(blob, media, 0 if lossless else quality, not lossless, len(blob) <= target)
            # A pixel-exact result is never traded away for the soft target; the
            # target only decides how far a lossy ladder should be walked.
            if outcome.target_met or accept_on_ceiling:
                return outcome
            if best_under_ceiling is None or outcome.output_bytes < best_under_ceiling.output_bytes:
                best_under_ceiling = outcome
            return None

        # One high-quality encode first, evaluated for real gain, before any
        # quality ladder is walked. Resolution stays untouched here: that is the
        # whole point of the first attempt.
        first_quality = HIGH_QUALITY_LADDER[0]
        first_hit: OptimizedImage | None = None
        for media, lossless in candidates:
            first_hit = _attempt(prepared, media, lossless, first_quality, accept_on_ceiling=True)
            if first_hit is not None:
                break

        if first_hit is not None:
            if (
                mode == "auto"
                and source_allowed
                and not gif_flattened
                and first_hit.byte_gain < limits.min_gain_ratio
                and not first_hit.exif_baked
                and not first_hit.resampled
            ):
                # Not worth a different pixel set: keep the original bytes.
                kept = OptimizedImage(
                    data=data,
                    media_type=source_media_type,
                    source_media_type=source_media_type,
                    width=width,
                    height=height,
                    source_width=width,
                    source_height=height,
                    source_bytes=source_bytes,
                    output_bytes=source_bytes,
                    elapsed_ms=(time.perf_counter() - started) * 1000,
                    steps=tuple([*steps, "kept_original:low_gain"]),
                )
                if cache_key:
                    _cache_put(cache_key, kept)
                return kept
            if first_hit.target_met:
                if cache_key:
                    _cache_put(cache_key, first_hit)
                return first_hit

        # Still over the target at high quality. On a huge canvas each encode
        # costs seconds and the quality rungs barely move the byte count, so the
        # resolution the target needs is estimated from the first attempt and
        # jumped to directly instead of walking them.
        large_canvas = prepared.width * prepared.height > LARGE_IMAGE_PIXELS
        if mode == "auto" and large_canvas and first_hit is not None:
            needed = (target / float(max(1, first_hit.output_bytes))) ** 0.5
            jump = _scaled(prepared.width, prepared.height, min(0.95, max(0.25, needed)), MIN_DIMENSION)
            if jump != prepared.size:
                prepared = _resize(prepared, *jump)
                resampled = True
                steps.append(f"resize:{jump[0]}x{jump[1]}")
                for media, lossless in candidates:
                    outcome = _attempt(prepared, media, lossless, first_quality)
                    if outcome is not None:
                        if cache_key:
                            _cache_put(cache_key, outcome)
                        return outcome

        # Then walk the quality ladder at the current resolution before touching
        # the resolution itself again.
        if mode == "auto" and not large_canvas:
            for quality in HIGH_QUALITY_LADDER[1:]:
                for media, lossless in candidates:
                    if lossless:
                        continue
                    outcome = _attempt(prepared, media, False, quality)
                    if outcome is not None:
                        if cache_key:
                            _cache_put(cache_key, outcome)
                        return outcome

        # Resolution is the last thing given up, and only when the ceiling
        # demands it or the soft target is still unreachable.
        current = prepared
        while attempts < MAX_ENCODE_ATTEMPTS and max(current.size) > MIN_DIMENSION:
            if best_under_ceiling is not None and mode == "auto" and best_under_ceiling.target_met:
                break
            if best_under_ceiling is not None and mode == "original":
                break
            next_size = _scaled(current.width, current.height, FALLBACK_RESOLUTION_STEP, MIN_DIMENSION)
            if next_size == current.size:
                break
            current = _resize(current, *next_size)
            prepared = current
            resampled = True
            steps.append(f"resize:{next_size[0]}x{next_size[1]}")
            for media, lossless in candidates:
                outcome = _attempt(current, media, lossless, first_quality, accept_on_ceiling=lossless)
                if outcome is not None:
                    if cache_key:
                        _cache_put(cache_key, outcome)
                    return outcome
            if mode == "auto":
                for media, lossless in candidates:
                    if lossless:
                        continue
                    outcome = _attempt(current, media, False, HIGH_QUALITY_LADDER[-1])
                    if outcome is not None:
                        if cache_key:
                            _cache_put(cache_key, outcome)
                        return outcome

        fallback = first_hit if first_hit is not None else best_under_ceiling
        if fallback is not None:
            # Under the hard ceiling but above the soft target: acceptable, and
            # the ledger records that the target was missed. The highest
            # fidelity that fits wins over the smallest one.
            fallback = replace(fallback, target_met=False)
            if cache_key:
                _cache_put(cache_key, fallback)
            return fallback

        detail_text = (
            f"{width}×{height} 在 {_mib(ceiling)} 上限内无法完整编码"
            f"（最小尝试 {_mib(smallest_seen)}）"
        )
        return _failure("image_compress_exceeded", detail_text, started)
    except Image.DecompressionBombError:
        return _failure("image_pixel_limit", f"像素规模超过 {limits.max_pixels} 上限", started)
    except (OSError, ValueError) as error:
        return _failure("image_decode_failed", f"解码或编码失败：{type(error).__name__}", started)
    finally:
        try:
            image.close()
        except Exception:  # noqa: BLE001 - closing must never mask the outcome
            pass


def prepare_image_payload(
    data: bytes,
    *,
    declared_media_type: str = "",
    limits: OptimizeLimits | None = None,
    detail: str = "auto",
    output_ceiling_bytes: int | None = None,
    target_bytes: int | None = None,
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """Optimize plus base64 in one step; returns ``(payload, None)`` or ``(None, skip)``."""
    outcome = optimize_image(
        data,
        declared_media_type=declared_media_type,
        limits=limits,
        detail=detail,
        output_ceiling_bytes=output_ceiling_bytes,
        target_bytes=target_bytes,
    )
    if isinstance(outcome, OptimizeFailure):
        return None, outcome.as_skip()
    encoded = base64.b64encode(outcome.data).decode("ascii")
    if outcome.reencoded:
        logger.info(
            "image_optimized media=%s source_bytes=%d output_bytes=%d %dx%d lossy=%s q=%d resampled=%s elapsed_ms=%.1f steps=%s",
            outcome.media_type,
            outcome.source_bytes,
            outcome.output_bytes,
            outcome.width,
            outcome.height,
            outcome.lossy,
            outcome.quality,
            outcome.resampled,
            outcome.elapsed_ms,
            ",".join(outcome.steps),
        )
    return (
        {
            "media_type": outcome.media_type,
            "data_url": f"data:{outcome.media_type};base64,{encoded}",
            "optimized": outcome.losses(),
        },
        None,
    )


def optimize_set(
    sources: Iterable[ImageSource],
    *,
    limits: OptimizeLimits | None = None,
) -> list[tuple[str, OptimizedImage | None, dict[str, str] | None]]:
    """Optimize a whole set under one request-body budget.

    Per-image work starts at the full ceiling so nothing is degraded for a
    budget it may not need. Only if the assembled set overflows the request
    body are the largest results re-derived against a tighter share of it.
    """
    limits = limits or OptimizeLimits()
    items = list(sources or [])
    results: list[tuple[str, OptimizedImage | None, dict[str, str] | None]] = []

    for source in items:
        outcome = optimize_image(
            source.data,
            declared_media_type=source.declared_media_type,
            limits=limits,
            detail=source.detail,
        )
        if isinstance(outcome, OptimizeFailure):
            results.append((source.identity, None, outcome.as_skip()))
        else:
            results.append((source.identity, outcome, None))

    def _blocks() -> list[dict[str, Any]]:
        return [
            {"data_url": "x" * (len(item.data) * 4 // 3 + 2), "media_type": item.media_type}
            for _identity, item, _failure in results
            if item is not None
        ]

    sent = [item for _identity, item, _failure in results if item is not None]
    if not sent:
        return results
    if estimate_image_json_bytes(_blocks()) + limits.request_body_reserve_bytes <= limits.max_request_body_bytes:
        return results

    # Over budget: tighten the ceiling for the biggest outputs, straight from
    # the retained source bytes so nothing is re-degraded from an already
    # degraded copy.
    share = per_image_output_budget(image_count=len(sent), limits=limits)
    tightened: list[tuple[str, OptimizedImage | None, dict[str, str] | None]] = []
    for identity, item, failure in results:
        if item is None or item.output_bytes <= share:
            tightened.append((identity, item, failure))
            continue
        source = next(entry for entry in items if entry.identity == identity)
        outcome = optimize_image(
            source.data,
            declared_media_type=source.declared_media_type,
            limits=limits,
            detail=source.detail,
            output_ceiling_bytes=share,
        )
        if isinstance(outcome, OptimizeFailure):
            tightened.append((identity, None, outcome.as_skip()))
        else:
            tightened.append((identity, outcome, None))
    results = tightened

    # Last resort: drop the largest remaining results rather than send a body
    # the provider will reject as one opaque transport error.
    while True:
        sent = [(identity, item) for identity, item, _failure in results if item is not None]
        if not sent:
            break
        if estimate_image_json_bytes(_blocks()) + limits.request_body_reserve_bytes <= limits.max_request_body_bytes:
            break
        heaviest = max(sent, key=lambda pair: pair[1].output_bytes)[0]
        results = [
            (identity, None, {"reason": "image_total_size_limit", "detail": "合并后仍超出请求体预算"})
            if identity == heaviest and item is not None
            else (identity, item, failure)
            for identity, item, failure in results
        ]
    return results


def image_load_notice(
    *,
    images: list[dict[str, Any]],
    failures: list[dict[str, Any]],
    id_keys: tuple[str, ...] = ("attachment_handle", "attachment_id", "target", "handle"),
    max_images: int = 0,
) -> str:
    """One model-facing line naming what reached the model and what it lost.

    Counts, ids, reasons and loss notes all come from the same records that
    produced the pixels, so the note cannot claim more than the request carries.
    """

    def _identify(item: Any) -> str:
        if isinstance(item, str):
            return item.strip()[:80]
        if not isinstance(item, dict):
            return ""
        for key in id_keys:
            value = str(item.get(key) or "").strip()
            if value:
                return value[:80]
        return ""

    sent = [item for item in list(images or []) if isinstance(item, dict)]
    sent_ids = [value for value in (_identify(item) for item in sent) if value]
    dropped: list[tuple[str, str]] = []
    for item in list(failures or []):
        ident = _identify(item)
        if not ident:
            continue
        reason = str(item.get("reason") or "") if isinstance(item, dict) else ""
        dropped.append((ident, reason))
    if not sent and not dropped:
        return ""

    parts = [f"【图片加载】已送入模型 {len(sent)} 张"]
    if sent_ids:
        parts[0] += f"（{'、'.join(sent_ids)}）"
    parts[0] += "。"

    losses: list[str] = []
    for item in sent:
        optimized = item.get("optimized") if isinstance(item.get("optimized"), dict) else None
        if not isinstance(optimized, dict):
            continue
        note_bits: list[str] = []
        if not optimized.get("decode_verified", True):
            note_bits.append("未校验（无法解码，已按原字节转发）")
        if optimized.get("resampled") and optimized.get("resolution"):
            note_bits.append(f"分辨率 {str(optimized.get('resolution')).replace('->', '→')}")
        if optimized.get("lossy"):
            note_bits.append(f"有损 q{optimized.get('quality')}")
        elif optimized.get("reencoded"):
            note_bits.append("无损重编码")
        if optimized.get("alpha_flattened"):
            note_bits.append("透明通道已丢弃")
        if optimized.get("gif_flattened"):
            note_bits.append("动画仅保留首帧")
        if note_bits:
            ident = _identify(item)
            losses.append(f"{ident}（{'，'.join(note_bits)}）" if ident else f"（{'，'.join(note_bits)}）")
    if losses:
        parts.append(f"为控制传输体积已做处理：{'；'.join(losses)}。")

    if dropped:
        rendered = "；".join(f"{ident}：{reason_label(reason)}" for ident, reason in dropped)
        parts.append(f"未送入 {len(dropped)} 张（{rendered}）。未送入的图片内容不可推断，不要据此作答。")
    if any(
        isinstance(item.get("optimized"), dict)
        and (item["optimized"].get("lossy") or item["optimized"].get("resampled"))
        for item in sent
    ):
        parts.append('若细节（如小字、代码）看不清，可用 load_images 的 detail="original" 重新读取原图。')
    if max_images and len(sent) >= max_images:
        parts.append(f"本轮视觉证据最多同时送入 {max_images} 张。")
    return "".join(parts)
