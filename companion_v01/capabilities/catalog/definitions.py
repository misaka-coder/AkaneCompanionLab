"""Catalogue wire constants, tool groups and known local probe targets."""

from __future__ import annotations

from dataclasses import dataclass


SCHEMA_VERSION = 1
TOOL_RUNTIME_ADAPTER = "tool_runtime"
PROFILE_CONFIG_PATH_TEMPLATE = "users_data/<profile_user_id>/capabilities/capabilities.yaml"
LOCAL_DISCOVERY_PATH = "users_data/_local/capabilities/discovery.json"


TOOL_GROUPS: dict[str, str] = {
    "retrieve_memory": "memory",
    "read_memory_timeline": "memory",
    "browse_memory": "memory",
    "open_memory": "memory",
    "load_character_context": "character_context",
    "fetch_media_from_url": "media",
    "inspect_attachment": "attachments",
    "load_images": "attachments",
    "read_attachment_section": "documents",
    "retry_attachment": "attachments",
    "clear_attachment_focus": "attachments",
    "inspect_media_info": "media",
    "inspect_generated_file": "generated_files",
    "send_file": "file_handoff",
    "send_sticker": "stickers",
    "manage_generated_file": "generated_files",
    "web_search": "web",
    "open_browser": "desktop_browser",
    "browser_page": "desktop_browser",
    "open_music_search": "music",
}


TOOL_USED_BY: dict[str, list[str]] = {
    "load_character_context": ["agent", "desktop_pet", "qq_text"],
    "load_images": ["agent", "desktop_pet", "qq_text"],
    "send_sticker": ["agent", "qq_text"],
    "web_search": ["agent", "desktop_pet", "qq_text", "web_scene"],
    "open_browser": ["agent", "desktop_pet"],
    "browser_page": ["agent", "desktop_pet", "qq_text"],
    "open_music_search": ["agent", "desktop_pet"],
}


@dataclass(frozen=True)
class LocalServiceProbe:
    id: str
    name: str
    type: str
    adapter: str
    endpoint: str
    host: str
    port: int


KNOWN_LOCAL_SERVICE_PROBES = (
    LocalServiceProbe(
        id="provider.comfyui.local",
        name="本地 ComfyUI",
        type="asset_processor",
        adapter="comfyui",
        endpoint="http://127.0.0.1:8188",
        host="127.0.0.1",
        port=8188,
    ),
    LocalServiceProbe(
        id="provider.tts.gpt_sovits.local",
        name="本地 GPT-SoVITS",
        type="tts_provider",
        adapter="gpt_sovits",
        endpoint="http://127.0.0.1:9880",
        host="127.0.0.1",
        port=9880,
    ),
    LocalServiceProbe(
        id="provider.tts.irodori.local",
        name="本地 Irodori-TTS",
        type="tts_provider",
        adapter="irodori",
        endpoint="http://127.0.0.1:9890",
        host="127.0.0.1",
        port=9890,
    ),
    LocalServiceProbe(
        id="provider.voice_conversion.rvc.local",
        name="本地 RVC WebUI",
        type="voice_conversion_provider",
        adapter="rvc_webui",
        endpoint="http://127.0.0.1:7899",
        host="127.0.0.1",
        port=7899,
    ),
)
