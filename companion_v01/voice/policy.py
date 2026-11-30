"""Original character speech policy and provider execution caption."""
from __future__ import annotations
import re
from companion_v01.characters.pack_config import load_character_speech_config


IRODORI_CAPTION_MAX_CHARS = 80


def irodori_caption(style):
    """Bound execution metadata without rewriting the model's original intent."""
    caption = str(style or "").strip()
    if not caption:
        return "", ""
    from companion_v01.prompts.history.assistant import ARCHIVED_STYLE
    if caption in (ARCHIVED_STYLE, "[archived]"):
        return "", "caption_archived"
    if len(caption) > IRODORI_CAPTION_MAX_CHARS:
        return "", "caption_too_long"
    if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", caption):
        return "", "legacy_style_id"
    if any(ord(char) < 32 and char not in "\n\t" for char in caption):
        return "", "caption_invalid"
    return caption, ""


def character_speech_policy(engine, pack_id, *, provider_id=None):
    raw = load_character_speech_config(getattr(engine, "desktop_pet_character_resources", None), pack_id)
    if raw.get("enabled") is not True:
        return {}
    language = str(raw.get("language") or "").strip()
    if not language or len(language) > 30:
        return {}
    from companion_v01.voice.tts.selection import IRODORI_PROVIDER_ID, select_tts_provider
    if provider_id is None:
        builder = getattr(getattr(engine, "desktop_pet_character_resources", None), "build_character_voice_preference", None)
        try:
            preference = builder(pack_id) if callable(builder) else {}
        except Exception:
            preference = {}
        provider_id = select_tts_provider(preference or {}).provider_id
    if provider_id == IRODORI_PROVIDER_ID:
        # Irodori selects a registered speaker directly. GPT reference mappings
        # are neither prerequisites nor options for its model-facing contract.
        return {"language": language, "style_mode": "description"}
    styles = {}
    for name, item in (raw.get("styles") or {}).items() if isinstance(raw.get("styles"), dict) else ():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", str(name)) or not isinstance(item, dict):
            continue
        profile = str(item.get("profile_id") or "").strip()
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", profile):
            continue
        styles[name] = {"profile_id": profile, "description": str(item.get("description") or "")[:80]}
    default = str(raw.get("default_style") or "").strip()
    if default not in styles:
        return {}
    return {"language": language, "default_style": default, "styles": styles}
