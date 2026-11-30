"""Read only exact current-session image handles through the host port."""

from __future__ import annotations

from .client import BilibiliError


async def read_images(ctx, handles: list[str]) -> list[bytes]:
    if len(handles) > 9 or any(not isinstance(item, str) or not item.strip() or len(item) > 512 for item in handles):
        raise BilibiliError("image_handles_invalid")
    if len(set(handles)) != len(handles):
        raise BilibiliError("image_handles_duplicate")
    result = []
    total = 0
    for handle in handles:
        resource = await ctx.resources.open(handle, representation="original")
        if not resource.ok or resource.path is None:
            raise BilibiliError("image_resource_unavailable", details={"handle": handle, "reason": resource.reason})
        if resource.file_size <= 0 or resource.file_size > 8 * 1024 * 1024:
            raise BilibiliError("image_size_limit", details={"handle": handle, "max_bytes": 8 * 1024 * 1024})
        data = resource.path.read_bytes()
        total += len(data)
        if len(data) != resource.file_size or total > 20 * 1024 * 1024:
            raise BilibiliError("image_total_size_limit", details={"max_total_bytes": 20 * 1024 * 1024})
        validate_image_bytes(data)
        result.append(data)
    return result


def validate_image_bytes(data: bytes) -> None:
    from io import BytesIO
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in ("PNG", "JPEG", "MPO", "WEBP") or image.width * image.height > 36_000_000:
                raise BilibiliError("image_format_unsupported")
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise BilibiliError("image_invalid") from None
