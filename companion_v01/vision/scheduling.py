"""Schedule or ensure observations with the existing retry and shutdown rules."""
from __future__ import annotations
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any
from .contracts import VisionTarget

logger = logging.getLogger("akane.vision")
VISION_ERROR_RETRY_COOLDOWN_SECONDS = 300


def _safe_log_identifier(value: Any, *, fallback: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.:@+-]", "_", str(value or "").strip())[:120]
    return text or fallback

def _safe_vision_error_for_log(exc: Exception) -> str:
    """Keep a bounded diagnostic while excluding secrets and host paths."""

    text = str(exc or "").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"(?i)\bbearer\s+[^\s]+", "Bearer [redacted]", text)
    text = re.sub(
        r"(?i)\b(api[_-]?key|password|secret|token|authorization)\s*[:=]\s*[^\s,;]+",
        r"\1=[redacted]",
        text,
    )
    text = re.sub(r"(?P<quote>[\"'])(?:[A-Za-z]:[\\/]|\\\\)[^\"'\r\n]+(?P=quote)", "[local_path]", text)
    text = re.sub(r"(?<![\w/])(?:[A-Za-z]:[\\/]|\\\\)[^\r\n,;|<>]*", "[local_path]", text)
    text = re.sub(r"(?<![A-Za-z0-9:])/(?:home|Users|opt|var|tmp|srv|mnt|media)/[^\s,;|<>]+", "[local_path]", text)
    return (text.strip() or "provider_request_failed")[:300]


class VisionSchedulingMixin:
    """Use the one service job registry, client and callback."""

    def schedule_scene_observation(
        self,
        *,
        visual_payload: dict[str, Any],
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        target = self._resolve_scene_target(
            visual_payload=visual_payload,
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        if target is None:
            return None
        return self._schedule_target(target)

    def schedule_outfit_observation(
        self,
        *,
        visual_payload: dict[str, Any],
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        target = self._resolve_outfit_target(
            visual_payload=visual_payload,
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        if target is None:
            return None
        return self._schedule_target(target)

    def ensure_scene_observation(
        self,
        *,
        visual_payload: dict[str, Any],
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        target = self._resolve_scene_target(
            visual_payload=visual_payload,
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        if target is None:
            return None
        return self._ensure_target(target)

    def ensure_outfit_observation(
        self,
        *,
        visual_payload: dict[str, Any],
        extra_bgm_tracks: list[dict[str, Any]] | None = None,
        extra_scene_groups: list[dict[str, Any]] | None = None,
        extra_character_outfits: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        target = self._resolve_outfit_target(
            visual_payload=visual_payload,
            extra_bgm_tracks=extra_bgm_tracks,
            extra_scene_groups=extra_scene_groups,
            extra_character_outfits=extra_character_outfits,
        )
        if target is None:
            return None
        return self._ensure_target(target)

    def schedule_attachment_image_observation(
        self,
        *,
        attachment: dict[str, Any] | None,
        source_path: Path,
    ) -> dict[str, Any] | None:
        target = self._resolve_attachment_image_target(
            attachment=attachment,
            source_path=Path(source_path),
        )
        if target is None:
            return None
        return self._schedule_target(target)

    def _schedule_target(self, target: VisionTarget) -> dict[str, Any] | None:
        existing = self.store.get_vision_observation(
            observation_type=target.observation_type,
            resource_fingerprint=target.resource_fingerprint,
            prompt_version=target.prompt_version,
        )
        if self._can_reuse_existing_observation(existing):
            return existing

        override = self._load_override_observation(
            target.source_path,
            observation_type=target.observation_type,
        )
        if override is not None:
            saved = self._save_observation(
                target=target,
                status="ready",
                observation=override,
                provider="override",
                model_name="override",
            )
            self._notify_observation_ready(target=target, observation=saved)
            return saved

        if self._client is None and self._analyze_image_fn == self._analyze_with_remote_model:
            return existing

        pending = self._save_observation(
            target=target,
            status="pending",
            observation={},
            provider=self._provider_label(),
            model_name=self.settings.vision_model_name,
        )
        job_key = self._job_key(target)
        with self._lock:
            if self._closing.is_set():
                return pending
            if job_key in self._jobs_in_flight:
                return pending
            self._jobs_in_flight.add(job_key)

        thread = threading.Thread(
            target=self._run_observation_job,
            args=(target, job_key),
            name=f"akane-vision-{target.observation_type}",
            daemon=False,
        )
        with self._lock:
            self._threads.add(thread)
        thread.start()
        return pending

    def _can_reuse_existing_observation(self, observation: dict[str, Any] | None) -> bool:
        if not isinstance(observation, dict):
            return False
        status = str(observation.get("status") or "").strip().lower()
        if status == "ready":
            return True
        if status in {"pending", "running"}:
            return not self._should_retry_observation(observation)
        return False

    def _should_retry_observation(self, observation: dict[str, Any] | None) -> bool:
        if not isinstance(observation, dict):
            return False
        status = str(observation.get("status") or "").strip().lower()
        if status not in {"error", "pending", "running"}:
            return False

        updated_at = int(observation.get("updated_at") or 0)
        if updated_at <= 0:
            return True
        age_seconds = max(0, int(time.time()) - updated_at)
        if status == "error":
            return age_seconds >= VISION_ERROR_RETRY_COOLDOWN_SECONDS
        if status == "pending":
            return age_seconds >= 15
        running_stale_seconds = max(int(self.settings.vision_request_timeout) + 30, 180)
        return age_seconds >= running_stale_seconds

    def _ensure_target(self, target: VisionTarget) -> dict[str, Any] | None:
        existing = self.store.get_vision_observation(
            observation_type=target.observation_type,
            resource_fingerprint=target.resource_fingerprint,
            prompt_version=target.prompt_version,
        )
        if existing is not None and str(existing.get("status") or "") == "ready":
            return existing

        override = self._load_override_observation(
            target.source_path,
            observation_type=target.observation_type,
        )
        if override is not None:
            saved = self._save_observation(
                target=target,
                status="ready",
                observation=override,
                provider="override",
                model_name="override",
            )
            self._notify_observation_ready(target=target, observation=saved)
            return saved

        if self._client is None and self._analyze_image_fn == self._analyze_with_remote_model:
            return existing

        return self._observe_target(target)

    def _run_observation_job(self, target: VisionTarget, job_key: str) -> None:
        try:
            self._observe_target(target)
        finally:
            with self._lock:
                self._jobs_in_flight.discard(job_key)
                self._threads.discard(threading.current_thread())

    def _observe_target(self, target: VisionTarget) -> dict[str, Any] | None:
        if self._closing.is_set():
            return None
        try:
            self._save_observation(
                target=target,
                status="running",
                observation={},
                provider=self._provider_label(),
                model_name=self.settings.vision_model_name,
            )
            observation = self._normalize_observation_card(
                self._analyze_image_fn(target), observation_type=target.observation_type
            )
            saved = self._save_observation(
                target=target,
                status="ready",
                observation=observation,
                provider=self._provider_label(),
                model_name=self.settings.vision_model_name,
            )
            self._notify_observation_ready(target=target, observation=saved)
            return saved
        except Exception as exc:
            logger.warning(
                "Vision observation failed target=%s observation_type=%s error_type=%s message=%s",
                _safe_log_identifier(target.target_id, fallback="unknown"),
                _safe_log_identifier(target.observation_type, fallback="unknown"),
                exc.__class__.__name__,
                _safe_vision_error_for_log(exc),
            )
            saved = self._save_observation(
                target=target,
                status="error",
                observation={},
                error_message=str(exc),
                provider=self._provider_label(),
                model_name=self.settings.vision_model_name,
            )
            self._notify_observation_ready(target=target, observation=saved)
            return saved

    def _notify_observation_ready(self, *, target: VisionTarget, observation: dict[str, Any]) -> None:
        callback = self._on_observation_ready
        if callback is None:
            return
        try:
            callback(target, observation)
        except Exception as exc:
            logger.warning("Vision observation ready hook failed for %s: %s", target.target_id, exc)

    def _job_key(self, target: VisionTarget) -> str:
        return f"{target.observation_type}:{target.resource_fingerprint}:{target.prompt_version}"
