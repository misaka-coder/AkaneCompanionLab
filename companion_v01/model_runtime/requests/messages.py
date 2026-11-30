"""Completion messages, image inputs, history normalization and token guards."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from services import provider_continuation as continuation
from services.gemini_native_client import sanitize_openai_tools_for_gemini
from services.tool_history import isolate_tool_history

from ..contracts import ModelBundle, _CompletionPayload
from .images import build_desktop_screen_image_label, model_image_blocks, model_image_source_label

logger = logging.getLogger("akane.llm_runtime")


class MessagePayloadsMixin:
    """Methods use the state initialized by LLMRuntime."""

    def _flatten_message_content(self, content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, dict):
                    text = item.get("text")
                    if text is None:
                        text = item.get("content")
                    if text is None and isinstance(item.get("input_text"), str):
                        text = item.get("input_text")
                else:
                    text = getattr(item, "text", None)
                    if text is None:
                        text = getattr(item, "content", None)
                if text is not None:
                    parts.append(str(text))
            return "".join(parts)
        return str(content or "")

    def _build_completion_kwargs(
        self,
        *,
        bundle: ModelBundle,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        stream: bool = False,
        json_mode: bool = False,
        prompt_cache_key: str = "",
        provider_session_id: str = "",
        user_images: list[dict[str, Any]] | None = None,
        native_tools: list[dict[str, Any]] | None = None,
        native_tool_choice: Any = "",
        system_extra_blocks: list[str] | None = None,
        history_turns: list[dict[str, Any]] | None = None,
        ephemeral_turns: list[dict[str, Any]] | None = None,
        post_user_turns: list[dict[str, Any]] | None = None,
        prompt_audit_sections: list[dict[str, Any]] | None = None,
        max_output_tokens: int = 0,
        request_timeout_s: float = 0.0,
        validate_budget: bool = True,
        observe_request: bool = True,
        current_user_persistent: bool = True,
    ) -> dict[str, Any]:
        # Model/vision changes start a request with the same semantic history;
        # signed or encrypted provider blocks belong only to their own route.
        history_turns = [continuation.for_route(turn, bundle=bundle) for turn in history_turns or []]
        ephemeral_turns = [continuation.for_route(turn, bundle=bundle) for turn in ephemeral_turns or []]
        post_user_turns = [continuation.for_route(turn, bundle=bundle) for turn in post_user_turns or []]
        effective_user_prompt = user_prompt
        effective_user_images = user_images
        if not current_user_persistent:
            # Original stimulus was already archived into the stage-two summary
            # above; keep a bounded text continuation anchor and skip re-sending
            # archived image pixels.
            effective_user_images = None
            raw_text = str(user_prompt or "")
            if len(raw_text) > 4000:
                effective_user_prompt = (
                    f"{raw_text[:4000]}\n\n"
                    f"……（本轮原始用户输入共 {len(raw_text)} 字，前文已归档至上方阶段摘要；"
                    "如需逐字核对请使用 open_memory 读取原记录。）"
                )
        user_content: str | list[dict[str, Any]]
        image_items = self._normalize_user_image_items(effective_user_images)
        if image_items:
            user_content = [{"type": "text", "text": effective_user_prompt}, *image_items]
        else:
            user_content = effective_user_prompt
        filtered_system_extra_blocks = self._normalize_system_extra_blocks(system_extra_blocks)
        effective_system_prompt = str(system_prompt or "")
        if filtered_system_extra_blocks and not self._is_anthropic_protocol(bundle):
            effective_system_prompt = "\n\n".join(
                part for part in [effective_system_prompt.strip(), *filtered_system_extra_blocks] if part
            )
        messages: list[dict[str, Any]] = [{"role": "system", "content": effective_system_prompt}]
        handoff = self._tool_card_handoff_turn(ephemeral_turns)
        handoff_position = None
        history_anchor = handoff.get("_after_history_index") if handoff else None
        post_user_anchor = handoff.get("_post_user_index") if handoff else None
        history_indexes: dict[int, int] = {}
        for history_index, turn in enumerate(history_turns):
            normalized = self._normalize_post_user_turn_for_payload(turn, bundle=bundle)
            if normalized is not None:
                history_indexes[len(messages)] = history_index
                messages.append(normalized)
                if history_index + 1 == history_anchor:
                    handoff_position = len(messages)
        current_message_index = len(messages)
        messages.append({"role": "user", "content": user_content})
        post_turns = list(post_user_turns or [])
        ephemeral_messages, positioned, tail_messages = self._layout_ephemeral_turns_for_payload(
            ephemeral_turns, bundle=bundle, post_user_count=len(post_turns),
        )
        messages.extend(ephemeral_messages)
        if post_user_anchor == 0:
            handoff_position = len(messages)
        persistent_indexes = {current_message_index} if current_user_persistent else set()
        for index, turn in enumerate(post_turns):
            messages.extend(positioned.get(index, []))
            normalized_turn = self._normalize_post_user_turn_for_payload(turn, bundle=bundle)
            if normalized_turn is not None:
                persistent_indexes.add(len(messages))
                messages.append(normalized_turn)
                if index + 1 == post_user_anchor:
                    handoff_position = len(messages)
        messages.extend(tail_messages)
        validation = isolate_tool_history(messages)
        # A damaged tool batch can be removed or reshaped. Do not claim that
        # the surviving fragment still represents its complete source group.
        effective_history_indexes = tuple(
            (history_indexes[original], index)
            for index, original in enumerate(validation.source_indexes)
            if original in history_indexes and validation.messages[index] == messages[original]
        )
        messages = validation.messages
        if (handoff_position is not None and not validation.issues
                and not isolate_tool_history(messages[:handoff_position]).issues):
            messages.insert(handoff_position, {"role": "user", "content": handoff["content"]})
        else:
            handoff_position = len(messages)
        if validation.issues and observe_request:
            self._record_metric("tool_history_isolated", len(validation.issues))
            logger.warning("tool history isolated: issues=%s reasons=%s", len(validation.issues),
                           sorted({item["reason"] for item in validation.issues}))
        payload = _CompletionPayload({
            "model": bundle.model,
            "messages": messages,
        })
        payload.provider_session_id = str(provider_session_id or "").strip()
        payload.current_user_prompt = str(user_prompt or "")
        payload.history_message_indexes = tuple(
            (source_index, index + int(index >= handoff_position))
            for source_index, index in effective_history_indexes
        )
        payload.persistent_message_indexes = tuple(
            index + int(index >= handoff_position) for index, original in enumerate(validation.source_indexes)
            if original in persistent_indexes
        )
        if float(request_timeout_s or 0.0) > 0:
            payload["timeout"] = float(request_timeout_s)
        if (
            str(getattr(bundle.client, "_akane_bundle_role", "") or "").strip().lower()
            in {"chat", "vision"}
            and self._settings_view().llm_chat_max_output_tokens > 0
        ):
            payload["max_tokens"] = int(self._settings_view().llm_chat_max_output_tokens)
        if int(max_output_tokens or 0) > 0:
            payload["max_tokens"] = int(max_output_tokens)
        # Current OpenAI reasoning models reject sampling controls when explicit
        # reasoning effort is selected. Keep temperature for all legacy paths.
        if not (
            (self._is_responses_protocol(bundle) and self._configured_reasoning_effort(bundle))
            or self._deepseek_thinking_mode(bundle) == "enabled"
        ):
            payload["temperature"] = temperature
        if stream:
            payload["stream"] = True
            if self._supports_stream_usage(bundle):
                payload["stream_options"] = {"include_usage": True}
        normalized_tools = self._normalize_native_tools(native_tools)
        if normalized_tools and self._is_gemini_family_model(bundle) and not self._is_gemini_protocol(bundle):
            # Native generateContent converts once inside its adapter. Only
            # the OpenAI-compatible route needs this compatibility projection.
            normalized_tools = sanitize_openai_tools_for_gemini(normalized_tools)
        native_tool_profile = self._native_tool_profile(bundle)
        should_send_native_tools = bool(normalized_tools and native_tool_profile.supports_native_tools)
        # Native Agent turns stay on the provider's ordinary text/tool
        # protocol. Main chat also disables forced JSON on tool-free answers;
        # json_mode remains available only to isolated internal JSON jobs.
        should_use_response_json = bool(
            json_mode
            and not should_send_native_tools
            and self._should_use_response_json_mode(bundle)
        )
        if should_use_response_json:
            payload["response_format"] = {"type": "json_object"}
            self._ensure_json_keyword(messages)
        if normalized_tools and should_send_native_tools:
            payload["tools"] = normalized_tools
            if not self._is_anthropic_protocol(bundle):
                payload["parallel_tool_calls"] = True
            if observe_request:
                self._record_metric("native_tool_decision_sent")
            tool_choice = self._normalize_native_tool_choice(native_tool_choice)
            if tool_choice:
                payload["tool_choice"] = tool_choice
        elif normalized_tools and observe_request:
            self._record_metric("native_tool_provider_unsupported")
        payload.update(self._build_reasoning_control_kwargs(bundle=bundle))
        payload.update(
            self._build_prompt_cache_kwargs(
                bundle=bundle,
                prompt_cache_key=prompt_cache_key,
            )
        )
        if filtered_system_extra_blocks and self._is_anthropic_protocol(bundle):
            payload["system_extra_blocks"] = filtered_system_extra_blocks
        if not validation.issues:
            self._replay_closed_provider_history(
                bundle, payload, history_turns, payload.history_message_indexes, tools_available=should_send_native_tools,
            )
        if observe_request:
            self._record_prompt_audit_if_enabled(
                bundle=bundle,
                prompt_cache_key=prompt_cache_key,
                request_payload=payload,
                messages=messages,
                system_extra_blocks=filtered_system_extra_blocks if self._is_anthropic_protocol(bundle) else [],
                history_turns=history_turns,
                ephemeral_turns=ephemeral_turns,
                post_user_turns=post_user_turns,
                user_prompt=user_prompt,
                user_image_count=sum(item.get("type") == "image_url" for item in image_items),
                prompt_audit_sections=prompt_audit_sections,
                stream=stream,
                json_mode=json_mode,
                native_tools=normalized_tools if should_send_native_tools else [],
            )
        if validate_budget:
            self._enforce_prompt_token_limits(payload)
        return payload

    @staticmethod
    def _tool_card_handoff_turn(ephemeral_turns: list[dict[str, Any]] | None) -> dict[str, Any] | None:
        for turn in ephemeral_turns or ():
            if isinstance(turn, dict) and turn.get("_tool_card_handoff") is True:
                content = turn.get("content")
                if not isinstance(content, str) or not content:
                    return None
                if turn.get("_placement") == "history" and type(turn.get("_after_history_index")) is int:
                    return turn
                if turn.get("_placement") == "post_user" and type(turn.get("_post_user_index")) is int:
                    return turn
                return None
        return None

    def _replay_closed_provider_history(self, bundle, payload, history_turns, history_indexes, *, tools_available) -> None:
        messages = payload["messages"]
        extended = list(messages)
        route_id = None
        for source_index, request_index in history_indexes:
            source = history_turns[source_index]
            replay = source.get(continuation.HISTORY_REASONING_FIELD)
            if not isinstance(replay, continuation.ClosedProviderMessage):
                continue
            if route_id is None:
                route_id = continuation.route(bundle)
            message = messages[request_index]
            if (replay.state["route"] == route_id and replay.matches(source)
                    and (tools_available or not replay.state["calls"])
                    and continuation.batch(message) == replay.state["calls"]):
                extended[request_index] = continuation.carry(
                    {continuation.FIELD: replay.state}, message,
                )
        if extended == messages:
            return
        settings = self._settings_view()
        window = settings.llm_context_window
        capacity = max(1, window - settings.llm_chat_max_output_tokens) if window > 0 else 0
        limits = [limit for limit in (settings.llm_auto_compact_token_limit, capacity) if limit > 0]
        if not limits or self._estimate_prompt_payload_tokens({**payload, "messages": extended}) <= min(limits):
            messages[:] = extended

    def _enforce_prompt_token_limits(self, payload: dict[str, Any]) -> None:
        settings = self._settings_view()
        configured_limits = [
            settings.llm_auto_compact_token_limit,
            settings.llm_context_window,
        ]
        limits = [value for value in configured_limits if value > 0]
        if not limits:
            return
        limit = min(limits)
        estimated = self._estimate_prompt_payload_tokens(payload)
        if estimated > limit:
            self._record_metric("prompt_token_limit_exceeded")
            raise ValueError(f"llm_prompt_token_limit_exceeded estimated={estimated} limit={limit}")

    def _estimate_prompt_payload_tokens(self, payload: dict[str, Any]) -> int:
        """Estimate text and native image input without tokenizing base64 as prose.

        Native image bytes are already bounded by the attachment inbox before
        this payload is built.  Counting their base64 representation as text
        overestimates a normal screenshot by hundreds of thousands of tokens
        and rejects the request before the multimodal provider sees it.  Keep a
        conservative per-image context allowance while estimating every real
        text/schema field as before.
        """

        image_count = 0

        def without_image_bytes(value: Any) -> Any:
            nonlocal image_count
            if isinstance(value, list):
                return [without_image_bytes(item) for item in value]
            if not isinstance(value, dict):
                return value
            # Native adapters use different image blocks. Their encoded bytes
            # are not prose; keep the same conservative image allowance.
            # Tool JSON Schema also uses "type" and permits arrays of types.
            if value.get("type") in ("input_image", "image") or "inlineData" in value or "inline_data" in value:
                image_count += 1
                return {"type": "image", "source": "<native-image>"}
            if str(value.get("type") or "").strip().lower() == "image_url":
                image_count += 1
                image_url = value.get("image_url")
                detail = image_url.get("detail") if isinstance(image_url, dict) else None
                normalized: dict[str, Any] = {
                    "type": "image_url",
                    "image_url": {"url": "data:image/<native-image>"},
                }
                if detail not in (None, ""):
                    normalized["image_url"]["detail"] = detail
                return normalized
            return {str(key): without_image_bytes(item) for key, item in value.items()}

        estimated_payload = without_image_bytes(
            {
                "messages": payload.get("messages") or [],
                "tools": payload.get("tools") or [],
                "system_extra_blocks": payload.get("system_extra_blocks") or [],
            }
        )
        serialized = json.dumps(
            estimated_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        # Provider image accounting depends on dimensions and detail mode rather
        # than encoded file size.  8K per image is deliberately conservative
        # for the host-side guard while the byte/count limits remain authoritative.
        return self._estimate_prompt_tokens(serialized) + image_count * 8192

    def _normalize_message_content_for_payload(self, content: Any) -> str | list[dict[str, Any]]:
        if isinstance(content, list):
            blocks = [part for item in content if isinstance(item, dict) for part in model_image_blocks(item)]
            return blocks if blocks else self._flatten_message_content(content).strip()
        return str(content or "").strip()

    def _positioned_ephemeral_turns_for_payload(
        self, ephemeral_turns: list[dict[str, Any]] | None, *, bundle: ModelBundle, post_user_count: int,
    ) -> dict[int, list[dict[str, Any]]]:
        """Normalize request-only blocks placed at host-selected tool boundaries."""
        positioned: dict[int, list[dict[str, Any]]] = {}
        for turn in ephemeral_turns or []:
            if turn.get("_placement") != "post_user":
                continue
            index = turn.get("_post_user_index")
            if type(index) is not int or not 0 <= index <= post_user_count:
                raise ValueError("ephemeral_post_user_index_invalid")
            normalized = self._normalize_post_user_turn_for_payload(turn, bundle=bundle)
            if normalized is not None:
                positioned.setdefault(index, []).append(normalized)
        return positioned

    def _split_ephemeral_turns_for_payload(
        self,
        ephemeral_turns: list[dict[str, Any]] | None,
        *,
        bundle: ModelBundle,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Place host-marked request tails after tools; strip placement from the wire."""
        immediate: list[dict[str, Any]] = []
        tail: list[dict[str, Any]] = []
        for turn in ephemeral_turns or []:
            if turn.get("_placement") == "post_user":
                continue  # Inserted at its host-owned tool boundary above.
            normalized = self._normalize_post_user_turn_for_payload(turn, bundle=bundle)
            if normalized is not None:
                target = tail if turn.get("_placement") == "tail" else immediate
                target.append(normalized)
        return immediate, tail

    @staticmethod
    def _is_mergeable_plain_text_user_ephemeral(message: Any) -> bool:
        return (
            isinstance(message, dict)
            and set(message.keys()) == {"role", "content"}
            and message.get("role") == "user"
            and isinstance(message.get("content"), str)
            and bool(message["content"])
        )

    @classmethod
    def _merge_adjacent_ephemeral_messages(cls, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        for message in messages:
            if (
                merged
                and cls._is_mergeable_plain_text_user_ephemeral(merged[-1])
                and cls._is_mergeable_plain_text_user_ephemeral(message)
            ):
                merged[-1] = {
                    "role": "user",
                    "content": f"{merged[-1]['content']}\n\n{message['content']}",
                }
            else:
                merged.append(message)
        return merged

    def _layout_ephemeral_turns_for_payload(
        self,
        ephemeral_turns: list[dict[str, Any]] | None,
        *,
        bundle: ModelBundle,
        post_user_count: int,
    ) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]], list[dict[str, Any]]]:
        """Place request-only blocks in host slots and merge adjacent plain-text user blocks."""
        ephemeral_turns = [turn for turn in ephemeral_turns or ()
                           if not (isinstance(turn, dict) and turn.get("_tool_card_handoff") is True)]
        immediate, tail = self._split_ephemeral_turns_for_payload(ephemeral_turns, bundle=bundle)
        positioned = self._positioned_ephemeral_turns_for_payload(
            ephemeral_turns, bundle=bundle, post_user_count=post_user_count,
        )
        if post_user_count == 0:
            return (
                self._merge_adjacent_ephemeral_messages([*immediate, *positioned.get(0, []), *tail]),
                {},
                [],
            )
        immediate_slot = self._merge_adjacent_ephemeral_messages([*immediate, *positioned.get(0, [])])
        positioned_slots = {
            index: self._merge_adjacent_ephemeral_messages(slot)
            for index, slot in positioned.items()
            if 0 < index < post_user_count
        }
        tail_slot = self._merge_adjacent_ephemeral_messages([*positioned.get(post_user_count, []), *tail])
        return immediate_slot, positioned_slots, tail_slot

    def _normalize_history_turns_for_payload(
        self,
        history_turns: list[dict[str, Any]] | None,
        *,
        bundle: ModelBundle,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        for turn in history_turns or []:
            normalized = self._normalize_post_user_turn_for_payload(turn, bundle=bundle)
            if normalized is not None:
                messages.append(normalized)
        return messages

    def _normalize_post_user_turn_for_payload(
        self,
        turn: Any,
        *,
        bundle: ModelBundle,
    ) -> dict[str, Any] | None:
        if not isinstance(turn, dict):
            return None
        role = str(turn.get("role", "") or "").strip().lower()
        content = self._normalize_message_content_for_payload(turn.get("content"))
        if not self._is_anthropic_protocol(bundle):
            if role == "assistant":
                tool_calls = self._normalize_openai_history_tool_calls(turn.get("tool_calls"))
                if tool_calls:
                    message: dict[str, Any] = {"role": "assistant", "tool_calls": tool_calls}
                    if content:
                        message["content"] = content
                    reasoning_content = str(turn.get("reasoning_content") or "").strip()
                    if reasoning_content and self._deepseek_thinking_mode(bundle) == "enabled":
                        message["reasoning_content"] = reasoning_content
                    return continuation.carry(turn, message, bundle=bundle)
            if role == "tool":
                tool_call_id = str(turn.get("tool_call_id") or "").strip()
                if tool_call_id:
                    return {
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": content if isinstance(content, str) else self._flatten_message_content(content),
                    }
        if content and role in {"user", "assistant"}:
            return continuation.carry(turn, {"role": role, "content": content}, bundle=bundle)
        return None

    @staticmethod
    def _normalize_openai_history_tool_calls(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        normalized: list[dict[str, Any]] = []
        for raw in value:
            if not isinstance(raw, dict):
                continue
            call_id = str(raw.get("id") or "").strip()
            function = raw.get("function")
            if not call_id or not isinstance(function, dict):
                continue
            name = str(function.get("name") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                continue
            arguments = function.get("arguments", "")
            if not isinstance(arguments, str):
                try:
                    arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                except (TypeError, ValueError):
                    continue
            normalized.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }
            )
        return normalized

    def _normalize_system_extra_blocks(self, value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item or "").strip() for item in value if str(item or "").strip()]

    def _normalize_user_image_items(self, value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        items: list[dict[str, Any]] = []
        for index, raw in enumerate(value[:5], 1):
            if not isinstance(raw, dict):
                continue
            url = str(raw.get("data_url") or raw.get("dataUrl") or raw.get("url") or "").strip()
            if not url.startswith("data:image/"):
                continue
            label = build_desktop_screen_image_label(raw, index)
            if label:
                items.append({"type": "text", "text": label})
            source_label = model_image_source_label(raw)
            if source_label:
                items.append({"type": "text", "text": source_label})
            items.extend(model_image_blocks({"type": "image_url", "image_url": {"url": url}}))
        return items
