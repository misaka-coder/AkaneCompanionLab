"""Read role-pack and persona context through existing host services."""
from __future__ import annotations

import logging
from typing import Any

from companion_v01.channels.protocol import ClientMode
from companion_v01.characters.persona_cards import PersonaCardService
from charpack_core.resource_manifest import ResourceManifest

host_logger = logging.getLogger("akane.engine")
class PersonaContextMixin:
    def _build_desktop_pet_character_pack_prompt_context(
        self,
        *,
        character_pack_id: str,
        resource_manifest: ResourceManifest | None = None,
        client_mode: str = ClientMode.DESKTOP_PET.value,
        preferred_outfit: str = "",
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> dict[str, str]:
        from companion_v01.conversation.targets import is_service_domain, registry_for
        if is_service_domain(character_pack_id):
            return registry_for(self).persona_context(character_pack_id)
        service = getattr(self, "desktop_pet_character_resources", None)
        if service is None or not character_pack_id:
            return {
                "system_context": "",
                "reference_context": "",
                "resource_context": "",
                "active_id": "",
            }
        builder = getattr(service, "build_persona_prompt_context", None)
        if builder is None:
            return {
                "system_context": "",
                "reference_context": "",
                "resource_context": "",
                "active_id": "",
            }
        try:
            context = builder(
                character_pack_id,
                resource_manifest=resource_manifest,
                client_mode=client_mode,
                preferred_outfit=preferred_outfit,
                extra_character_outfits=extra_character_outfits,
            )
        except Exception as exc:
            host_logger.warning("desktop pet character pack prompt context failed: %s", exc)
            return {
                "system_context": "",
                "reference_context": "",
                "resource_context": "",
                "active_id": "",
            }
        if not isinstance(context, dict):
            return {"system_context": "", "reference_context": "", "resource_context": "", "active_id": ""}
        from companion_v01.characters.pack_config import build_character_care_preference_context
        preference_context = build_character_care_preference_context(service, character_pack_id)
        return {**context, "system_context": "\n\n".join(part for part in (
            str(context.get("system_context") or ""), preference_context,
        ) if part)}

    @staticmethod
    def _merge_prompt_persona_contexts(*contexts: dict[str, Any]) -> dict[str, str]:
        system_parts: list[str] = []
        reference_parts: list[str] = []
        resource_parts: list[str] = []
        active_id = ""
        for context in contexts:
            if not isinstance(context, dict):
                continue
            system_context = str(context.get("system_context") or "").strip()
            reference_context = str(context.get("reference_context") or "").strip()
            resource_context = str(context.get("resource_context") or "").strip()
            current_active_id = str(context.get("active_id") or "").strip()
            if system_context:
                system_parts.append(system_context)
            if reference_context:
                reference_parts.append(reference_context)
            if resource_context:
                resource_parts.append(resource_context)
            if current_active_id:
                active_id = current_active_id
        return {
            "system_context": "\n\n".join(system_parts),
            "reference_context": "\n\n".join(reference_parts),
            "resource_context": "\n\n".join(resource_parts),
            "active_id": active_id,
        }

    def _get_persona_card_service(self) -> PersonaCardService | None:
        service = getattr(self, "persona_card_service", None)
        if service is not None:
            return service
        store = getattr(self, "store", None)
        if store is None:
            return None
        service = PersonaCardService(store=store)
        self.persona_card_service = service
        return service

    def _build_memory_compaction_persona_context(
        self,
        *,
        profile_user_id: str = "",
        session_id: str = "",
        character_pack_id: str = "",
    ) -> dict[str, str]:
        contexts: list[dict[str, Any]] = []
        if character_pack_id:
            contexts.append(
                self._build_desktop_pet_character_pack_prompt_context(
                    character_pack_id=character_pack_id,
                    resource_manifest=None,
                    client_mode="memory",
                )
            )
        return self._merge_prompt_persona_contexts(*contexts)
