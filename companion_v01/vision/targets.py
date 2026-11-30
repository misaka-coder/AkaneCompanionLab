"""Adapt existing scene, outfit and material resources to observation targets."""
from __future__ import annotations
import hashlib
from pathlib import Path
from typing import Any
from .contracts import VisionTarget

class VisionTargetsMixin:
    """Resolve resources without owning their domain state."""

    def _resolve_scene_target(
        self,
        *,
        visual_payload: dict[str, Any],
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> VisionTarget | None:
        if self.resource_manifest is None:
            return None

        bundle = self.resource_manifest.resolve_visual_bundle(
            visual_payload,
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        major = bundle.get("major")
        minor = bundle.get("minor")
        background = bundle.get("background")
        if not isinstance(background, dict):
            return None

        public_path = str(background.get("path") or "").strip()
        source_path = self._resolve_public_path(public_path)
        if source_path is None or not source_path.exists():
            return None

        title_parts = [
            str((major or {}).get("name") or (major or {}).get("id") or "").strip(),
            str((minor or {}).get("name") or (minor or {}).get("id") or "").strip(),
            str(background.get("name") or background.get("id") or "").strip(),
        ]
        target_id = "::".join(
            part
            for part in [
                str((major or {}).get("id") or "").strip(),
                str((minor or {}).get("id") or "").strip(),
                str(background.get("id") or "").strip(),
            ]
            if part
        )
        hint_parts = [
            str((major or {}).get("description") or "").strip(),
            str((major or {}).get("ai_hint") or "").strip(),
            str((minor or {}).get("description") or "").strip(),
            str((minor or {}).get("ai_hint") or "").strip(),
            str(background.get("description") or "").strip(),
            str(background.get("ai_hint") or "").strip(),
        ]
        return VisionTarget(
            observation_type="scene",
            target_id=target_id,
            source_path=source_path,
            public_path=public_path,
            resource_fingerprint=self._fingerprint_file(source_path),
            prompt_version=self._current_prompt_version(),
            title=" / ".join(part for part in title_parts if part),
            hint_text=" ".join(part for part in hint_parts if part),
        )

    def _resolve_outfit_target(
        self,
        *,
        visual_payload: dict[str, Any],
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> VisionTarget | None:
        if self.resource_manifest is None:
            return None

        bundle = self.resource_manifest.resolve_visual_bundle(
            visual_payload,
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        outfit = bundle.get("outfit")
        if not isinstance(outfit, dict):
            return None

        representative_emotion = self._select_outfit_representative_emotion(
            outfit=outfit,
            fallback_emotion=bundle.get("emotion"),
        )
        if representative_emotion is None:
            return None

        public_path = str(representative_emotion.get("path") or "").strip()
        source_path = self._resolve_public_path(public_path)
        if source_path is None or not source_path.exists():
            return None

        hint_parts = [
            str(outfit.get("description") or "").strip(),
            str(outfit.get("ai_hint") or "").strip(),
            str(representative_emotion.get("description") or "").strip(),
            str(representative_emotion.get("ai_hint") or "").strip(),
        ]
        return VisionTarget(
            observation_type="outfit",
            target_id=str(outfit.get("id") or "").strip(),
            source_path=source_path,
            public_path=public_path,
            resource_fingerprint=self._fingerprint_file(source_path),
            prompt_version=self._current_prompt_version(),
            title=str(outfit.get("name") or outfit.get("id") or "当前服装").strip() or "当前服装",
            hint_text=" ".join(part for part in hint_parts if part),
        )

    def _resolve_attachment_image_target(
        self,
        *,
        attachment: dict[str, Any] | None,
        source_path: Path,
    ) -> VisionTarget | None:
        if not isinstance(attachment, dict):
            return None
        if str(attachment.get("kind") or "").strip().lower() != "image":
            return None
        if not source_path.exists() or not source_path.is_file():
            return None

        title = (
            str(attachment.get("summary_title") or "").strip()
            or str(attachment.get("origin_name") or "").strip()
            or str(attachment.get("attachment_handle") or "").strip()
            or "图片附件"
        )
        hint_parts = [
            str(attachment.get("attachment_handle") or "").strip(),
            str(attachment.get("origin_name") or "").strip(),
            str(attachment.get("short_hint") or "").strip(),
        ]
        return VisionTarget(
            observation_type="attachment_image",
            target_id=str(attachment.get("attachment_id") or "").strip(),
            source_path=source_path,
            public_path="",
            resource_fingerprint=self._fingerprint_file(source_path),
            prompt_version=self._current_prompt_version(),
            title=title,
            hint_text=" ".join(part for part in hint_parts if part),
            owner_profile_user_id=str(attachment.get("profile_user_id") or "").strip(),
            owner_session_id=str(attachment.get("session_id") or "").strip(),
        )

    def _select_outfit_representative_emotion(
        self,
        *,
        outfit: dict[str, Any],
        fallback_emotion: Any = None,
    ) -> dict[str, Any] | None:
        emotions = [emotion for emotion in list(outfit.get("emotions") or []) if isinstance(emotion, dict)]
        if not emotions and isinstance(fallback_emotion, dict):
            return fallback_emotion
        if not emotions:
            return None

        default_emotion_id = str((outfit.get("_meta") or {}).get("default_emotion") or "").strip()
        if default_emotion_id:
            for emotion in emotions:
                if str(emotion.get("id") or "").strip() == default_emotion_id:
                    return emotion
        return emotions[0]

    def _resolve_public_path(self, public_path: str) -> Path | None:
        normalized = str(public_path or "").strip()
        if normalized.startswith("/assets/"):
            relative = normalized.removeprefix("/assets/").strip("/")
            if not relative:
                return None
            return self.resource_manifest.assets_dir / Path(relative)
        return None

    def _fingerprint_file(self, path: Path) -> str:
        payload = path.read_bytes()
        stat = path.stat()
        digest = hashlib.sha1()
        digest.update(payload)
        digest.update(str(int(stat.st_mtime)).encode("utf-8"))
        digest.update(str(int(stat.st_size)).encode("utf-8"))
        return digest.hexdigest()
