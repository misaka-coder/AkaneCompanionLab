"""Read existing observations and present bounded evidence to the chat model."""
from __future__ import annotations
from typing import Any

class VisionContextMixin:
    """Use the state owned by VisionObservationService."""

    def build_scene_prompt_context(
        self,
        *,
        visual_payload: dict[str, Any] | None,
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> str:
        target = self._resolve_scene_target(
            visual_payload=visual_payload or {},
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        if target is None:
            return ""

        observation = self.store.get_vision_observation(
            observation_type=target.observation_type,
            resource_fingerprint=target.resource_fingerprint,
            prompt_version=target.prompt_version,
        )
        if (
            observation is None or self._should_retry_observation(observation)
        ) and self.settings.vision_auto_scene_observe:
            self.schedule_scene_observation(
                visual_payload=visual_payload or {},
                extra_bgm_tracks=extra_bgm_tracks,
                extra_scene_groups=extra_scene_groups,
                extra_character_outfits=extra_character_outfits,
            )
            return ""
        if observation is None or str(observation.get("status") or "") != "ready":
            return ""
        return self._format_observation_prompt(
            heading="当前场景沉浸观察：",
            observation=observation,
        )

    def build_outfit_prompt_context(
        self,
        *,
        visual_payload: dict[str, Any] | None,
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> str:
        target = self._resolve_outfit_target(
            visual_payload=visual_payload or {},
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        if target is None:
            return ""

        observation = self.store.get_vision_observation(
            observation_type=target.observation_type,
            resource_fingerprint=target.resource_fingerprint,
            prompt_version=target.prompt_version,
        )
        if (
            observation is None or self._should_retry_observation(observation)
        ) and self.settings.vision_auto_outfit_observe:
            self.schedule_outfit_observation(
                visual_payload=visual_payload or {},
                extra_bgm_tracks=extra_bgm_tracks,
                extra_scene_groups=extra_scene_groups,
                extra_character_outfits=extra_character_outfits,
            )
            return ""
        if observation is None or str(observation.get("status") or "") != "ready":
            return ""
        return self._format_observation_prompt(
            heading="当前服装体感观察：",
            observation=observation,
        )

    def _format_observation_prompt(self, *, heading: str, observation: dict[str, Any]) -> str:
        card = dict(observation.get("observation") or {})
        lines = [heading]
        summary = str(card.get("summary") or observation.get("summary") or "").strip()
        if summary:
            lines.append(f"- summary: {summary}")
        appearance_traits = [str(item).strip() for item in card.get("appearance_traits") or [] if str(item).strip()]
        if appearance_traits:
            lines.append(f"- appearance_traits: {', '.join(appearance_traits)}")
        entities = [str(item).strip() for item in card.get("entities") or [] if str(item).strip()]
        if entities:
            lines.append(f"- entities: {', '.join(entities)}")
        mood_tags = [str(item).strip() for item in card.get("mood_tags") or [] if str(item).strip()]
        if mood_tags:
            lines.append(f"- mood_tags: {', '.join(mood_tags)}")
        uncertainty = [str(item).strip() for item in card.get("uncertainty") or [] if str(item).strip()]
        if uncertainty:
            lines.append(f"- uncertainty: {', '.join(uncertainty)}")
        return "\n".join(lines)
