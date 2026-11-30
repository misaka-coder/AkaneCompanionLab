"""Parse observation cards, load overrides and connect the existing store cache."""
from __future__ import annotations
import json
import re
from pathlib import Path
from typing import Any
from .contracts import VisionTarget

JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

class VisionObservationsMixin:
    """Use the existing observation schema and unique store cache."""

    def _load_override_observation(
        self,
        source_path: Path,
        *,
        observation_type: str,
    ) -> dict[str, Any] | None:
        json_path = source_path.with_suffix(".vision.json")
        if json_path.exists():
            try:
                payload = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    return self._normalize_observation_card(payload, observation_type=observation_type)
            except Exception:
                return None

        for suffix in (".vision.md", ".vision.txt"):
            text_path = source_path.with_suffix(suffix)
            if text_path.exists():
                try:
                    summary = text_path.read_text(encoding="utf-8").strip()
                except Exception:
                    summary = ""
                if summary:
                    return self._normalize_observation_card({"summary": summary}, observation_type=observation_type)
        return None

    def _save_observation(
        self,
        *,
        target: VisionTarget,
        status: str,
        observation: dict[str, Any],
        provider: str = "",
        model_name: str = "",
        error_message: str = "",
    ) -> dict[str, Any]:
        summary = str(observation.get("summary") or "").strip()
        return self.store.upsert_vision_observation(
            observation_type=target.observation_type,
            resource_fingerprint=target.resource_fingerprint,
            target_id=target.target_id,
            source_path=str(target.source_path),
            public_path=target.public_path,
            prompt_version=target.prompt_version,
            provider=provider,
            model_name=model_name,
            status=status,
            summary=summary,
            observation=observation,
            error_message=error_message,
        )

    def _extract_json_dict(self, text: str) -> dict[str, Any]:
        raw = str(text or "").strip()
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
            return payload if isinstance(payload, dict) else {}
        except Exception:
            match = JSON_RE.search(raw)
            if match:
                try:
                    payload = json.loads(match.group(0))
                    return payload if isinstance(payload, dict) else {}
                except Exception:
                    return {}
        return {}

    def _normalize_observation_card(self, payload: dict[str, Any], *, observation_type: str) -> dict[str, Any]:
        def _list(key: str, fallback_key: str = "") -> list[str]:
            raw = payload.get(key)
            if raw is None and fallback_key:
                raw = payload.get(fallback_key)
            if isinstance(raw, list):
                result = [str(item).strip() for item in raw if str(item).strip()]
            elif isinstance(raw, str):
                result = [part.strip() for part in raw.replace("，", ",").replace("、", ",").split(",") if part.strip()]
            else:
                result = []
            deduped: list[str] = []
            for item in result:
                if item not in deduped:
                    deduped.append(item)
            return deduped[:6]

        summary = str(payload.get("summary") or "").strip()
        card = {
            "type": f"{observation_type}_observation",
            "summary": summary[:220],
            "entities": _list("entities", fallback_key="salient_entities"),
            "mood_tags": _list("mood_tags"),
            "uncertainty": _list("uncertainty"),
        }
        if observation_type == "attachment_image":
            title = str(payload.get("summary_title") or payload.get("title") or "").strip()
            card["summary"] = summary[:360]
            card["summary_title"] = title[:40]
            card["visible_text"] = _list("visible_text")[:8]
            card["concrete_details"] = _list("concrete_details", fallback_key="details")[:8]
        if observation_type == "outfit":
            card["appearance_traits"] = _list("appearance_traits", fallback_key="salient_traits")
        return card


def observation_status(observation: dict[str, Any]) -> str:
    return str(observation.get("status") or "").strip().lower() if isinstance(observation, dict) else ""
