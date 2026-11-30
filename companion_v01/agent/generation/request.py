"""Prepare one model request, client output context and native call evidence."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Mapping, TYPE_CHECKING

from services import provider_continuation as continuation

from ...tools.protocol.invocation import (
    NATIVE_REASONING_CONTENT_FIELD,
    NATIVE_TOOL_CALL_FIELD,
    NATIVE_TOOL_CALLS_FIELD,
    TOOL_CAPABILITY_SELECTION_FIELD,
)
from .constants import GENERATION_TEMPERATURE
from .contracts import GenerationRequest

if TYPE_CHECKING:
    from ...prompts.contracts import ContextRequest
    from ...prompts.context.memory_projection import MemoryProjectionView


class GenerationRequestMixin:
    """Build requests from the actual context projection and frozen turn input."""

    def maintain_context_budget(
        self, *, request: ContextRequest, projection: MemoryProjectionView,
    ) -> bool:
        """Apply any due work based on previous real usage, then refresh the view."""

        manager = getattr(self, "memcore_manager", None)
        compact_sync = getattr(manager, "compact_due_sync", None)
        if not callable(compact_sync):
            return False
        compact_sync(
            profile_user_id=request.profile_user_id, session_id=request.session_id,
            character_pack_id=request.character_pack_id,
            provider_profile=str(projection.provider_projection.get("provider_profile") or ""),
            chat_model_override=request.chat_model_override,
        )
        projection.adopt(projection.read(self, request), update_authority=True)
        return True

    def _prepare_generation_request(self, *, inputs: ContextRequest) -> GenerationRequest:
        if inputs.room_delivery is not None:
            inputs.room_delivery.collect()
        state = inputs.request_projection_state or {}
        context_inputs = replace(
            inputs,
            enable_native_tools=True,
            current_user_source_id=str(state.get("current_user_source_id") or "").strip(),
            current_input_transient=bool(state.get("current_input_transient")),
            current_actor_relation=str(state.get("current_actor_relation") or "").strip(),
            authorization_profile_user_id=str(state.get("authorization_profile_user_id") or "").strip(),
            actor_stable_id=str(state.get("actor_stable_id") or "").strip(),
            actor_profile_user_id=str(state.get("actor_profile_user_id") or "").strip(),
        )
        generation_context = self._prepare_generation_context(request=context_inputs)
        projection_failure = generation_context.get("memcore_projection_failure")
        failure_output = (
            self._memcore_projection_failure_output(projection_failure)
            if isinstance(projection_failure, dict)
            else None
        )
        request_observer = None
        if failure_output is None:
            request_observer = self._build_memcore_request_observer(
                generation_context=generation_context,
                profile_user_id=inputs.profile_user_id,
                session_id=inputs.session_id,
                character_pack_id=inputs.character_pack_id,
                request_projection_state=inputs.request_projection_state,
            )
        return GenerationRequest(
            generation_context=generation_context,
            profile_user_id=inputs.profile_user_id,
            session_id=inputs.session_id,
            user_message=inputs.user_message,
            client_context=inputs.client_context,
            resource_manifest=inputs.resource_manifest,
            domain_profile_id=inputs.domain_profile_id,
            request_projection_state=inputs.request_projection_state,
            user_images=inputs.native_user_images,
            chat_model_override=inputs.chat_model_override,
            execution_target=inputs.execution_target,
            request_observer=request_observer,
            allow_tool_call=bool(generation_context.get("allow_tool_call", inputs.allow_tool_call)),
            failure_output=failure_output,
        )

    def _build_generation_request_kwargs(
        self,
        *,
        generation_context: dict[str, Any],
        request_projection_state: dict[str, Any] | None,
        user_images: list[dict[str, Any]] | None,
        chat_model_override: str,
        execution_target: Any,
        prompt_cache_key: str,
        provider_session_id: str = "",
        retry_note: str,
        request_observer: Any,
        allow_tool_call: bool,
    ) -> dict[str, Any]:
        """Keep native schemas stable; retry feedback only changes the tail."""
        kwargs = self._build_generation_base_request_kwargs(
            generation_context=generation_context,
            request_projection_state=request_projection_state,
            user_images=user_images,
            chat_model_override=chat_model_override,
            execution_target=execution_target,
            prompt_cache_key=prompt_cache_key,
            provider_session_id=provider_session_id,
            retry_note=retry_note,
            request_observer=request_observer,
        )
        kwargs["fallback"] = dict(generation_context["fallback"])
        # Keep the native tool schema byte-stable for the whole open turn.
        # A consumed hard budget changes only the decision policy; removing
        # schemas here would invalidate the provider cache prefix and switch
        # the model onto a different wire contract at the most fragile point.
        native_tools = generation_context.get("native_tools")
        kwargs["native_tools"] = native_tools
        kwargs["native_tool_choice"] = (
            "none" if native_tools and not allow_tool_call else generation_context.get("native_tool_choice", "")
        )
        return kwargs

    def _build_generation_base_request_kwargs(
        self,
        *,
        generation_context: dict[str, Any],
        request_projection_state: dict[str, Any] | None,
        user_images: list[dict[str, Any]] | None,
        chat_model_override: str,
        execution_target: Any,
        prompt_cache_key: str,
        provider_session_id: str = "",
        retry_note: str,
        request_observer: Any,
    ) -> dict[str, Any]:
        """Shared structured/plain-text provider inputs from one projection."""
        user_prompt = self._request_projection_user_prompt(
            request_projection_state,
            str(generation_context["user_prompt"]),
            generation_context=generation_context,
        )
        if retry_note and request_observer is None:
            user_prompt = f"{user_prompt}\n\n{retry_note}"
        history_turns = generation_context.get("history_turns")
        history_read = generation_context.get("memcore_projection_read") or {}
        budget = generation_context.get("prompt_budget") or {}
        cache = getattr(getattr(self, "memcore_manager", None), "closed_tool_reasoning", None)
        if (cache is not None and history_turns and history_read.get("ok") is True
                and not generation_context.get("memcore_projection_recovery") and not budget.get("trimmed_history_messages")):
            history_turns = cache.overlay(
                scope=str(generation_context.get("prompt_cache_scope_hash") or ""),
                history=history_turns,
                metadata=history_read.get("history_tool_reasoning_metadata") or [],
                history_start=int(generation_context.get("memcore_history_start_index") or 0),
                retired_slots=history_read.get("retired_tool_reasoning_slots") or frozenset(),
            )
        kwargs = {
            "system_prompt": str(generation_context["system_prompt"]),
            "user_prompt": user_prompt,
            "temperature": GENERATION_TEMPERATURE,
            "prompt_cache_key": prompt_cache_key,
            "provider_session_id": provider_session_id,
            "user_images": user_images,
            "system_extra_blocks": generation_context.get("system_extra_blocks"),
            "history_turns": history_turns,
            "ephemeral_turns": self._generation_retry_ephemeral_turns(
                generation_context=generation_context,
                retry_note=retry_note,
                request_observer=request_observer,
            ),
            "post_user_turns": generation_context.get("post_user_turns"),
            "prompt_audit_sections": generation_context.get("prompt_audit_sections"),
            "chat_model_override": chat_model_override,
            "execution_target": execution_target,
        }
        projection_read = (
            generation_context.get("memcore_projection_read")
            if isinstance(generation_context.get("memcore_projection_read"), dict)
            else {}
        )
        if bool(projection_read.get("current_source_summarized")):
            kwargs["current_user_persistent"] = False
        if request_observer is not None:
            kwargs["request_observer"] = request_observer
        return kwargs

    @staticmethod
    def _generation_retry_ephemeral_turns(
        *,
        generation_context: dict[str, Any],
        retry_note: str,
        request_observer: Any,
    ) -> list[dict[str, Any]] | None:
        original = generation_context.get("ephemeral_turns")
        turns = [dict(turn) for turn in list(original or []) if isinstance(turn, dict)]
        # A MemCore request observer freezes the persistent current user
        # message.  Mutating that message on retry would make the provider
        # request diverge from the recorded projection, but omitting the repair
        # instruction entirely just repeats the same failed request.  Put the
        # repair instruction in a request-scoped tail turn instead: the
        # append-only history and cacheable prefix stay identical, while the
        # model can see exactly what must be repaired.
        if retry_note and request_observer is not None:
            turns.append({"role": "user", "content": retry_note, "_placement": "tail"})
        if turns:
            return turns
        return [] if isinstance(original, list) else None



    def _normalize_generation_attempt(
        self,
        *,
        request: GenerationRequest,
        raw_result: Any,
        result: Any,
        parse_fallback: bool = False,
    ) -> dict[str, Any]:
        """Normalize an attempt while preserving raw reasoning and memory truth."""
        context = request.generation_context
        if request.agent_config is not None:
            normalized = dict(raw_result)
            normalized.setdefault("emotion", "normal")
            normalized["speech_segments"] = [normalized["speech"]] if normalized.get("speech") else []
            selection = context.get(TOOL_CAPABILITY_SELECTION_FIELD)
            if selection is not None:
                normalized[TOOL_CAPABILITY_SELECTION_FIELD] = selection
            self._attach_final_provider_continuation(normalized, result)
            return normalized
        normalized = self._normalize_model_output(
            result=raw_result,
            visual_defaults=dict(context["visual_defaults"]),
            profile_user_id=request.profile_user_id,
            session_id=request.session_id,
            client_context=request.client_context,
            resource_manifest=request.resource_manifest,
            allow_tool_call=request.allow_tool_call,
            debug_enabled=bool(context["debug_enabled"]),
            user_message=request.user_message,
            domain_profile_id=request.domain_profile_id,
            capability_selection=context.get(TOOL_CAPABILITY_SELECTION_FIELD),
            allow_deliberate_silence=bool(context.get("allow_deliberate_silence")),
        )
        self._attach_native_reasoning_content(normalized, raw_result=raw_result)
        if parse_fallback:
            normalized["_provider_fallback"] = True
        else:
            self._attach_final_provider_continuation(normalized, result)
        self._attach_memory_annotation_truth(normalized, result=result, raw_result=raw_result)
        return normalized



class GenerationEvidenceMixin:
    @staticmethod
    def _attach_final_provider_continuation(normalized: dict[str, Any], result: Any) -> None:
        if getattr(result, "provider_continuation", None):
            normalized[continuation.RESULT_FIELD] = result.provider_continuation

    @staticmethod
    def _attach_native_reasoning_content(
        normalized: dict[str, Any],
        *,
        raw_result: Any,
    ) -> None:
        """Carry private reasoning only with a real native tool decision."""

        if not isinstance(raw_result, Mapping):
            return
        if not (
            raw_result.get(NATIVE_TOOL_CALL_FIELD)
            or raw_result.get(NATIVE_TOOL_CALLS_FIELD)
        ):
            return
        reasoning_content = str(raw_result.get(NATIVE_REASONING_CONTENT_FIELD) or "").strip()
        if reasoning_content:
            normalized[NATIVE_REASONING_CONTENT_FIELD] = reasoning_content
        state = raw_result.get(continuation.RESULT_FIELD)
        if isinstance(state, dict):
            normalized[continuation.RESULT_FIELD] = state
