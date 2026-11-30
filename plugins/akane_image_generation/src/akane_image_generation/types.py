from __future__ import annotations

import io
import warnings
from dataclasses import dataclass, field

from PIL import Image


class ImageError(RuntimeError):
    def __init__(self, code, *, retryable=False, http_status=0, rejected_parameter=""):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.http_status = http_status
        self.rejected_parameter = rejected_parameter
        self.notices = ()
        self.timings = dict.fromkeys(("request_ms", "response_ms", "decode_ms", "cleanup_ms", "total_ms"), 0)


@dataclass(frozen=True)
class ImageMaterial:
    data: bytes = field(repr=False)
    output_format: str
    media_type: str
    width: int
    height: int
    has_alpha: bool = False
    frame_count: int = 1
    duration_ms: int = 0


@dataclass(frozen=True)
class ImageResult:
    images: tuple[ImageMaterial, ...]
    requested_count: int
    notices: tuple[str, ...] = ()
    timings: dict[str, int] = field(default_factory=dict)


def inspect_image(data, *, reference=False, mask=False, max_bytes=25 * 1024 * 1024):
    if not isinstance(data, bytes) or not data or len(data) > max_bytes:
        raise ImageError("image_size_limit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as picture:
                fmt = str(picture.format).lower()
                width, height = picture.size
                if width < 1 or height < 1 or width * height > 40_000_000:
                    raise ImageError("image_pixel_limit")
                if fmt not in {"png", "jpeg", "webp", "gif"}:
                    raise ImageError("unsupported_image_format")
                alpha = "A" in picture.getbands() or "transparency" in picture.info
                if mask and (fmt != "png" or not alpha):
                    raise ImageError("mask_requires_png_alpha")
                picture.verify()
            with Image.open(io.BytesIO(data)) as picture:
                picture.load()
                frame_count = int(getattr(picture, "n_frames", 1))
                duration_ms = 0
                if not reference and fmt == "gif":
                    if frame_count > 16 or width * height * frame_count > 40_000_000:
                        raise ImageError("image_animation_limit")
                    for index in range(frame_count):
                        picture.seek(index)
                        picture.load()
                        duration_ms += max(0, int(picture.info.get("duration", 0)))
    except ImageError:
        raise
    except Exception:
        raise ImageError("invalid_image_data") from None
    return ImageMaterial(data, fmt, f"image/{fmt}", width, height, alpha, frame_count, duration_ms)


def runtime_health():
    """Actually exercise required codecs; do not send network probes."""
    try:
        for fmt in ("PNG", "JPEG", "WEBP", "GIF"):
            stream = io.BytesIO()
            Image.new("RGB", (2, 2), "blue").save(stream, format=fmt)
            inspect_image(stream.getvalue())
    except Exception:
        return {"status": "unavailable", "reason": "image_codec_unavailable"}
    return {"status": "runtime_ready", "reason": "provider_checked_on_invocation"}
