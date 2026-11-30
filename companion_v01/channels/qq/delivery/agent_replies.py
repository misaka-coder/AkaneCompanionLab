"""Adapt working Agent events and final output to shared QQ delivery."""
from __future__ import annotations

from typing import Any

import config
from .stream import QQTextReplyStream, _filter_unsent_reply_messages
from .outcomes import retryable_send, successful_send_count
from .material_projection import send_qq_files_with_projection, project_qq_file_receipts


def _receipt(result):
    data = result.get("data") or {}
    return {"ok": bool(result.get("ok")), "reason": str(result.get("reason") or ""),
            "status": str(result.get("status") or ("sent" if result.get("ok") else "failed")),
            "message_id": str(result.get("message_id") or data.get("message_id") or "")}


def build_qq_agent_reply_sender(*, engine: Any, qq_gateway: Any, config_module: Any = config):
    """Text and explicit handoffs share their normal scoped transport, with receipts."""
    def send(*, delivery_context: dict[str, Any], text: str, deliveries=None, status="", prior_delivery=None,
             stream_event=None):
        context = qq_gateway.context_from_delivery_context(dict(delivery_context or {}))
        if context is None:
            return {"ok": False, "status": "failed", "reason": "agent_reply_context_unavailable"}
        previous = dict(prior_delivery or {})
        stream = QQTextReplyStream(qq_gateway=qq_gateway, context=context,
            config_module=config_module, state=previous.get("stream"))
        old_epoch = stream.execution_epoch
        epoch = ((stream_event or {}).get("execution_epoch")
                 or delivery_context.get("_agent_execution_epoch") or 1)
        accepted = stream.select_execution_epoch(epoch)
        if accepted and stream.execution_epoch > old_epoch:
            # Keep all old receipts, but do not reuse their positional indexes
            # for different final text authored by the recovered execution.
            stream.text_receipt_start = len(previous.get("text_receipts") or [])
        stream_results_before = len(stream.results)
        if stream_event is not None and accepted:
            accepted = stream.consume({**stream_event, "execution_epoch": epoch})
        messages = []
        if stream_event is None and accepted:
            messages = stream.remaining(qq_gateway.render_reply_messages({"speech": text}))
        text_receipts = list(previous.get("text_receipts") or [])
        start = stream.text_receipt_start
        historical = text_receipts[:start]
        if any(not retryable_send(part) and not part.get("ok") and "text" not in part for part in historical):
            messages = []  # A legacy uncertain body cannot safely be guessed.
        else:
            messages = _filter_unsent_reply_messages(messages, [part["text"] for part in historical
                if "text" in part and not retryable_send(part)])
        text_receipts.extend({"ok": False} for _ in range(max(0, start+len(messages)-len(text_receipts))))
        pending = [i for i in range(len(messages)) if retryable_send(text_receipts[start+i])]
        if pending:
            result = qq_gateway.send_replies(context, [messages[i] for i in pending])
            for index, part in zip(pending, result["results"]):
                text_receipts[start+index] = {**_receipt(part), "text": messages[index]}
        file_receipts = dict(previous.get("file_receipts") or {})
        for item in list(deliveries or []) if accepted else []:
            handle = str(item["handle"])
            prior_file = file_receipts.get(handle, {})
            mode = str(item.get("delivery_mode") or "file")
            if prior_file.get("results") and (not prior_file.get("delivery_mode")
                    or any(not part.get("source_id") for part in prior_file["results"])):
                # Pre-fix receipts discarded identity and audio leaves. A failed
                # aggregate cannot prove that none of its constituents sent.
                file_receipts[handle] = {**prior_file, "ok": False, "status": "unknown",
                    "reason": "legacy_file_receipt_unresolved"}
                continue
            if (prior_file.get("ok") and prior_file.get("delivery_mode") == mode
                    or not prior_file.get("results") and not retryable_send(prior_file)):
                continue
            prepared = engine._get_generated_file_service().send_file(
                profile_user_id=context.profile_user_id, session_id=context.session_id, target=handle)
            if not prepared.get("ok"):
                # Losing access for a retry does not undo an earlier ACK or
                # turn an uncertain transport attempt into a known failure.
                file_receipts[handle] = {**prior_file, "ok": False,
                    "reason": str(prepared.get("reason") or "managed_artifact_unavailable")}
                continue
            events = [{"type": "file_ready", "send_to_user": True, "file": file_ref,
                       "delivery_mode": str(item.get("delivery_mode") or "file")} for file_ref in prepared["files"]]
            result = send_qq_files_with_projection(engine=engine, qq_gateway=qq_gateway, context=context, events=events,
                **({"prior_results": prior_file["results"]} if prior_file.get("results") else {}))
            file_receipts[handle] = {"ok": bool(result.get("ok")),
                "delivery_mode": mode,
                "status": str(result.get("status") or ("sent" if result.get("ok") else "failed")),
                "reason": str(result.get("reason") or ""),
                "results": [dict(part) for part in result.get("results", [])]}
            if result.get("material_projection_errors"):
                file_receipts[handle]["material_projection_errors"] = result["material_projection_errors"]
        # Receipt replay also repairs a failed display write, without turning
        # historical success/unknown into permission to send again.
        repair_material_projection(delivery_context=delivery_context, prior_delivery={"file_receipts": file_receipts})
        # Uncertain stream attempts remain unresolved across state-only events
        # and final settlement; suppressing their body is not delivery success.
        event_results = [part for index, part in enumerate(stream.results)
            if index >= stream_results_before or (not part.get("ok") and not retryable_send(part))]
        text_ok = (all(part.get("ok") for part in text_receipts)
                   and all(part.get("ok") for part in event_results))
        files_ok = all(part.get("ok") for part in file_receipts.values())
        ok = text_ok and files_ok
        sent_any = bool(stream.streamed) or any(successful_send_count(part) for part in [*text_receipts, *file_receipts.values()])
        if not ok:
            uncertain = any(not part.get("ok") and not retryable_send(part)
                for part in [*event_results, *text_receipts, *file_receipts.values()])
            delivery_status = "partial" if sent_any else "unknown" if uncertain else "failed"
        elif sent_any:
            delivery_status = "sent"
        else:
            delivery_status = "recorded" if stream_event is not None else "not_requested"
        failures = [part for part in [*event_results, *text_receipts, *file_receipts.values()] if not part.get("ok")]
        reason = str(failures[0].get("reason") or "agent_reply_delivery_failed") if failures else ""
        return {"ok": ok, "status": delivery_status,
                "reason": reason, "run_status": status,
                "text_receipts": text_receipts, "file_receipts": file_receipts, "stream": stream.snapshot()}
    def repair_material_projection(*, delivery_context, prior_delivery):
        context = qq_gateway.context_from_delivery_context(dict(delivery_context or {}))
        if context is None:
            return ["material_projection_context_unavailable"]
        return project_qq_file_receipts(engine=engine, context=context, results=[part
            for receipt in (prior_delivery.get("file_receipts") or {}).values()
            for part in receipt.get("results") or []])

    # Optional projection-only channel port. Completion recovery may call it
    # after a successful durable send, but never calls send again to repair UI.
    send.repair_material_projection = repair_material_projection
    return send


__all__ = ["build_qq_agent_reply_sender"]
