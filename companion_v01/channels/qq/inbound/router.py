"""Coordinate one admitted QQ event through conversation, command and media services."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import ExitStack
from dataclasses import replace
from typing import Any
from companion_v01.channels.qq.delivery.outcomes import summarize_qq_delivery

from fastapi import Request
from fastapi.responses import JSONResponse

from companion_v01.channels.qq.commands.directed import parse_directed_dialogue
from companion_v01.channels.qq.commands.handler import _group_command_target_status
from companion_v01.channels.qq.commands.parser import resolve_qq_command
from companion_v01.channels.qq.inbound.references import _qq_quoted_message_reference
from companion_v01.characters.pack_config import load_character_care_shop_items


def _directed_dialogue_error_message(error: str) -> str:
    """Local reply for an unusable directed-dialogue entry."""
    if error == "dialogue_command_conflict":
        return "入口名称冲突，请用 /角色 选择正式角色。"
    if error == "dialogue_body_required":
        return "请在入口后加上要说的话。"
    return "这个对话对象暂时不可用。"


def _with_directed_dialogue(context: Any, directed: Any) -> Any:
    """Context for a turn that was spoken to one explicit dialogue target."""
    return replace(
        context,
        should_respond=True,
        should_record=False,
        addressed_to_assistant=True,
        reason="qq_directed_dialogue",
        clean_message=directed.body,
        character_pack_id=directed.target.memory_domain,
        dialogue_target=directed.target,
        reply_mode="text" if directed.target.kind == "service" else context.reply_mode,
    )


def _turn_extra_context_note(context: Any, *, optional_reply: bool) -> str:
    """Extra per-turn model note: only dynamic review markers belong here."""
    return "event.qq_optional_reply_review" if optional_reply else ""


def _rounded_turn_timing(turn_result: Any) -> dict[str, float]:
    """Rounded per-stage timings actually reported by the turn."""
    raw_turn_timing = turn_result.get("timing") if isinstance(turn_result, dict) else None
    if not isinstance(raw_turn_timing, dict):
        return {}
    return {
        str(key): round(float(value), 1)
        for key, value in raw_turn_timing.items()
        if isinstance(value, (int, float))
    }


class QQInboundEventHandler:
    def __init__(
        self, *,
        engine, qq_gateway, runtime_metrics, logger, log_event, dialogue_registry,
        plugin_command_broker_provider, plugin_turn_router, plugin_inputs_bridge,
        attention_runtime, turn_runner, command_handler, passive, content_preparation, send_reply,
    ):
        self.engine = engine
        self.qq_gateway = qq_gateway
        self.runtime_metrics = runtime_metrics
        self.logger = logger
        self.log_event = log_event
        self.dialogue_registry = dialogue_registry
        self.plugin_command_broker_provider = plugin_command_broker_provider
        self.plugin_turn_router = plugin_turn_router
        self.plugin_inputs_bridge = plugin_inputs_bridge
        self.attention_runtime = attention_runtime
        self.turn_runner = turn_runner
        self.command_handler = command_handler
        self.passive = passive
        self.content_preparation = content_preparation
        self.send_reply = send_reply

    def _command_broker(self, request: Request) -> Any:
        """Plugin command broker for this event: injected provider first, then app state."""
        if self.plugin_command_broker_provider is not None:
            return self.plugin_command_broker_provider()
        return getattr(request.app.state, "akane_plugin_command_broker", None)

    async def _resolve_quoted_assistant_reply(
        self, *, context: Any, event: dict[str, Any], record_only_command: bool,
    ) -> tuple[Any, dict[str, Any], bool]:
        """Resolve independent user addressing before plugin-only admission.

        A group message that quotes the assistant is answered even without a
        mention. Returns the context carrying the resolved quote, the already
        resolved evidence so content preparation does not query OneBot twice,
        and whether the turn is only an optional reply review.
        """
        if (
            record_only_command
            or context.should_respond
            or not bool(getattr(context, "is_group", False))
            or context.inbound_message is None
            or context.inbound_message.reply_to is None
        ):
            return context, {}, False
        quoted_resolver = getattr(self.qq_gateway, "resolve_quoted_message_evidence", None)
        if not callable(quoted_resolver):
            return context, {}, False
        resolved_quote = await asyncio.to_thread(quoted_resolver, event, context=context)
        pre_resolved_quote = resolved_quote if isinstance(resolved_quote, dict) else {}
        reply_reference = _qq_quoted_message_reference(pre_resolved_quote)
        if reply_reference:
            context = replace(context, reply_reference=reply_reference)
        quoted_message = (
            pre_resolved_quote.get("quoted_message")
            if isinstance(pre_resolved_quote.get("quoted_message"), dict)
            else {}
        )
        if not (bool(pre_resolved_quote.get("ok")) and bool(quoted_message.get("actor_is_bot"))):
            return context, pre_resolved_quote, False
        context = replace(
            context,
            should_respond=True,
            reason="group_reply_to_assistant",
            addressed_to_assistant=True,
        )
        return context, pre_resolved_quote, not bool(getattr(context, "mentioned_bot", False))

    async def _run_poke_reactor(
        self, *, context: Any, event: dict[str, Any], request: Request, started_at: float,
    ) -> tuple[JSONResponse | None, str, str]:
        """Apply the care/poke side effects of a poke turn.

        Returns ``(early_response, message_override, action_note)``. Only an
        already-applied poke ends the event here; a failed reactor is logged and
        the turn continues with the outcome facts that were really recorded.
        """
        care_module_getter = getattr(self.engine, "get_care_module", None)
        care_module = care_module_getter() if callable(care_module_getter) else None
        char_resources = getattr(self.engine, "desktop_pet_character_resources", None)
        shop_items = (
            load_character_care_shop_items(char_resources, context.character_pack_id)
            if care_module is not None
            and care_module.enabled
            and char_resources
            and context.character_pack_id
            else None
        )
        poke_handler = getattr(self.qq_gateway, "handle_poke_event", None)
        poke_outcome = (
            await asyncio.to_thread(
                poke_handler,
                context,
                event,
                care_module=care_module,
                shop_items=shop_items,
                now_ms=int(event.get("time") or time.time()) * 1000,
            )
            if callable(poke_handler)
            else None
        )
        if poke_outcome is None:
            return None, "", ""
        if str(getattr(poke_outcome, "status", "") or "") == "duplicate":
            duration_ms = (time.perf_counter() - started_at) * 1000
            self.runtime_metrics.observe_request("qq_napcat_event", duration_ms=duration_ms, ok=True)
            self.log_event(
                "qq_poke_duplicate",
                session_id=context.session_id,
                profile_user_id=context.profile_user_id,
                event_id=str(getattr(poke_outcome, "event_id", "") or ""),
            )
            return (
                JSONResponse(
                    {
                        "status": "duplicate",
                        "reason": "poke_event_already_applied",
                        "session_id": context.session_id,
                        "profile_user_id": context.profile_user_id,
                        "character_pack_id": str(getattr(context, "character_pack_id", "") or ""),
                    }
                ),
                "",
                "",
            )
        message_override = str(getattr(poke_outcome, "memory_text", "") or "").strip()
        action_note = str(getattr(poke_outcome, "prompt_text", "") or "").strip()
        if str(getattr(poke_outcome, "status", "") or "") == "failed":
            self.log_event(
                "qq_poke_reactor_failed",
                session_id=context.session_id,
                profile_user_id=context.profile_user_id,
                event_id=str(getattr(poke_outcome, "event_id", "") or ""),
                reason=str(getattr(poke_outcome, "reason", "") or "state_apply_failed"),
            )
        else:
            self.log_event(
                "qq_poke_reactor",
                session_id=context.session_id,
                profile_user_id=context.profile_user_id,
                event_id=str(getattr(poke_outcome, "event_id", "") or ""),
                outcome_kind=str(getattr(poke_outcome, "outcome_kind", "") or "plain"),
                outcome_status=str(getattr(poke_outcome, "status", "") or "ok"),
            )
        await self.plugin_inputs_bridge.publish_poke(
            context=context,
            event=event,
            outcome=poke_outcome,
            request=request,
        )
        return None, message_override, action_note

    def _completed_event_response(
        self, *,
        context: Any,
        started_at: float,
        turn_result: dict[str, Any],
        reply_messages: list[Any],
        send_result: dict[str, Any],
        emotion_mface_result: dict[str, Any],
        emotion_image_result: dict[str, Any],
        file_send_result: dict[str, Any],
        final_failure_notice_result: dict[str, Any],
        attachments_registered: Any,
        turn_timing: dict[str, float],
    ) -> JSONResponse:
        """Record the real delivery result of one finished turn and report it."""
        duration_ms = (time.perf_counter() - started_at) * 1000
        delivery_status = str(send_result.get("status") or "")
        delivery_summary = summarize_qq_delivery({
            **turn_result, "send_result": send_result, "file_send_result": file_send_result,
            "final_failure_notice_result": final_failure_notice_result,
        })
        request_ok = delivery_summary["all_succeeded"]
        visibly_sent = delivery_summary["any_delivered"]
        delivery = send_result.get("delivery") or {}
        voice_result = send_result.get("voice_result") or {}
        voice_reason = str(delivery.get("voice_reason") or "")
        # Log only a bounded reason code, never provider error text or paths.
        if voice_reason and not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", voice_reason):
            voice_reason = "voice_delivery_failed"
        self.runtime_metrics.observe_request("qq_napcat_event", duration_ms=duration_ms, ok=request_ok)
        self.log_event(
            "qq_napcat_event",
            session_id=context.session_id,
            profile_user_id=context.profile_user_id,
            character_pack_id=str(getattr(context, "character_pack_id", "") or ""),
            reason=context.reason,
            sent=visibly_sent,
            delivery_status=delivery_status,
            reply_mode=str(delivery.get("reply_mode") or ""),
            voice_enabled=bool(delivery.get("voice_enabled")),
            voice_sent=bool(delivery_summary["voice_sent_count"]),
            voice_reason=voice_reason,
            model_status=str(turn_result.get("model_status") or ""),
            failure_notice_sent=bool(send_result.get("failure_notice_sent")),
            partial_delivery=delivery_summary["partial_delivery"],
            attachment_count=len(context.attachments or []),
            attachments_registered=len(attachments_registered),
            duration_ms=round(duration_ms, 1),
            turn_timing=turn_timing,
        )
        return JSONResponse(
            {
                "status": "ok" if request_ok else "send_failed",
                "reason": context.reason,
                "session_id": context.session_id,
                "profile_user_id": context.profile_user_id,
                "character_pack_id": str(getattr(context, "character_pack_id", "") or ""),
                # NapCat / OneBot HTTP report supports "quick operation" replies.
                # Do not include a "reply" field here, or it may send a second
                # aggregated message after our explicit send_replies() call.
                "sent_count": delivery_summary["text_sent_count"] + delivery_summary["notice_sent_count"],
                "attachment_count": len(context.attachments or []),
                "attachments_registered": len(attachments_registered),
                "send_result": send_result,
                "emotion_mface_result": emotion_mface_result,
                "emotion_image_result": emotion_image_result,
                "file_send_result": file_send_result,
                "final_failure_notice_result": final_failure_notice_result,
            }
        )

    async def handle(self, *, request: Request, event: dict[str, Any], started_at: float) -> JSONResponse:
        context = None
        turn_timing: dict[str, float] = {}
        plugin_inputs = ExitStack()
        plugin_inbound = ""
        try:
            # 1. Address the event: directed dialogue, group command target, quote evidence.
            context = self.qq_gateway.build_message_context(event)
            command_broker = self._command_broker(request)
            directed = parse_directed_dialogue(
                self.dialogue_registry, context.clean_message,
                default_pack=context.character_pack_id, plugin_broker=command_broker,
            )
            if directed is not None:
                if context.is_group and not context.mentioned_bot:
                    return JSONResponse({"status": "ignored", "reason": "group_command_requires_explicit_mention"})
                if directed.error:
                    message = _directed_dialogue_error_message(directed.error)
                    sent = await self.send_reply(context, message)
                    return self.command_handler._local_command_response(
                        context, started_at=started_at, reason="qq_directed_dialogue",
                        command_status=directed.error, command_ok=False, send_result=sent,
                    )
                context = _with_directed_dialogue(context, directed)
            command_target = _group_command_target_status(self.qq_gateway, context, command_broker)
            record_only_command = command_target == "unselected"
            if record_only_command:
                context = replace(
                    context,
                    should_respond=False,
                    should_record=True,
                    reason="group_command_requires_explicit_mention",
                    addressed_to_assistant=False,
                )
            context, pre_resolved_quote, optional_reply = await self._resolve_quoted_assistant_reply(
                context=context, event=event, record_only_command=record_only_command,
            )

            # 2. Plugin admission, then the observed/passive exit for turns that do not respond.
            if (
                directed is None
                and not record_only_command
                and self.plugin_turn_router is not None
                and getattr(context, "inbound_message", None) is not None
            ):
                plugin_inbound = plugin_inputs.enter_context(self.plugin_turn_router.inbound(
                    self.plugin_inputs_bridge.invocation_context(context), required=not context.should_respond))
            if directed is None and not record_only_command:
                await self.plugin_inputs_bridge.publish_message(context=context, event=event, request=request)
            if plugin_inbound and self.plugin_turn_router.inbound_requested(plugin_inbound) and not context.should_respond:
                context = replace(
                    context,
                    should_respond=True,
                    reason="plugin_event_requested_turn",
                    addressed_to_assistant=True,
                )
            if not context.should_respond:
                return await self.passive.handle(
                    context=context, event=event, started_at=started_at, record_only_command=record_only_command,
                )

            # 3. A responding turn: local commands keep priority over content preparation.
            self.attention_runtime.cancel(context)

            command_context = context if directed is None else replace(context, clean_message="")
            resolution = resolve_qq_command(str(command_context.clean_message or "").strip())
            command_response = await self.command_handler.handle_early(
                context=context, command_context=command_context, request=request, started_at=started_at,
                resolution=resolution,
            )
            if command_response is not None:
                return command_response

            action_note = ""
            message_override = ""
            extra_context_note = _turn_extra_context_note(context, optional_reply=optional_reply)

            if context.reason == "qq_poke":
                poke_response, message_override, action_note = await self._run_poke_reactor(
                    context=context, event=event, request=request, started_at=started_at,
                )
                if poke_response is not None:
                    return poke_response

            command_outcome = await self.command_handler.handle(
                context=context, command_context=command_context, event=event, request=request,
                started_at=started_at, action_note=action_note, message_override=message_override,
                resolution=resolution, pre_resolved_quote=pre_resolved_quote,
            )
            if command_outcome.response is not None:
                return command_outcome.response
            action_note = command_outcome.action_note
            message_override = command_outcome.message_override

            if (directed is None and resolution is None and context.reason != "qq_poke"
                    and (not context.is_group or context.mentioned_bot)
                    and not (plugin_inbound and self.plugin_turn_router.inbound_requested(plugin_inbound))):
                selected_response = await self.command_handler.handle_selected_subagent(
                    context=context, event=event, started_at=started_at,
                    pre_resolved_quote=pre_resolved_quote,
                )
                if selected_response is not None:
                    return selected_response

            # 4. Prepare content, then run the shared engine turn.
            prepared_content = await self.content_preparation.prepare(
                context=context, event=event, pre_resolved_quote=pre_resolved_quote,
                extra_context_note=extra_context_note, action_note=action_note,
                message_override=message_override, plugin_inbound=plugin_inbound, started_at=started_at,
            )
            if prepared_content.response is not None:
                return prepared_content.response
            context = prepared_content.context
            attachments_registered = prepared_content.attachments_registered
            attachment_ids = prepared_content.attachment_ids
            native_user_images = prepared_content.native_user_images
            extra_context_note = prepared_content.extra_context_note

            turn_payload = self.turn_runner.prepare_payload(
                context=context,
                event=event,
                message_override=message_override,
                action_note=action_note,
                extra_context_note=extra_context_note,
            )
            if optional_reply:
                turn_payload["turn_kind"] = "qq_optional_reply"
            if native_user_images:
                turn_payload["native_user_images"] = native_user_images
            if attachment_ids:
                # Bind relative selectors such as inspect_attachment(latest) to
                # evidence from this QQ event, rather than the shared group's
                # historical workspace.
                turn_payload["qq_current_attachment_ids"] = list(attachment_ids)
            turn_payload.update(self.plugin_inputs_bridge.marker(plugin_inbound))
            turn_result = await self.turn_runner.run(context=context, event=event, turn_payload=turn_payload)

            # 5. Read what the turn really produced; nothing here assumes delivery happened.
            turn_timing = _rounded_turn_timing(turn_result)
            reply_messages = list(turn_result.get("reply_messages") or [])
            send_result = dict(
                turn_result.get("send_result") or {"ok": False, "reason": "missing_send_result", "results": []}
            )
            emotion_mface_result = dict(
                turn_result.get("emotion_mface_result") or {"ok": True, "status": "skipped", "reason": "missing_result"}
            )
            emotion_image_result = dict(
                turn_result.get("emotion_image_result") or {"ok": True, "status": "skipped", "reason": "missing_result"}
            )
            file_send_result = dict(turn_result.get("file_send_result") or {"ok": True, "count": 0, "results": []})
            final_failure_notice_result = dict(
                turn_result.get("final_failure_notice_result")
                or {"ok": True, "status": "skipped", "reason": "missing_result"}
            )
        except Exception as exc:
            return self.failure_response(exc, started_at=started_at, event=event, context=context)

        finally:
            plugin_inputs.close()

        return self._completed_event_response(
            context=context,
            started_at=started_at,
            turn_result=turn_result,
            reply_messages=reply_messages,
            send_result=send_result,
            emotion_mface_result=emotion_mface_result,
            emotion_image_result=emotion_image_result,
            file_send_result=file_send_result,
            final_failure_notice_result=final_failure_notice_result,
            attachments_registered=attachments_registered,
            turn_timing=turn_timing,
        )

    def failure_response(self, exc: Exception, *, started_at: float,
                         event: Any = None, context: Any = None) -> JSONResponse:
        duration_ms = (time.perf_counter() - started_at) * 1000
        self.runtime_metrics.observe_request("qq_napcat_event", duration_ms=duration_ms, ok=False)
        error_type = exc.__class__.__name__
        error_logger = getattr(self.logger, "error", None)
        if callable(error_logger):
            error_logger("qq_napcat_event failed: %s", error_type)
        self.log_event(
            "qq_napcat_event_error", session_id=getattr(context, "session_id", ""),
            profile_user_id=getattr(context, "profile_user_id", ""),
            post_type=str(event.get("post_type") or "") if isinstance(event, dict) else "",
            message_type=str(event.get("message_type") or "") if isinstance(event, dict) else "",
            reason=error_type, duration_ms=round(duration_ms, 1),
        )
        return JSONResponse({"status": "error", "reason": "qq_event_processing_failed",
                             "error_type": error_type, "message": "QQ 消息处理失败，请稍后重试。"})
