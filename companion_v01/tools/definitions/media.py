"""Music search, remote-media acquisition and media-inspection tool contracts."""
from __future__ import annotations

from capcore import CapabilityToolSpec


# RemoteMediaMixin.fetch_media_from_urls returns ok/items/failed: ``items`` are
# the stored attachment records (opaque here) and ``failed`` carries one entry
# per rejected link. ``error`` on inspect_media_info is a probe reason
# (source_not_found / ffprobe_not_found / ffprobe_failed), kept as a string so a
# new probe failure cannot turn a real answer into a contract violation.
FETCH_MEDIA_FROM_URL_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "至少有一个链接真正下载成功时才为 true；部分成功也是 true，看 failed。",
        },
        "items": {
            "type": "array",
            "description": "已入库的附件记录，可直接用其中的句柄继续操作；内部字段不作为稳定契约。",
            "items": {"type": "object"},
        },
        "failed": {
            "type": "array",
            "description": "被拒绝或下载失败的链接；每个条目说明是哪一个、为什么失败。",
            "items": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "公开显示的来源域名或链接。"},
                    "error": {"type": "string", "description": "失败原因，面向人可读。"},
                    "index_label": {"type": "string", "description": "这条对应请求里的第几个链接。"},
                },
            },
        },
        "text": {
            "type": "string",
            "description": "没有结构化业务字段时，这里是可直接引用的回执正文。",
        },
    },
    "required": ["ok"],
}

INSPECT_MEDIA_INFO_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "媒体参数是否真的读出来了。"},
        "source": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "解析到的媒体来源记录；没找到来源时为 null。",
        },
        "media_info": {
            "anyOf": [{"type": "object"}, {"type": "null"}],
            "description": "时长、编码、采样率、声道、码率、分辨率、帧率等实际探测结果；字段随容器格式变化，未逐项固定。",
        },
        "error": {
            "type": "string",
            "description": "探测失败原因，例如 source_not_found / ffprobe_not_found / ffprobe_failed。",
        },
        "text": {
            "type": "string",
            "description": "没有结构化业务字段时，这里是可直接引用的回执正文。",
        },
    },
    "required": ["ok"],
}


# MusicSearchMixin only asks the desktop channel to open a public search page:
# a succeeded status means the open request reached the bound device, never that
# the page loaded, logged in or played. ``platform``/``url`` are always present so
# a program consumer can tell which request the receipt belongs to.
OPEN_MUSIC_SEARCH_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "description": (
                "桌面打开请求的真实结果，例如 succeeded、failed、execution_unknown、"
                "unavailable_before_dispatch、blocked；succeeded 只表示请求已被执行端接收，不表示页面已加载或歌曲已播放。"
            ),
        },
        "platform": {
            "type": "string",
            "enum": ["qq_music", "netease_music", "bilibili", "youtube"],
            "description": "实际使用的音乐平台；缺省为 qq_music。",
        },
        "platform_label": {"type": "string", "description": "平台显示名，仅用于自然说明。"},
        "title": {"type": "string", "description": "实际用于搜索的歌曲名。"},
        "artist": {"type": "string", "description": "规范化后的歌手名；未提供时为空字符串。"},
        "query": {"type": "string", "description": "实际提交给平台的搜索词（歌名 + 歌手）。"},
        "label": {"type": "string", "description": "页面标题用的短标签。"},
        "url": {"type": "string", "description": "实际交给桌面打开通道的公开搜索页 URL。"},
        "reason": {"type": "string", "description": "失败或未确认成功时的原因 token；成功分支不提供。"},
    },
    "required": ["status", "platform", "url"],
    "additionalProperties": True,
}


OPEN_MUSIC_SEARCH_TOOL_SPEC = CapabilityToolSpec(
    capability_id="open_music_search",
    display_name="Open music search",
    description=(
        "Open a public music platform search page on the desktop browser for the user to find a song. "
        "Does not auto-play, log in, or download."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "title": {"type": "string", "maxLength": 120, "description": "Song title to search for."},
            "artist": {"type": "string", "maxLength": 80, "description": "Optional artist name."},
            "platform": {"type": "string", "enum": ["qq_music", "netease_music", "bilibili", "youtube"], "description": "Music platform. Default qq_music."},
        },
        "required": ["title"],
    },
    output_schema=OPEN_MUSIC_SEARCH_OUTPUT_SCHEMA,
    risk="medium",
    confirm="first_time",
    effects=("browser_open",),
    visible_in=("desktop",),
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=4096,
)
FETCH_MEDIA_FROM_URL_TOOL_SPEC = CapabilityToolSpec(
    capability_id="fetch_media_from_url",
    display_name="Fetch media from URL",
    description=(
        "Download a public video or audio URL into the current workspace so it can be inspected, "
        "transcribed, converted, or sent. Does not handle login-required, paid, or DRM-protected links."
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "maxLength": 1600, "description": "Public media URL to download."},
            "urls": {"type": "array", "items": {"type": "string", "maxLength": 1600}, "maxItems": 5, "description": "Multiple public URLs for batch download."},
            "preferred_title": {"type": "string", "maxLength": 120, "description": "Optional title for the downloaded item."},
        },
        "required": [],
    },
    risk="medium",
    confirm="first_time",
    effects=("file_download",),
    visible_in=("desktop", "qq"),
    output_schema=FETCH_MEDIA_FROM_URL_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="idempotent",
    max_result_bytes=8192,
)


INSPECT_MEDIA_INFO_TOOL_SPEC = CapabilityToolSpec(
    capability_id="inspect_media_info",
    display_name="Inspect media info",
    description="Read media specs (duration, codec, sample rate, channels, bitrate, resolution, fps) of an existing file. Read-only.",
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "source_id": {"type": "string", "maxLength": 120, "description": "Handle of an existing media item, e.g. file_001 / audio_001 / gen_001."},
        },
        "required": ["source_id"],
    },
    risk="low",
    confirm="never",
    effects=(),
    visible_in=("desktop", "qq"),
    output_schema=INSPECT_MEDIA_INFO_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    execution_class="sync",
    idempotency="read_only",
    max_result_bytes=4096,
)
