"""Shared memcore fixtures; resources are created only by explicit calls."""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext


class _FakeLLM:
    pass


class _FakeEmbeddingProvider:
    name = "hashed"
    version = "test"
    dimension = 8

    def embed_text(self, text: str) -> list[float]:
        return [0.0] * self.dimension


@dataclass
class _FinalPromptProfile:
    """PromptProfile-shaped stand-in for prompt-only fixtures.

    Mirrors the real field set so ``dataclasses.replace`` and the mode/block
    reads in ``resolve_environment`` behave exactly as they do in production,
    while ``modules`` stays the single declarative switch for what is included.
    """

    id: str = "fake"
    mode: ClientMode = ClientMode.QQ_TEXT
    modules: tuple[str, ...] = ()
    system_block_ids: tuple[str, ...] = ()
    fallback_profile_id: str = ""
    system_prompt_override: str = ""
    fast_mode_prompt: str = ""
    debug_mode_prompt: str = ""
    supports_thought_debug: bool = False

    def includes(self, module) -> bool:
        key = module.value if hasattr(module, "value") else str(module or "").strip()
        return key in set(self.modules)

    def mode_prompt_override(self, *, debug_enabled: bool = False) -> str:
        return self.debug_mode_prompt if debug_enabled else self.fast_mode_prompt

    def to_public_dict(self) -> dict[str, object]:
        return {"name": self.id, "mode": self.mode.value, "modules": list(self.modules)}


class _CapturePromptBuilder:
    def __init__(self) -> None:
        self.kwargs: dict[str, object] = {}
        self.calls: list[dict[str, object]] = []
        self.persona = SimpleNamespace(
            final_debug_mode_prompt="debug mode",
            final_fast_mode_prompt="fast mode",
        )

    def build_generation_context(self, **kwargs):
        self.kwargs = dict(kwargs)
        self.calls.append(dict(kwargs))
        linear_timeline_turn = bool(
            kwargs.get("current_message_in_raw") and not str(kwargs.get("memory_text") or "").strip()
        )
        ephemeral_parts = [
            str(kwargs.get("memory_text") or "").strip(),
            str(kwargs.get("volatile_extra_context") or "").strip(),
            str(kwargs.get("current_visual_context") or "").strip(),
        ]
        ephemeral_text = "\n\n".join(part for part in ephemeral_parts if part)
        return {
            "system_prompt": "system",
            "user_prompt": str(kwargs.get("current_message_text") or "").strip(),
            "ephemeral_turns": [{"role": "user", "content": ephemeral_text}] if ephemeral_text else [],
            "fallback": {"speech": "", "tool_call": None},
            "visual_defaults": dict(kwargs.get("visual_defaults") or {}),
            "debug_enabled": bool(kwargs.get("debug_enabled")),
            "tool_prompt_context": str(kwargs.get("tool_prompt_context") or ""),
            "system_extra_blocks": [],
            "history_turns": [dict(turn) for turn in list(kwargs.get("history_turns") or [])],
            "prompt_audit_sections": [],
            "linear_timeline_turn": linear_timeline_turn,
        }


class _PromptContextMemcoreManager:
    def resolve_tool_exposure_snapshot(self, *, snapshot, compaction_generation, **_kwargs):
        # This fixture isolates prompt ordering/budget tests from persistence.
        # Real generation storage and restart guarantees are covered by
        # test_tool_exposure_memcore and recorded provider-wire tests.
        return {"ok": True, "status": "created", "snapshot": snapshot,
                "compaction_generation": compaction_generation}

    enabled = True
    available = True

    def __init__(self, payload: dict[str, object], projection_payload: dict[str, object] | None = None) -> None:
        self.payload = payload
        self.projection_payload = projection_payload
        self.projection_calls: list[dict[str, object]] = []
        self.compare_calls: list[dict[str, object]] = []

    def build_context_projection(self, **kwargs) -> dict[str, object]:
        self.projection_calls.append(dict(kwargs))
        return dict(
            self.projection_payload
            or {
                "ok": False,
                "status": "failed",
                "reason": "projection_build_failed",
            }
        )

    def build_context_surface(self, **kwargs) -> dict[str, object]:
        projection = self.build_context_projection(**kwargs)
        if not projection.get("ok"):
            return dict(projection)
        records = [item for item in list(projection.get("messages") or []) if isinstance(item, dict)]
        current_id = str(kwargs.get("current_source_id") or "")
        current_index = next(
            (index for index, item in enumerate(records) if current_id in list(item.get("source_ids") or [])),
            None,
        )
        history = [dict(item.get("payload") or {}) for item in records[:current_index]] if current_index is not None else [
            dict(item.get("payload") or {}) for item in records
        ]
        current = dict(records[current_index].get("payload") or {}) if current_index is not None else None
        active = [dict(item.get("payload") or {}) for item in records[current_index + 1 :]] if current_index is not None else []
        return {
            "ok": True,
            "status": "ok",
            "version": "context_surface_v1",
            "provider_profile": str(projection.get("provider_profile") or "openai_chat"),
            "history_messages": history,
            "current_message": current,
            "active_turn_messages": active,
            "message_source_ids": [list(item.get("source_ids") or []) for item in records],
            "message_projection_metadata": [
                {
                    "turn_id": str(item.get("turn_id") or ""),
                    "source_ids": list(item.get("source_ids") or []),
                    "projection_index": int(item.get("projection_index", index)),
                    "projection_status": str(item.get("projection_status") or "complete"),
                    "projection_version": int(item.get("projection_version") or 1),
                }
                for index, item in enumerate(records)
            ],
            "projection_hash": str(projection.get("stable_prefix_hash") or "hash"),
            "projection_generation": int(projection.get("projection_generation") or 0),
            "projection_version": int(projection.get("projection_version") or 1),
            "compaction_generation": int(projection.get("compaction_generation") or 0),
            "has_compact_history": bool(projection.get("has_compact_history")),
            "current_turn_id": str(
                records[current_index].get("turn_id") or ""
            ) if current_index is not None else "",
        }

    def compare_context_projection(self, **kwargs) -> dict[str, object]:
        self.compare_calls.append(dict(kwargs))
        return {
            "ok": True,
            "status": "match",
            "provider_profile": "openai_chat",
            "projection_hash": "a" * 64,
            "actual_history_hash": "a" * 64,
            "strict_prefix": True,
            "first_divergence_index": -1,
            "divergence_reason": "",
            "source_ids": ["previous"],
        }


class _PromptContextEngine:
    # Match the public request-coordinator port; prompt-only fixtures keep the
    # production maintenance ordering without inheriting unrelated loop code.
    from companion_v01.agent.generation.request import GenerationRequestMixin as _RequestOwner
    maintain_context_budget = _RequestOwner.maintain_context_budget

    def __init__(self, *, memcore_manager: _PromptContextMemcoreManager) -> None:
        self.resource_manifest = None
        self.store = SimpleNamespace()
        self.vision_service = None
        self.memcore_manager = memcore_manager
        self.prompt_builder = _CapturePromptBuilder()
        self.llm = SimpleNamespace(
            chat_provider_protocol=lambda **_kwargs: "openai",
            normalize_chat_history_turns=lambda turns, **_kwargs: [dict(turn) for turn in turns],
        )

    def _resolve_client_protocol_context(self, _payload) -> ClientProtocolContext:
        return ClientProtocolContext(
            requested_mode=ClientMode.SCENE_STATIC,
            effective_mode=ClientMode.SCENE_STATIC,
        )

    def _resolve_capability_selection(self, **_kwargs):
        # Prompt-only fixture: the production maintenance ordering is what this
        # fake exists to exercise, so expose the real empty selection instead of
        # inventing tool availability.
        from companion_v01.tools.exposure.models import CapabilitySelection

        return CapabilitySelection(light_hints=(), tool_names=(), module_names=())

    def _get_prompt_profile_registry(self):
        return SimpleNamespace(resolve=lambda _client_context, **_kwargs: _FinalPromptProfile())

    def _split_history_records(self, **kwargs):
        return [], {
            "source_id": "current",
            "role": "user",
            "content": str(kwargs.get("user_message") or ""),
            "timestamp": int(kwargs.get("now_ts") or 1712400000),
        }

    def _render_current_message_line(self, **kwargs) -> str:
        record = kwargs.get("current_user_record") or {}
        return f"User: {record.get('content') or ''}"

    def _get_attachment_inbox_service(self):
        return None

    def _get_generated_file_service(self):
        return None

    def _get_workspace_file_service(self):
        return None

    def _get_task_workspace_service(self):
        return None

    def _get_persona_card_service(self):
        return None

    def _build_desktop_pet_character_pack_prompt_context(self, **_kwargs) -> dict[str, str]:
        return {"system_context": "", "reference_context": "", "active_id": ""}

    def _merge_prompt_persona_contexts(self, _character_pack, _profile) -> dict[str, str]:
        return {"system_context": "", "reference_context": "", "active_id": ""}

    def _resolve_current_visual_payload(self, **_kwargs):
        return None

    def _build_memory_relationship_context(self, **_kwargs) -> str:
        return ""

    def _build_extra_context_audit_sections(self, candidates) -> list[dict[str, str]]:
        return [
            {"name": str(name), "text": str(text)}
            for name, text in candidates
            if str(name).strip() and str(text).strip()
        ]

    def _build_tool_prompt_context_sections(self, **_kwargs) -> dict[str, str]:
        return {
            "execution_stable_context": "",
            "execution_context": "",
            "catalog_context": "",
            "catalog_status": "skipped",
            "round_context": "",
        }

    def _get_prompt_builder(self) -> _CapturePromptBuilder:
        return self.prompt_builder
