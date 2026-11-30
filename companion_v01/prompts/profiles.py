"""Select prompt modules and QQ identity rules for the current client."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from companion_v01.channels.protocol import ClientMode, ClientProtocolContext, normalize_client_mode
from companion_v01.care.prompt import CARE_SYSTEM_BLOCK_IDS
from .blocks import (
    CURRENT_ASSISTANT_STATE_MARKER,
    DESKTOP_PET_SYSTEM_BLOCKS,
    QQ_TEXT_SYSTEM_BLOCKS,
    SCENE_LIVE2D_SYSTEM_BLOCKS,
    SCENE_STATIC_SYSTEM_BLOCKS,
    build_desktop_pet_system_prompt,
    build_qq_text_system_prompt,
    build_scene_static_system_prompt,
    build_system_prompt,
)


class PromptModule(str, Enum):
    EXTRA_CONTEXT = "extra_context"
    CURRENT_VISUAL_STATE = "current_visual_state"
    SCENE_OBSERVATION = "scene_observation"
    OUTFIT_OBSERVATION = "outfit_observation"
    RESOURCE_MANIFEST = "resource_manifest"
    PERSONA = "persona"
    DOMAIN_PROFILE = "domain_profile"
    TOOLS = "tools"


SCENE_STATIC_PROMPT_MODULES = (
    PromptModule.EXTRA_CONTEXT.value,
    PromptModule.CURRENT_VISUAL_STATE.value,
    PromptModule.SCENE_OBSERVATION.value,
    PromptModule.OUTFIT_OBSERVATION.value,
    PromptModule.RESOURCE_MANIFEST.value,
    PromptModule.PERSONA.value,
    PromptModule.TOOLS.value,
)


QQ_TEXT_MODE_PROMPT = """
Active mode: qq_text.
Standard reply:
<line emotion="normal">主人，我在哦。</line>

Rules:
- Use `<line emotion="...">...</line>` (you may output multiple `<line>` entries when emotion shifts).
- When deliberate silence applies, output only `<silent/>`.
- Append trailing `<meta>{...}</meta>` (`memory_metadata` or other explicitly enabled extension fields) only when needed.
""".strip()


@dataclass(frozen=True)
class PromptProfile:
    id: str
    mode: ClientMode
    modules: tuple[str, ...] = field(default_factory=tuple)
    system_block_ids: tuple[str, ...] = field(default_factory=tuple)
    fallback_profile_id: str = ""
    system_prompt_override: str = ""
    fast_mode_prompt: str = ""
    debug_mode_prompt: str = ""
    supports_thought_debug: bool = True

    def includes(self, module: PromptModule | str) -> bool:
        key = module.value if isinstance(module, PromptModule) else str(module or "").strip()
        return key in set(self.modules)

    def mode_prompt_override(self, *, debug_enabled: bool) -> str:
        return self.debug_mode_prompt if debug_enabled else self.fast_mode_prompt

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "mode": self.mode.value,
            "modules": list(self.modules),
            "system_block_ids": list(self.system_block_ids),
            "fallback_profile_id": self.fallback_profile_id,
            "supports_thought_debug": self.supports_thought_debug,
        }


def configure_qq_conversation_prompt(
    profile: PromptProfile, *, session_id: str, current_actor_relation: str,
) -> PromptProfile:
    """Select stable QQ rules without changing the shared base profile."""
    if getattr(profile, "mode", None) != ClientMode.QQ_TEXT:
        return profile
    conversation = str(session_id or "")
    block_id = (
        "qq_group_context" if conversation.startswith("qq_group_")
        else "qq_non_owner_private_relation"
        if conversation.startswith("qq_pri_") and current_actor_relation == "participant"
        else ""
    )
    scoped_ids = {"qq_group_context", "qq_non_owner_private_relation"}
    blocks = tuple(key for key in profile.system_block_ids if key not in scoped_ids)
    if block_id:
        position = blocks.index("current_assistant_state") if "current_assistant_state" in blocks else len(blocks)
        blocks = (*blocks[:position], block_id, *blocks[position:])
    if blocks == profile.system_block_ids:
        return profile
    system = profile.system_prompt_override
    for key in profile.system_block_ids:
        if key in scoped_ids:
            system = system.replace(build_system_prompt(key), "").strip()
    if block_id:
        text = build_system_prompt(block_id)
        if CURRENT_ASSISTANT_STATE_MARKER in system:
            system = system.replace(CURRENT_ASSISTANT_STATE_MARKER, text + "\n\n" + CURRENT_ASSISTANT_STATE_MARKER, 1)
        else:
            system = "\n\n".join(part for part in (system, text) if part)
    # A format example must not address a verified non-owner as the owner.
    non_owner_private = block_id == "qq_non_owner_private_relation"
    return replace(
        profile, system_block_ids=blocks, system_prompt_override=system,
        fast_mode_prompt=profile.fast_mode_prompt.replace("主人，我在哦。", "你好，我在哦。") if non_owner_private else profile.fast_mode_prompt,
        debug_mode_prompt=profile.debug_mode_prompt.replace("主人，我在哦。", "你好，我在哦。") if non_owner_private else profile.debug_mode_prompt,
    )


class PromptProfileRegistry:
    def __init__(self) -> None:
        self._profiles: dict[ClientMode, PromptProfile] = {
            ClientMode.SCENE_STATIC: PromptProfile(
                id=ClientMode.SCENE_STATIC.value,
                mode=ClientMode.SCENE_STATIC,
                modules=SCENE_STATIC_PROMPT_MODULES,
                system_block_ids=SCENE_STATIC_SYSTEM_BLOCKS,
                system_prompt_override=build_scene_static_system_prompt(),
            ),
            ClientMode.SCENE_LIVE2D: PromptProfile(
                id=ClientMode.SCENE_LIVE2D.value,
                mode=ClientMode.SCENE_LIVE2D,
                modules=(
                    PromptModule.EXTRA_CONTEXT.value,
                    PromptModule.CURRENT_VISUAL_STATE.value,
                    PromptModule.SCENE_OBSERVATION.value,
                    PromptModule.OUTFIT_OBSERVATION.value,
                    PromptModule.RESOURCE_MANIFEST.value,
                    PromptModule.PERSONA.value,
                    PromptModule.TOOLS.value,
                ),
                system_block_ids=SCENE_LIVE2D_SYSTEM_BLOCKS,
                system_prompt_override=build_scene_static_system_prompt(),
            ),
            ClientMode.DESKTOP_PET: PromptProfile(
                id=ClientMode.DESKTOP_PET.value,
                mode=ClientMode.DESKTOP_PET,
                modules=(
                    PromptModule.EXTRA_CONTEXT.value,
                    PromptModule.CURRENT_VISUAL_STATE.value,
                    PromptModule.RESOURCE_MANIFEST.value,
                    PromptModule.OUTFIT_OBSERVATION.value,
                    PromptModule.PERSONA.value,
                    PromptModule.TOOLS.value,
                ),
                system_block_ids=DESKTOP_PET_SYSTEM_BLOCKS,
                system_prompt_override=build_desktop_pet_system_prompt(),
                fast_mode_prompt=(
                    "Active mode: desktop_pet.\n"
                    "Standard reply:\n"
                    '<line emotion="normal">主人，我在哦。</line>\n'
                    "Split into multiple `<line>` tags when expression shifts; output `<silent/>` for deliberate silence; "
                    "append `<code>...</code>` or `<meta>{...}</meta>` only when needed."
                ),
                debug_mode_prompt=(
                    "Active mode: desktop_pet (debug).\n"
                    "Standard reply:\n"
                    "<thought>用户只是和我打招呼，我应该自然回应。</thought>\n"
                    '<line emotion="normal">主人，我在哦。</line>\n'
                    "Append `<code>...</code>` or `<meta>{...}</meta>` only when needed."
                ),
            ),
            ClientMode.QQ_TEXT: PromptProfile(
                id=ClientMode.QQ_TEXT.value,
                mode=ClientMode.QQ_TEXT,
                modules=(
                    PromptModule.EXTRA_CONTEXT.value,
                    PromptModule.PERSONA.value,
                    PromptModule.DOMAIN_PROFILE.value,
                    PromptModule.TOOLS.value,
                ),
                supports_thought_debug=False,
                system_block_ids=QQ_TEXT_SYSTEM_BLOCKS,
                system_prompt_override=build_qq_text_system_prompt(),
                fast_mode_prompt=QQ_TEXT_MODE_PROMPT,
                debug_mode_prompt=QQ_TEXT_MODE_PROMPT,
            ),
        }

        self._care_disabled_profiles = {
            mode: self._without_care(profile)
            for mode, profile in self._profiles.items()
        }

    @staticmethod
    def _without_care(profile: PromptProfile) -> PromptProfile:
        system_block_ids = tuple(
            block_id for block_id in profile.system_block_ids if block_id not in CARE_SYSTEM_BLOCK_IDS
        )
        return replace(
            profile,
            system_block_ids=system_block_ids,
            system_prompt_override=build_system_prompt(*system_block_ids),
        )

    def resolve(self, client_context: ClientProtocolContext | None, *, care_enabled: bool = True) -> PromptProfile:
        mode = ClientMode.SCENE_STATIC
        if client_context is not None:
            mode = client_context.effective_mode
        profiles = self._profiles if care_enabled else self._care_disabled_profiles
        profile = profiles.get(mode) or profiles[ClientMode.SCENE_STATIC]
        if client_context is not None and client_context.has_capability("scene_presentation_v1"):
            from ..scene.presentation.model_contract import scene_prompt_profile
            return scene_prompt_profile(profile)
        return profile

    def get(self, mode: ClientMode | str, *, care_enabled: bool = True) -> PromptProfile:
        key = mode if isinstance(mode, ClientMode) else normalize_client_mode(mode)
        profiles = self._profiles if care_enabled else self._care_disabled_profiles
        return profiles.get(key) or profiles[ClientMode.SCENE_STATIC]
