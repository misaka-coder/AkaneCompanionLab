"""One QQ model stream: staged replies, artifact delivery and final outcome recording."""

from __future__ import annotations

import time
from typing import Any, Callable

from companion_v01.channels.qq.delivery.artifacts import (
    _hydrate_plugin_managed_artifact_events,
    _qq_file_delivery_event_identity,
    _qq_has_visible_action_receipt,
)
from companion_v01.channels.qq.delivery.replies import (
    _load_qq_delivery_config,
    _normalize_reply_medium,
    _send_qq_delivery,
    _send_qq_emotion_image_fallback,
    _streaming_allows_text,
    _streaming_allows_tool_preface,
)
from companion_v01.channels.qq.delivery.stream import (
    QQTextReplyStream,
)
from companion_v01.channels.qq.delivery.material_projection import send_qq_files_with_projection
from companion_v01.channels.qq.delivery.outcomes import (
    delivered_text_messages,
    retryable_send,
    successful_send_count,
    summarize_qq_delivery,
)
from companion_v01.channels.qq.resources import (
    qq_current_outfit_id_from_turn_payload as _qq_current_outfit_id_from_turn_payload,
)
from companion_v01.plugins.results.text import apply_plugin_text_presentation_policy
from companion_v01.agent.controls.cancellation import cancellation_requested


def _merge_qq_file_delivery_events(
    streamed_delivery_events: list[dict[str, Any]],
    frame_delivery_events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split one frame's own events from the merged, deduplicated file events.

    One physical artifact may first appear as a generation receipt
    (send_to_user=false) and later as an explicit send_file handoff. The
    delivery decision is the stronger, later state and must not be discarded as
    a duplicate.
    """
    retained_frame_events = [
        dict(event)
        for event in frame_delivery_events
        if isinstance(event, dict)
        and str(event.get("type") or "").strip() not in {"generated_file_ready", "file_ready", "file_unavailable"}
    ]
    merged_file_events: list[dict[str, Any]] = []
    delivery_event_indexes: dict[tuple[str, str], int] = {}
    for raw_event in [*streamed_delivery_events, *frame_delivery_events]:
        if not isinstance(raw_event, dict):
            continue
        event = dict(raw_event)
        event_type = str(event.get("type") or "").strip()
        if event_type not in {"generated_file_ready", "file_ready", "file_unavailable"}:
            continue
        identity = _qq_file_delivery_event_identity(event)
        if identity:
            existing_index = delivery_event_indexes.get(identity)
            if existing_index is not None:
                existing = merged_file_events[existing_index]
                if bool(event.get("send_to_user")) and not bool(existing.get("send_to_user")):
                    merged_file_events[existing_index] = event
                continue
            delivery_event_indexes[identity] = len(merged_file_events)
        merged_file_events.append(event)
    return retained_frame_events, merged_file_events


def _apply_qq_single_message_delivery(
    final_reply_messages: list[str],
    *,
    frame: dict[str, Any],
    turn_payload: dict[str, Any],
) -> list[str]:
    """One plugin bubble: keep its fixed prefix/suffix around the model's body."""
    body = str(frame.get("speech") or "").strip() or "\n".join(final_reply_messages).strip()
    prefix = str(turn_payload.get("plugin_text_prefix") or "").strip()
    suffix = str(turn_payload.get("plugin_text_suffix") or "").strip()
    if prefix and body.startswith(prefix):
        body = body[len(prefix) :].lstrip()
    if suffix and body.endswith(suffix):
        body = body[: -len(suffix)].rstrip()
    if not body:
        return []
    return ["\n".join(part for part in (prefix, body, suffix) if part)]


def _qq_host_failure_explanation(frame: dict[str, Any]) -> str:
    """The host's own sentence for failures QQ must not flatten.

    Only host-authored frames qualify: a model-authored reply is never replaced.
    A provider timeout is worth stating by name, because the user can decide to
    resend later; other host failures keep the generic interactive notice. The
    internal reason code and provider text stay out of the message.
    """
    if frame.get("_emotion_model_authored") is not False:
        return ""
    if frame.get("_multimodal_unavailable"):
        return str(frame.get("speech") or "").strip()
    service_failure = frame.get("_service_failure")
    if isinstance(service_failure, dict) and str(service_failure.get("reason") or "") == "provider_timeout":
        return str(frame.get("speech") or "").strip()
    return ""


def _notify_qq_incomplete_turn(
    *,
    qq_gateway: Any,
    context: Any,
    frame: dict[str, Any],
    turn_payload: dict[str, Any],
    deliberate_silence: bool,
    final_frame_received: bool,
    visible_speech_delivered: bool,
    visible_file_delivered: bool,
    visible_action_delivered: bool,
    tool_preface_delivered: bool,
    final_streamed_text_delivered: bool,
    shop_cards_only: bool,
    text_delivery_unresolved: bool,
) -> tuple[dict[str, Any], str]:
    """Surface a transport-level status when the turn delivered no real reply.

    A streamed tool preface or emotion is not an authoritative final reply, and
    a plugin event owns its own retry, so neither counts as a user-facing
    completion. The turn is never rerun here: a tool may already have produced
    irreversible side effects. Returns the notice receipt and the notice text
    that the caller should add to the delivered replies.
    """
    skipped = {"ok": True, "status": "skipped", "reason": "visible_delivery_present"}
    # Plugin events are durable, host-initiated work.  Their caller receives
    # the structured failure below and owns retry/backoff; sending the
    # interactive "please try again" notice would expose an internal retry as
    # a user-facing message and can spam the destination on every attempt.
    # Successful plugin replies still use the exact same rendering path.
    if str(turn_payload.get("turn_kind") or "").strip().lower() == "plugin_event" or shop_cards_only:
        return skipped, ""
    if bool(frame.get("_turn_stopped") or deliberate_silence):
        return skipped, ""
    if text_delivery_unresolved and final_frame_received and not frame.get("_transient_final_failure"):
        # A completed model reply with an uncertain send is not a failed
        # generation. Do not invite the user to repeat potentially sent text.
        return {"ok": True, "status": "skipped", "reason": "text_delivery_unresolved"}, ""
    if not (
        (not visible_speech_delivered and not visible_file_delivered and not visible_action_delivered)
        or (not final_frame_received and not visible_file_delivered and not visible_action_delivered)
        or (
            bool(frame.get("_transient_final_failure"))
            and tool_preface_delivered
            and not final_streamed_text_delivered
            and not visible_file_delivered
            and not visible_action_delivered
        )
    ):
        return skipped, ""
    notice = "这次没有形成可交付的文字结果，刚才的处理没有完整结束。请再试一次。"
    host_explanation = _qq_host_failure_explanation(frame)
    if host_explanation:
        # This is an explicit host notice, not the persona fallback suppressed
        # above. Keep its actionable explanation while the model stays failed.
        notice = host_explanation
    notice_result = qq_gateway.send_reply(context, notice)
    return notice_result, (notice if notice_result.get("ok") else "")


def _notify_qq_generated_result(
    *,
    qq_gateway: Any,
    context: Any,
    final_reply_messages: list[str],
    file_send_result: dict[str, Any],
    shop_cards_only: bool,
) -> tuple[dict[str, Any], str]:
    """Tell the user a result was produced when the turn has no reply text."""
    if final_reply_messages or int(file_send_result.get("count") or 0) <= 0 or shop_cards_only:
        return {"ok": True, "status": "skipped", "reason": "final_reply_present"}, ""
    if not bool(file_send_result.get("ok")):
        return {"ok": True, "status": "skipped", "reason": "delivery_failure_notice_will_be_sent"}, ""
    fallback_text = "结果已经生成，我发给你了。"
    result = qq_gateway.send_reply(context, fallback_text)
    result["status"] = (
        "generated_result_notice_sent" if result.get("ok") else "generated_result_notice_failed"
    )
    return result, (fallback_text if result.get("ok") else "")


def _report_qq_file_delivery_outcome(
    *,
    qq_gateway: Any,
    context: Any,
    file_send_result: dict[str, Any],
    delivery_events: list[dict[str, Any]],
    card_results: list[dict[str, Any]],
    shop_cards_only: bool,
) -> dict[str, Any]:
    """Send the real file-delivery feedback and record the delivery note."""
    result = {"ok": True, "status": "skipped", "reason": "no_delivery_issue"}
    file_delivery_status = str(file_send_result.get("status") or "").strip().lower()
    session_id = str(getattr(context, "session_id", "") or "")
    if shop_cards_only:
        failed_ids = {item.get("source_id") for item in card_results if not item.get("ok")}
        if not failed_ids:
            qq_gateway.add_delivery_note(session_id, "【上一轮交付状态】商品确认图已发送。")
            return result
        notices = [str(event.get("fallback_text") or "").strip() for event in delivery_events
                   if isinstance(event, dict) and isinstance(event.get("file"), dict)
                   and event["file"].get("source_id") in failed_ids and event.get("fallback_text")]
        text = "商品变更已保存，确认图没能送达，先给你文字版。"
        if notices:
            text += "\n\n" + "\n\n".join(dict.fromkeys(notices))
        result = qq_gateway.send_reply(context, text)
        notice_sent = bool(result.get("ok"))
        result["status"] = "text_fallback_sent" if notice_sent else "text_fallback_failed"
        qq_gateway.add_delivery_note(session_id, "【上一轮交付状态】商品变更已保存，确认图发送失败；" +
                                     ("文字确认已发送。" if notice_sent else "文字确认也未能发送。"))
        return result
    if file_delivery_status == "partial":
        result = qq_gateway.send_reply(
            context,
            "这次只有一部分音频/文件发送成功，完整生成结果仍保留在工作台，可以稍后补发。",
        )
        result["status"] = "partial_notice_sent" if result.get("ok") else "partial_notice_failed"
        qq_gateway.add_delivery_note(session_id, "【上一轮交付状态】生成结果只发送成功一部分，完整文件仍在工作台。")
        return result
    if file_delivery_status == "failed" or (
        int(file_send_result.get("count") or 0) > 0 and not bool(file_send_result.get("ok"))
    ):
        result = qq_gateway.send_reply(
            context,
            "文件这次发送失败了，现有结果仍保留着，可以稍后再试。",
        )
        notice_sent = bool(result.get("ok"))
        result["status"] = "failure_notice_sent" if notice_sent else "failure_notice_failed"
        notice_outcome = "失败提示已发送。" if notice_sent else "失败提示也未发送成功。"
        qq_gateway.add_delivery_note(session_id, "【上一轮交付状态】文件发送失败，文件仍在工作台。" + notice_outcome)
        return result
    if int(file_send_result.get("count") or 0) > 0 and bool(file_send_result.get("ok")):
        qq_gateway.add_delivery_note(
            session_id,
            f"【上一轮交付状态】文件发送成功（共 {file_send_result.get('count', 0)} 个）。",
        )
    return result


def _deliver_qq_turn_emotion(
    *,
    engine: Any,
    qq_gateway: Any,
    context: Any,
    frame: dict[str, Any],
    turn_payload: dict[str, Any],
    deliberate_silence: bool,
    delivery_summary: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send the model-authored emotion, but only after the turn really delivered."""
    if frame.get("_emotion_model_authored") is False:
        host_authored = {"ok": True, "status": "skipped", "reason": "emotion_not_model_authored"}
        return dict(host_authored), dict(host_authored)
    emotion_image_result = {"ok": True, "status": "skipped", "reason": "not_attempted"}
    if not (
        not bool(frame.get("_transient_final_failure") or frame.get("_turn_stopped")
                 or frame.get("status") == "stopped" or deliberate_silence)
        and delivery_summary["reply_delivered"]
    ):
        return {
            "ok": True,
            "status": "skipped",
            "reason": (
                str(frame.get("_notification_suppressed") or "model_silence")
                if deliberate_silence
                else "main_delivery_failed"
            ),
        }, emotion_image_result
    qq_delivery_config = _load_qq_delivery_config(engine, context)
    current_outfit_id = _qq_current_outfit_id_from_turn_payload(turn_payload)
    emotion_mface_result = qq_gateway.send_emotion_mface(
        context,
        frame,
        qq_delivery_config=qq_delivery_config,
    )
    if emotion_mface_result.get("status") == "skipped" and emotion_mface_result.get("reason") in {
        "dedupe_interval", "delivery_in_progress", "group_emotion_disabled",
    }:
        return emotion_mface_result, dict(emotion_mface_result)
    if emotion_mface_result.get("status") != "sent":
        emotion_image_result = _send_qq_emotion_image_fallback(
            engine=engine,
            qq_gateway=qq_gateway,
            context=context,
            frame=frame,
            qq_delivery_config=qq_delivery_config,
            current_outfit_id=current_outfit_id,
        )
    return emotion_mface_result, emotion_image_result


def _process_qq_turn_streaming(
    *,
    engine: Any,
    qq_gateway: Any,
    context: Any,
    turn_payload: dict[str, Any],
    config_module: Any,
    tts_client: Any = None,
    settings: Any = None,
    prepared_frame: dict[str, Any] | None = None,
    additional_delivery_events: list[dict[str, Any]] | Callable | None = None,
    file_target_allowed: Callable | None = None,
    begin_attention_reply: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    timing_started_at = time.perf_counter()
    timing: dict[str, float] = {}
    # Add live, Bot-bound session identity only when a queued/direct/ambient
    # turn actually runs. Do not rewrite its saved message or quoted history.
    turn_payload = dict(turn_payload)
    turn_payload.pop("_host_dialogue_target", None)
    target = getattr(context, "dialogue_target", None)
    if target is not None:
        from companion_v01.conversation.targets import registry_for
        registry_for(engine).validate(target)
        turn_payload["_host_dialogue_target"] = target
        turn_payload["character_pack_id"] = target.memory_domain
    identity_builder = getattr(qq_gateway, "build_group_identity_context", None)
    if bool(getattr(context, "is_group", False)) and callable(identity_builder):
        identity_context = identity_builder(int(getattr(context, "group_id", 0) or 0))
        if identity_context:
            turn_payload["stable_extra_context"] = "\n\n".join(
                part
                for part in (identity_context, str(turn_payload.get("stable_extra_context") or "").strip())
                if part
            )
    streamed_delivery_events: list[dict[str, Any]] = []
    frame: dict[str, Any] = dict(prepared_frame) if prepared_frame is not None else {}
    final_frame_received = prepared_frame is not None
    model_status = "not_requested"
    single_message_delivery = (
        str(turn_payload.get("plugin_text_delivery") or "").strip().lower() == "single_message"
    )
    active_reply_mode = (
        _normalize_reply_medium(getattr(context, "reply_mode", ""))
        or _normalize_reply_medium(qq_gateway.resolve_reply_mode(getattr(context, "session_id", "")))
        or "text"
    )
    text_stream = QQTextReplyStream(qq_gateway=qq_gateway, context=context, config_module=config_module,
        allow_text=_streaming_allows_text(active_reply_mode), single_message=single_message_delivery)
    stream_enabled = text_stream.enabled
    streamed_messages, stream_send_results = text_stream.streamed, text_stream.results
    tool_delivered_messages = text_stream.tool_delivered

    # 1. Run the model stream; every later stage reads what it really produced.
    engine_started_at = time.perf_counter()
    run_model = prepared_frame is None and not cancellation_requested()
    if run_model:
        model_status = "running"
    stream_events = engine.process_turn_stream(turn_payload) if run_model else ()
    for stream_event in stream_events:
        if not isinstance(stream_event, dict):
            continue
        event_type = str(stream_event.get("type") or "").strip()
        text_stream.remember_tool_delivery(stream_event)
        if begin_attention_reply is not None:
            if cancellation_requested():
                close_stream = getattr(stream_events, "close", None)
                if callable(close_stream):
                    close_stream()
                break
            candidate = stream_event.get("payload") if event_type == "final_ui" else {}
            starts_reply = (
                event_type == "speech_segment" and stream_enabled
                and bool(str(stream_event.get("text") or "").strip())
                and _streaming_allows_tool_preface(active_reply_mode)
            ) or (isinstance(candidate, dict) and bool(
                str(candidate.get("speech") or "").strip() or _qq_has_visible_action_receipt(candidate.get("tool_events"))
            ))
            if starts_reply and not begin_attention_reply():
                continue
        if event_type in {"generated_file_ready", "file_ready", "file_unavailable"}:
            streamed_delivery_events.append(dict(stream_event))
        if event_type in {"speech_segment", "speech_reset", "assistant_stage_decision"}:
            text_stream.consume(stream_event)
            continue
        if event_type == "turn_stopped":
            model_status = "stopped"
            frame = dict(stream_event.get("payload") or {})
            frame["_turn_stopped"] = True
            final_frame_received = True
            text_stream.consume(stream_event)
            continue
        if event_type == "final_ui" and isinstance(stream_event.get("payload"), dict):
            frame = dict(stream_event.get("payload") or {})
            model_status = "failed" if frame.get("_transient_final_failure") else "stopped" if frame.get("status") == "stopped" else "completed"
            final_frame_received = True
            if (
                text_stream.pending
                and bool(frame.get("_transient_final_failure"))
                and _streaming_allows_text(active_reply_mode)
            ):
                # The final contract failed after real speech was parsed.  Keep
                # that truthful partial delivery, while the generic fallback in
                # the transient frame remains suppressed below.
                text_stream.flush()

    # 2. Flush whatever the stream left pending before the turn ends.
    if (
        stream_enabled
        and text_stream.pending
        and not frame
        and _streaming_allows_text(active_reply_mode)
    ):
        text_stream.flush()

    # 3. Nothing streamed and no frame arrived: run the non-streaming turn.
    if prepared_frame is None and not frame and not streamed_messages and not cancellation_requested():
        frame = engine.process_turn(turn_payload)
        final_frame_received = bool(frame)
        model_status = "failed" if frame.get("_transient_final_failure") else "stopped" if frame.get("status") == "stopped" else "completed" if frame else "failed"
    # The generator includes provider calls, tool execution, and any streamed
    # QQ sends performed while it yields. Keep the label honest: this is not a
    # provider-only latency measurement.
    timing["turn_processing_ms"] = round((time.perf_counter() - engine_started_at) * 1000, 1)

    apply_plugin_text_presentation_policy(
        frame,
        strip_leading_addresses_from=turn_payload.get(
            "plugin_text_strip_leading_addresses",
            (),
        ),
    )

    if cancellation_requested():
        model_status = "stopped"
        frame = {"status": "stopped", "speech": "", "speech_segments": [], "tool_events": [],
                 "reason": str(frame.get("reason") or "user_stopped"),
                 "_turn_stopped": True, "_deliberate_silence": True}
        streamed_delivery_events = []
        final_frame_received = True
        text_stream.consume({"type": "turn_stopped"})
    # 4. Adopt the frame, or the cancellation override, and merge its file events.
    extra_events = additional_delivery_events() if callable(additional_delivery_events) else additional_delivery_events
    frame_delivery_events = [*(frame.get("tool_events") if isinstance(frame.get("tool_events"), list) else []),
                             *(extra_events or [])]
    visible_action_delivered = _qq_has_visible_action_receipt(frame_delivery_events)
    for event in frame_delivery_events:
        if isinstance(event, dict):
            text_stream.remember_tool_delivery(event)
    visible_action_delivered = visible_action_delivered or bool(tool_delivered_messages)
    deliberate_silence = bool(frame.get("_deliberate_silence") or frame.get("_notification_suppressed"))
    retained_frame_events, merged_file_events = _merge_qq_file_delivery_events(
        streamed_delivery_events,
        frame_delivery_events,
    )
    if merged_file_events:
        frame["tool_events"] = [*retained_frame_events, *merged_file_events]

    # 5. Send files and managed artifacts before the final text, so transport
    #    feedback can follow the model's completed reply.
    delivery_events, artifact_resolution_failures = _hydrate_plugin_managed_artifact_events(
        engine=engine,
        context=context,
        tool_events=list(frame.get("tool_events") or []),
    )
    file_delivery_started_at = time.perf_counter()
    file_send_result = (
        send_qq_files_with_projection(
            engine=engine, qq_gateway=qq_gateway, context=context, events=delivery_events,
            **({"target_allowed": file_target_allowed} if file_target_allowed else {}),
        )
    )
    if artifact_resolution_failures:
        delivery_results = [
            *list(file_send_result.get("results") or []),
            *artifact_resolution_failures,
        ]
        any_sent = any(successful_send_count(item) for item in delivery_results)
        file_send_result = {
            "ok": False,
            "status": "partial" if any_sent else "failed",
            "count": len(delivery_results),
            "results": delivery_results,
        }

    card_results = list(file_send_result.get("results") or [])
    shop_cards_only = bool(card_results) and all(item.get("source_type") == "shop_confirmation" for item in card_results)
    file_delivery_attempted = int(file_send_result.get("count") or 0) > 0
    file_delivery_failed = file_delivery_attempted and not bool(file_send_result.get("ok"))
    timing["file_delivery_ms"] = round((time.perf_counter() - file_delivery_started_at) * 1000, 1)
    # 6. Decide the final text/voice and keep the real result sources. An
    #    auxiliary delivery failure must not turn a successfully completed LLM
    #    turn into an apparent system crash.
    final_reply_messages = (
        []
        if bool(frame.get("_transient_final_failure") or deliberate_silence)
        else qq_gateway.render_reply_messages(frame)
    )
    if single_message_delivery and final_reply_messages:
        final_reply_messages = _apply_qq_single_message_delivery(
            final_reply_messages,
            frame=frame,
            turn_payload=turn_payload,
        )
    reply_messages = final_reply_messages
    unsent_reply_messages = text_stream.remaining(reply_messages, failed=bool(frame.get("_transient_final_failure")))
    text_delivery_started_at = time.perf_counter()
    send_result = (
        _send_qq_delivery(
            engine=engine,
            qq_gateway=qq_gateway,
            context=context,
            frame=frame,
            reply_messages=reply_messages,
            unsent_reply_messages=unsent_reply_messages,
            streamed_messages=streamed_messages,
            config_module=config_module,
            tts_client=tts_client,
            settings=settings,
        )
    )
    timing["text_and_voice_delivery_ms"] = round((time.perf_counter() - text_delivery_started_at) * 1000, 1)
    text_result = send_result["text_result"]
    delivered_reply_messages = [*streamed_messages, *delivered_text_messages(unsent_reply_messages, text_result)]
    if stream_send_results:
        final_text_results = text_result.get("results", [])
        deferred_compensated = (
            bool(text_stream.deferred) and bool(unsent_reply_messages)
            and len(final_text_results) == len(unsent_reply_messages)
            and all(successful_send_count(item) for item in final_text_results)
        )
        text_result = {
            "ok": bool(text_result.get("ok")) and all(
                item.get("ok") or (deferred_compensated and retryable_send(item))
                for item in stream_send_results),
            "count": len(stream_send_results) + int(text_result.get("count") or 0),
            "results": [*stream_send_results, *text_result.get("results", [])],
            **({"fallback_from_voice": True} if text_result.get("fallback_from_voice") else {}),
        }
        send_result["text_result"] = text_result
        send_result["ok"] = bool(send_result.get("ok")) and bool(text_result["ok"])
    primary_delivery = summarize_qq_delivery({
        "send_result": send_result, "file_send_result": file_send_result,
        "visible_action_delivered": visible_action_delivered,
    })
    # A successful voice reply is a real reply even when voice-only sent no text.
    visible_speech_delivered = bool(primary_delivery["text_sent_count"] or primary_delivery["voice_sent_count"])
    visible_file_delivered = bool(primary_delivery["file_sent_count"])
    # 7. Report an incomplete turn, then settle streamed and stopped receipts.
    final_failure_notice_result, final_failure_notice_text = _notify_qq_incomplete_turn(
        qq_gateway=qq_gateway,
        context=context,
        frame=frame,
        turn_payload=turn_payload,
        deliberate_silence=deliberate_silence,
        final_frame_received=final_frame_received,
        visible_speech_delivered=visible_speech_delivered,
        visible_file_delivered=visible_file_delivered,
        visible_action_delivered=visible_action_delivered,
        tool_preface_delivered=text_stream.tool_preface_delivered,
        final_streamed_text_delivered=text_stream.final_streamed_text_delivered,
        shop_cards_only=shop_cards_only,
        text_delivery_unresolved=bool(final_reply_messages) and any(
            not item.get("ok") and not retryable_send(item) for item in text_result.get("results", [])),
    )
    if final_failure_notice_text:
        reply_messages.append(final_failure_notice_text)
        delivered_reply_messages.append(final_failure_notice_text)
        send_result = dict(send_result)
        send_result_results = [
            *list(send_result.get("results") or []),
            dict(final_failure_notice_result),
        ]
        send_result.update(
            {
                "ok": bool(send_result.get("ok")) and all(bool(item.get("ok")) for item in send_result_results),
                "count": len(send_result_results),
                "results": send_result_results,
                "final_failure_notice": True,
            }
        )
    if stream_send_results:
        combined_results = [*stream_send_results, *list(send_result.get("results") or [])]
        send_result = {
            # Synthesis/admission failures have no transport result to merge.
            # Successful streamed text must not erase the selected voice failure.
            # Known failed stream attempts may now be compensated; the text
            # aggregate above already settled them without erasing their leaves.
            "ok": bool(send_result.get("ok")),
            "count": len(combined_results),
            "streamed_count": len(streamed_messages),
            "deferred_count": len(unsent_reply_messages),
            "results": combined_results,
            "delivery": send_result.get("delivery"),
            "text_result": send_result.get("text_result"),
            "voice_result": send_result.get("voice_result"),
            "final_failure_notice": bool(send_result.get("final_failure_notice")),
        }
    if bool(frame.get("_turn_stopped")):
        send_result = {
            **send_result,
            "ok": True,
            "status": "stopped",
            "reason": str(frame.get("reason") or "user_stopped"),
            "count": 0,
            "results": [],
        }

    # 8. Emotion, generated-result/file feedback and session notes, then stickers.
    emotion_started_at = time.perf_counter()
    emotion_mface_result, emotion_image_result = _deliver_qq_turn_emotion(
        engine=engine,
        qq_gateway=qq_gateway,
        context=context,
        frame=frame,
        turn_payload=turn_payload,
        deliberate_silence=deliberate_silence,
        delivery_summary=primary_delivery,
    )
    timing["emotion_delivery_ms"] = round((time.perf_counter() - emotion_started_at) * 1000, 1)

    final_reply_fallback_result, result_notice_text = _notify_qq_generated_result(
        qq_gateway=qq_gateway,
        context=context,
        final_reply_messages=final_reply_messages,
        file_send_result=file_send_result,
        shop_cards_only=shop_cards_only,
    )
    if result_notice_text:
        reply_messages.append(result_notice_text)
        delivered_reply_messages.append(result_notice_text)
        send_result = dict(send_result)
        send_result_results = [
            *list(send_result.get("results") or []),
            dict(final_reply_fallback_result),
        ]
        send_result.update(
            {
                "ok": bool(send_result.get("ok")) and all(bool(item.get("ok")) for item in send_result_results),
                "count": len(send_result_results),
                "results": send_result_results,
            }
        )
    file_delivery_feedback_result = _report_qq_file_delivery_outcome(
        qq_gateway=qq_gateway,
        context=context,
        file_send_result=file_send_result,
        delivery_events=delivery_events,
        card_results=card_results,
        shop_cards_only=shop_cards_only,
    )
    sticker_started_at = time.perf_counter()
    sticker_send_result = qq_gateway.send_stickers(
        context,
        list(frame.get("tool_events") or []),
    )
    timing["sticker_delivery_ms"] = round((time.perf_counter() - sticker_started_at) * 1000, 1)
    if (
        deliberate_silence
        and not frame.get("_turn_stopped")
        and not delivered_reply_messages
        and not visible_file_delivered
        and not visible_action_delivered
        and not (sticker_send_result.get("ok") and sticker_send_result.get("count"))
        and send_result.get("ok")
    ):
        send_result = {
            **send_result,
            "status": "suppressed",
            "reason": str(frame.get("_notification_suppressed") or "model_silence"),
        }
    # 9. Final receipt: real transport facts, never assumed delivery.
    timing["total_ms"] = round((time.perf_counter() - timing_started_at) * 1000, 1)
    if cancellation_requested():
        frame["status"] = "stopped"
    # A successfully transmitted error notice is not a completed model reply.
    # Preserve transport facts separately so partial speech/files stay auditable.
    model_incomplete = not final_frame_received or bool(frame.get("_transient_final_failure"))
    memory_failure = frame.get("_memcore_failure")
    persistence_failed = isinstance(memory_failure, dict) and memory_failure.get("reason") == "input_turn_completion_failed"
    if not bool(frame.get("_turn_stopped") or frame.get("status") == "stopped") and (
        model_incomplete or persistence_failed
    ):
        if model_incomplete:
            model_status = "failed"
        send_result = {
            **send_result,
            "ok": False,
            "status": "failed",
            "reason": "model_turn_incomplete" if model_incomplete else "reply_persistence_failed",
            "transport_ok": bool(send_result.get("ok")) and bool(final_failure_notice_result.get("ok")),
            "failure_notice_sent": bool(final_failure_notice_result.get("ok"))
                and final_failure_notice_result.get("status") != "skipped",
        }
    result = {
        "frame": frame,
        "reply_messages": delivered_reply_messages,
        "send_result": send_result,
        "emotion_mface_result": emotion_mface_result,
        "emotion_image_result": emotion_image_result,
        "file_send_result": file_send_result,
        "final_reply_fallback_result": final_reply_fallback_result,
        "file_delivery_feedback_result": file_delivery_feedback_result,
        "final_failure_notice_result": final_failure_notice_result,
        "sticker_send_result": sticker_send_result,
        "visible_action_delivered": visible_action_delivered,
        "final_frame_received": bool(final_frame_received),
        "model_status": model_status,
        "text_suppression": {
            "status": "suppressed" if frame.get("_notification_suppressed") else "not_suppressed",
            "reason": str(frame.get("_notification_suppressed") or ""),
        },
        "timing": timing,
    }
    delivery_summary = summarize_qq_delivery(result)
    result["delivery_summary"] = delivery_summary
    send_result["partial_delivery"] = delivery_summary["partial_delivery"]
    return result
