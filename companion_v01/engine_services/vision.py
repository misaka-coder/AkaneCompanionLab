"""Connect observation scheduling and completion to their real domain owners."""
from __future__ import annotations
import logging
from typing import Any
from ..store import MemoryStore
from ..vision.contracts import VisionTarget
from ..materials.inbox.image_observations import apply_attachment_image_observation
from .visual_state import coerce_visual_payload

logger = logging.getLogger("akane.vision_router")
host_logger = logging.getLogger("akane.engine")


class VisionObservationRouter:
    """Dispatch completed evidence; domain services own resulting business state."""

    def __init__(self, *, store: MemoryStore, attachment_service: Any | None = None) -> None:
        self.store = store
        self.attachment_service = attachment_service

    def handle(self, target: VisionTarget, observation: dict[str, Any]) -> None:
        observation_type = str(getattr(target, "observation_type", "") or "").strip()
        if observation_type == "attachment_image":
            apply_attachment_image_observation(
                store=self.store, inbox=getattr(self, "attachment_service", None),
                target=target, observation=observation,
            )
            return
        logger.debug("Ignoring vision observation type with no side effect: %s", observation_type)


def schedule_visual_observations_for_payload(
    engine: Any,
    *,
    payload: dict[str, Any] | None,
) -> None:
    if engine.vision_service is None or not isinstance(payload, dict):
        return

    visual_payload = coerce_visual_payload(payload)
    if visual_payload:
        try:
            engine.vision_service.schedule_scene_observation(visual_payload=visual_payload)
        except Exception as exc:
            host_logger.warning("schedule scene observation failed: %s", exc)
        try:
            engine.vision_service.schedule_outfit_observation(visual_payload=visual_payload)
        except Exception as exc:
            host_logger.warning("schedule outfit observation failed: %s", exc)


def handle_ready_visual_observation(
    engine: Any,
    target: Any,
    observation: dict[str, Any],
) -> None:
    engine.vision_observation_router.handle(target, observation)


class VisionEngineMixin:
    """Connect the existing service and completion router to the host API."""

    _schedule_visual_observations_for_payload = schedule_visual_observations_for_payload
    _handle_ready_visual_observation = handle_ready_visual_observation
