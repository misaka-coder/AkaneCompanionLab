"""Prepare real images and connect them to the existing per-turn model target."""
from __future__ import annotations
from typing import Any

import config

from ...materials.references.image_normalize import limits_from_config
from ...materials.references.image_sources import image_source_metadata
from ...model_runtime.contracts import ModelExecutionTarget
from ...tools.contracts import ToolExecutionResult


class AgentImageInputsMixin:
    """Share image input logic across main turns, tools, steering and subagents."""

    def _extract_native_user_images(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        raw_images = payload.get("native_user_images") if isinstance(payload, dict) else None
        if not isinstance(raw_images, list):
            return []
        images: list[dict[str, Any]] = []
        for raw in raw_images[:5]:
            if not isinstance(raw, dict):
                continue
            data_url = str(raw.get("data_url") or "").strip()
            if not data_url.startswith("data:image/"):
                continue
            images.append(
                {
                    "data_url": data_url,
                    "attachment_id": str(raw.get("attachment_id") or "").strip(),
                    "attachment_handle": str(raw.get("attachment_handle") or "").strip(),
                    "title": str(raw.get("title") or "").strip()[:80],
                    **image_source_metadata(raw),
                }
            )
        return images

    @staticmethod
    def _build_native_user_image_prompt_context(images: list[dict[str, Any]]) -> str:
        labels: list[str] = []
        for image in images:
            label = (
                str(image.get("attachment_handle") or "").strip()
                or str(image.get("title") or "").strip()
                or str(image.get("attachment_id") or "").strip()
            )
            if label and label not in labels:
                labels.append(label)
        suffix = "、".join(labels[:5]) or f"{len(images)} 张图片"
        return (
            "【本轮原生图片】\n"
            f"系统已通过 provider 原生多模态通道提供 {len(images)} 张当前图片：{suffix}。\n"
            "请直接依据这些原始图片和用户本轮文字回答；工作台里的视觉摘要只是辅助证据。"
            "不要声称只能看到摘要，也不要把旧图片、角色立绘或历史附件当成本轮图片。"
        )

    def _steering_native_user_images(
        self,
        steers: list[Any],
        *,
        applied_source_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        applied = {
            str(source_id or "").strip()
            for source_id in list(applied_source_ids or [])
            if str(source_id or "").strip()
        }
        raw_images: list[dict[str, Any]] = []
        # When several inputs coalesce at one safe boundary, the newest image is
        # the most likely correction to the active task and must not be pushed
        # out by the five-image provider cap.
        for steer in reversed(list(steers or [])):
            source_id = str(getattr(steer, "source_id", "") or "").strip()
            if applied and source_id not in applied:
                continue
            raw_images.extend(
                dict(item)
                for item in list(getattr(steer, "native_user_images", ()) or [])
                if isinstance(item, dict)
            )
        return self._merge_model_image_inputs([], raw_images)

    def native_chat_vision_status(self, *, chat_model_override: str = "") -> dict[str, Any]:
        """Report the same loaded route used to prepare this turn's image request."""
        return self.llm.vision_target_status(chat_model_override=chat_model_override)

    def _resolve_turn_execution_target(
        self,
        *,
        has_real_images: bool,
        tool_image_upgrade: bool = False,
        chat_model_override: str = "",
    ) -> ModelExecutionTarget | dict[str, Any]:
        """Resolve the immutable per-turn model target through the runtime."""
        return self.llm.resolve_turn_execution_target(
            has_real_images=has_real_images,
            tool_image_upgrade=tool_image_upgrade,
            chat_model_override=chat_model_override,
        )

    def _recompute_turn_execution_target(
        self,
        *,
        current_target: Any,
        tool_results: list[ToolExecutionResult],
        chat_model_override: str = "",
    ) -> Any:
        """Re-resolve the model target after a tool batch, one-way only.

        - a vision target never downgrades back to chat;
        - a chat target upgrades to vision only when the tool batch produced
          real ``data:image/...`` model inputs (not OCR text, summaries or plain
          tool feedback);
        - image loading failures produce no upgrade and the batch never guesses.
        """
        tool_images = self._merge_tool_model_image_inputs([], list(tool_results or []))
        return self._upgrade_turn_execution_target_for_images(
            current_target=current_target,
            model_image_inputs=tool_images,
            chat_model_override=chat_model_override,
            tool_image_upgrade=True,
        )

    def _upgrade_turn_execution_target_for_images(
        self,
        *,
        current_target: Any,
        model_image_inputs: list[dict[str, Any]],
        chat_model_override: str = "",
        tool_image_upgrade: bool = False,
    ) -> Any:
        if current_target is not None and str(getattr(current_target, "role", "") or "") == "vision":
            return current_target
        if not self._merge_model_image_inputs([], model_image_inputs):
            return current_target
        return self._resolve_turn_execution_target(
            has_real_images=not tool_image_upgrade,
            tool_image_upgrade=tool_image_upgrade,
            chat_model_override=chat_model_override,
        )

    def prepare_native_image_inputs(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        attachment_ids: list[str],
        chat_model_override: str = "",
        timeout_seconds: float = 8.0,
    ) -> dict[str, Any]:
        native_status = self.native_chat_vision_status(chat_model_override=chat_model_override)
        if not native_status.get("enabled"):
            return {"ok": False, "status": "disabled", "reason": native_status.get("reason"), "images": []}
        service = self._get_attachment_inbox_service()
        if service is None or not hasattr(service, "build_native_image_inputs"):
            return {"ok": False, "status": "unavailable", "reason": "attachment_service_unavailable", "images": []}
        limits = limits_from_config(config)
        result = service.build_native_image_inputs(
            profile_user_id=profile_user_id,
            session_id=session_id,
            attachment_ids=attachment_ids,
            timeout_seconds=timeout_seconds,
            max_count=5,
            max_bytes_per_image=self._runtime_settings_view().vision_max_image_bytes,
            max_total_bytes=limits.max_request_body_bytes,
            optimize_limits=limits,
        )
        return {**dict(result or {}), "native_vision": native_status}

    @staticmethod
    def _merge_model_image_inputs(
        current_images: list[dict[str, Any]],
        additional_images: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for raw in [*list(current_images or []), *list(additional_images or [])]:
            if not isinstance(raw, dict):
                continue
            data_url = str(raw.get("data_url") or "")
            if not data_url.startswith("data:image/"):
                continue
            source_id = str(raw.get("attachment_id") or "").strip()
            handle = str(raw.get("attachment_handle") or "").strip()
            identity = (source_id, handle)
            if identity != ("", "") and identity in seen:
                continue
            if identity != ("", ""):
                seen.add(identity)
            merged.append(dict(raw))
            if len(merged) >= 5:
                break
        return merged

    @staticmethod
    def _merge_tool_model_image_inputs(
        current_images: list[dict[str, Any]],
        tool_results: list[ToolExecutionResult],
    ) -> list[dict[str, Any]]:
        images = [*list(current_images or []), *[
                item
                for result in list(tool_results or [])
                for item in list(getattr(result, "model_image_inputs", None) or [])
            ]]
        observations = [item for item in images if isinstance(item, dict) and item.get("ephemeral_observation")]
        if observations:
            images = [observations[-1], *[item for item in images if not isinstance(item, dict) or not item.get("ephemeral_observation")]]
        return AgentImageInputsMixin._merge_model_image_inputs([], images)
