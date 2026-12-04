"""Working Agent display delivery, persisted without requiring an open view."""
from __future__ import annotations

import hashlib
import json

from .sessions import WorkbenchScope


def build_workbench_reply_sender(service):
    def send(*, delivery_context, text, deliveries, status, prior_delivery, stream_event=None):
        scope = WorkbenchScope(delivery_context["profile"], delivery_context["session"],
            delivery_context["character"], "")
        agent_id, run_id = delivery_context["_agent_id"], delivery_context["_agent_run_id"]
        event = dict(stream_event) if stream_event is not None else {"type": "final", "payload": {"speech": text}}
        kind = str(event["type"])
        epoch = delivery_context["_agent_run_epoch"]
        key = f"epoch:{epoch}:final" if kind == "final" else f"epoch:{epoch}:stream:{event['delivery_sequence']}"
        if kind == "final":
            body = str(event["payload"].get("speech") or "")
            final_status = ("stopped" if event["payload"].get("status") == "stopped" or status == "cancelled"
                            else "failed" if event["payload"].get("_transient_final_failure") or status == "failed"
                            else "completed")
            data = {"status": final_status, "text": body[:1000]}
            if final_status == 'completed' and body and event['payload'].get('_workbench_final_source'):
                data['fork_after_source_id'] = event['payload']['_workbench_final_source']
        elif kind in {"progress", "speech_segment"}:
            kind = "speech_segment"
            body = str(event.get("text") or "")
            data = {"text": body[:1000]}
        else:
            body = ""
            data = {field: event[field] for field in ("text", "has_tool_call", "tool_type", "tool_count", "reason") if field in event}
        result = service.record(scope, agent_id, run_id, key, kind, data, body)
        file_receipts = dict((prior_delivery or {}).get("file_receipts") or {})
        for artifact in deliveries:
            handle = str(artifact["handle"])
            mode = str(artifact.get("delivery_mode") or "file")
            fingerprint = hashlib.sha256(json.dumps([handle, mode]).encode()).hexdigest()
            file_key = f"file:{fingerprint}"
            # Registration metadata and terminal normalized intents differ. The
            # display identity is the exact handle/mode within this scope/run;
            # retain the first stored metadata, not a second file-only message.
            stored = service.store.agent_view_run_event(**scope.view_coordinates(agent_id),
                run_id=run_id, event_key=file_key, kind="file_ready")
            if stored is None:
                service.record(scope, agent_id, run_id, file_key, "file_ready", dict(artifact))
            file_receipts[file_key] = {"status": "stored_for_display", "handle": handle, "delivery_mode": mode}
        return {"ok": True, "status": "stored_for_display", "stream": {"cursor": result["sequence"]},
                "file_receipts": file_receipts, "seen_files": list(file_receipts)}
    return send
