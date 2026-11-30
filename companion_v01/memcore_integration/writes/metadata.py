"""Apply reply metadata and update records through the existing memory owner."""

from __future__ import annotations

from companion_v01.skills.requested import WORKBENCH_REQUESTED_SKILLS, stored_requested_skills
from companion_v01.channels.desktop.workbench.memory_requests import WORKBENCH_REQUESTED_MEMORIES, stored_requested_memories

import logging
from typing import Any

import config

from ...conversation.private.scope import memory_scope
from ...text_utils import normalize_text, parse_joined_tags

host_logger = logging.getLogger("akane.engine")
class MemoryMetadataMixin:
    def _normalize_memory_tags(self, value: Any) -> list[str]:
        raw_items: list[str] = []
        if isinstance(value, list):
            raw_items = [str(item).strip() for item in value if str(item).strip()]
        elif isinstance(value, str):
            normalized = (
                str(value).replace("，", ",").replace("、", ",").replace("；", ",").replace(";", ",").replace("|", ",")
            )
            raw_items = parse_joined_tags(normalized)

        normalized_items: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            compact = normalize_text(item).strip("[](){}\"' ")
            if not compact or len(compact) > 16:
                continue
            dedupe_key = compact.lower()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            normalized_items.append(compact)
            if len(normalized_items) >= 4:
                break
        return normalized_items

    def _apply_memory_tags_to_user_record(
        self,
        *,
        user_record: dict[str, Any],
        memory_tags: list[str],
    ) -> dict[str, Any]:
        merged_tags: list[str] = []
        seen: set[str] = set()
        for item in [*memory_tags, *list(user_record.get("semantic_tags") or [])]:
            tag = normalize_text(item)
            if not tag:
                continue
            dedupe_key = tag.lower()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            merged_tags.append(tag)

        user_record["semantic_tags"] = merged_tags
        self.store.update_message_semantic_tags(user_record["source_id"], merged_tags)
        return user_record

    def _apply_memory_metadata_to_user_record(
        self,
        *,
        user_record: dict[str, Any],
        memory_metadata: dict[str, Any],
    ) -> dict[str, Any]:
        metadata = dict(memory_metadata or {})
        metadata.pop(WORKBENCH_REQUESTED_SKILLS, None)
        requested_skills = stored_requested_skills(user_record.get("memory_metadata") or {})
        if requested_skills:
            metadata[WORKBENCH_REQUESTED_SKILLS] = requested_skills
        metadata.pop(WORKBENCH_REQUESTED_MEMORIES, None)
        requested_memories = stored_requested_memories(user_record.get("memory_metadata") or {})
        if requested_memories:
            metadata[WORKBENCH_REQUESTED_MEMORIES] = requested_memories
        user_record["memory_metadata"] = metadata
        self.store.update_message_memory_metadata(user_record["source_id"], metadata)
        return user_record

    def _build_assistant_timeline_metadata(
        self,
        final_output: dict[str, Any],
    ) -> dict[str, Any]:
        output = final_output if isinstance(final_output, dict) else {}
        memory_metadata = output.get("memory_metadata")
        mood_tags = list(memory_metadata.get("mood_tags") or []) if isinstance(memory_metadata, dict) else []
        character = output.get("character")
        outfit = str(character.get("outfit") or "").strip() if isinstance(character, dict) else ""
        return {
            "response_emotion": str(output.get("emotion") or "").strip(),
            "response_outfit": outfit,
            "mood_tags": mood_tags,
        }

    def _build_memory_relationship_context(
        self,
        *,
        profile_user_id: str,
        character_pack_id: str,
        now_ts: int,
    ) -> str:
        manager = self._memcore_manager_if_enabled()
        if manager is not None:
            result = manager.acquaintance_note(
                profile_user_id=profile_user_id,
                session_id=profile_user_id,
                character_pack_id=character_pack_id,
                now_ts=now_ts,
            )
            if result:
                return result
        service = getattr(self, "memory_timeline_service", None)
        if service is None:
            return ""
        try:
            return str(
                service.build_acquaintance_prompt(
                    profile_user_id=profile_user_id,
                    character_pack_id=character_pack_id,
                    now_ts=now_ts,
                )
                or ""
            ).strip()
        except Exception as exc:
            host_logger.warning("memory relationship prompt failed: %s", exc)
            return ""


logger = logging.getLogger("akane.memcore")

class MemcoreMetadataWritesMixin:
    @memory_scope
    def stage_turn_metadata(
        self,
        source_id: str,
        memory_metadata: dict[str, Any] | None,
        *,
        profile_user_id: str,
        session_id: str,
        character_pack_id: str = "",
        actor_stable_id: str = "",
        actor_display_name: str = "",
    ) -> dict[str, Any]:
        operation = "stage_turn_metadata"
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        sid = str(source_id or "").strip()
        if system is None:
            return self._status(operation, False, "unavailable", source_id=sid, reason=self._reason)
        try:
            actor = self._build_actor(actor_stable_id, actor_display_name)
            result = system.stage_turn_metadata(
                sid,
                memory_metadata if isinstance(memory_metadata, dict) else {},
                actor=actor,
            )
            return dict(result, operation=operation)
        except Exception as exc:
            reason = str(exc) or exc.__class__.__name__
            logger.warning("memcore metadata staging failed: %s", reason)
            return self._status(operation, False, "failed", source_id=sid, reason=reason)



def normalize_memory_metadata(
    engine: Any,
    value: Any,
) -> dict[str, Any]:
    from memcore import coerce_memory_metadata

    manager = getattr(engine, "memcore_manager", None)
    enable_flavor = bool(
        getattr(manager, "enable_flavor", getattr(config, "MEMCORE_ENABLE_FLAVOR", True))
    )
    return coerce_memory_metadata(value, enable_flavor=enable_flavor).to_dict()

def extract_memory_search_terms(final_output: dict[str, Any]) -> list[str]:
    """Project canonical anchors/topics into the legacy store's semantic tags.

    This projection is not a metadata contract and must not mutate the canonical
    ``memory_metadata`` object.
    """

    output = final_output if isinstance(final_output, dict) else {}
    metadata = output.get("memory_metadata")
    if not isinstance(metadata, dict):
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for field in ("entity_anchors", "topic_terms"):
        for item in list(metadata.get(field) or []):
            term = str(item or "").strip()
            key = term.casefold()
            if not term or key in seen:
                continue
            seen.add(key)
            terms.append(term)
    return terms


write_logger = logging.getLogger("akane.engine")

class MemoryAnnotationHostMixin:
    def _stage_memcore_turn_metadata(
        self,
        *,
        source_id: str,
        memory_metadata: dict[str, Any],
        profile_user_id: str,
        session_id: str,
        character_pack_id: str,
        actor_stable_id: str = "",
        actor_display_name: str = "",
    ) -> dict[str, Any]:
        manager = self._memcore_manager_if_enabled()
        if manager is None:
            return {}
        try:
            result = manager.stage_turn_metadata(
                source_id,
                memory_metadata,
                profile_user_id=profile_user_id,
                session_id=session_id,
                character_pack_id=character_pack_id,
                actor_stable_id=actor_stable_id,
                actor_display_name=actor_display_name,
            )
            self._warn_memcore_write_result("metadata staging", result)
            return result
        except Exception as exc:
            write_logger.warning("memcore metadata staging failed: %s", exc)
            return {"ok": False, "status": "failed", "reason": str(exc)}

    @staticmethod
    def _memory_metadata_has_signal(metadata: Any) -> bool:
        from memcore import memory_metadata_has_signal as memcore_metadata_has_signal

        return memcore_metadata_has_signal(metadata)

    def _attach_memory_annotation_truth(
        self,
        output: dict[str, Any],
        *,
        result: Any,
        raw_result: Any,
    ) -> None:
        allowed = {"accepted_model", "accepted_host", "missing", "invalid", "plain", "fallback", "rejected"}
        status = str(getattr(result, "metadata_status", "") or "").strip()
        present_value = getattr(result, "metadata_present", None)
        if status not in allowed:
            raw_payload = raw_result if isinstance(raw_result, dict) else {}
            present_value = "memory_metadata" in raw_payload
            if not present_value:
                status = "missing"
            elif isinstance(raw_payload.get("memory_metadata"), dict):
                status = "accepted_model"
            else:
                status = "invalid"
        if status in {"missing", "invalid", "plain", "fallback"} and self._memory_metadata_has_signal(
            output.get("memory_metadata")
        ):
            status = "accepted_host"
        output[MEMORY_ANNOTATION_STATUS_FIELD] = status
        output[MEMORY_METADATA_PRESENT_FIELD] = bool(present_value)

    def _pop_memory_annotation_status(self, output: dict[str, Any]) -> str:
        status = str(output.pop(MEMORY_ANNOTATION_STATUS_FIELD, "") or "").strip()
        output.pop(MEMORY_METADATA_PRESENT_FIELD, None)
        if status in {"accepted_model", "accepted_host", "missing", "invalid", "plain", "fallback", "rejected"}:
            return status
        return "accepted_host" if self._memory_metadata_has_signal(output.get("memory_metadata")) else "missing"

MEMORY_ANNOTATION_STATUS_FIELD = "_memory_annotation_status"

MEMORY_METADATA_PRESENT_FIELD = "_memory_metadata_present"
