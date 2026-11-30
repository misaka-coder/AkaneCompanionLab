"""Register and migrate history rendering without changing stored source ownership."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any

import config

from ...prompts.history.assistant import (
    ASSISTANT_HISTORY_PROJECTION_VERSION,
    project_assistant_history_payload,
    restore_final_history_content,
)

logger = logging.getLogger("akane.memcore")

_QUESTION_ANSWER_PREFIX = "人类对已登记问题的回答（仅表示回答，不构成额外工具授权）：\n"


def question_answer_data(text: str) -> dict | None:
    """Recognize the one structured QuestionService answer format, not user prose."""
    if not text.startswith(_QUESTION_ANSWER_PREFIX):
        return None
    try:
        data = json.loads(text[len(_QUESTION_ANSWER_PREFIX):])
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {
        "question_id", "revision", "prompt", "answer_id", "actor_id", "selected", "custom",
    }:
        return None
    if (any(not isinstance(data[name], str) for name in
            ("question_id", "prompt", "answer_id", "actor_id", "custom"))
            or not data["question_id"] or type(data["revision"]) is not int
            or not isinstance(data["selected"], list)):
        return None
    if any(not isinstance(option, dict) or set(option) != {"option_id", "label"}
           or any(not isinstance(option[name], str) for name in ("option_id", "label"))
           for option in data["selected"]):
        return None
    return data


def _question_answer_display_entry(entry):
    """Copy display fields only; raw/semantic content and source identity stay put."""
    reference = entry.trace_metadata.get("question_answer_reference")
    if not reference or entry.kind != "message.user":
        return entry
    data = question_answer_data(str(entry.payload.get("text") or ""))
    if data is None:
        return entry
    public = {key: value for key, value in data.items() if key != "answer_id"}
    public["question_id"] = reference
    payload = {**entry.payload, "text": _QUESTION_ANSWER_PREFIX + json.dumps(public, ensure_ascii=False)}
    # This is the answer's deduplication key, not useful conversation content.
    if str(payload.get("message_id") or "").startswith("question_answer:"):
        payload.pop("message_id")
    return replace(entry, payload=payload)


def register_experience_note_renderer(registry) -> None:
    def render(entry, timezone):
        data = entry.payload
        details = {key: data[key] for key in ("author", "sources", "origin_turn_id", "turn_outcome")}
        return ("[经历笔记；模型自述]\n" + data["text"] + "\n来源："
                + json.dumps(details, ensure_ascii=False, separators=(",", ":")))

    registry.register_prefix("memory.experience", renderer_id="akane.experience", version=1,
                             renderer=render, compact_renderer=render)


def register_tool_reference_renderer(registry) -> None:
    """Bind a new renderer only to future tool entries; old ledger rows stay put."""
    from memcore.projection import default_renderer_registry
    original = default_renderer_registry()

    def render_full(entry, timezone):
        return original.render_detail(replace(entry, renderer_id="canonical", renderer_version=1), timezone=timezone).text

    def render_compact(entry, timezone):
        reference = entry.trace_metadata.get("memory_ref")
        if not reference:
            return original.render_detail(replace(entry, renderer_id="canonical", renderer_version=1), timezone=timezone, detail="compact").text
        facts = {key: entry.trace_metadata[key] for key in ("memory_ref", "related_ref", "tool_name", "status", "retention_anchor") if key in entry.trace_metadata}
        facts.update(kind=entry.kind, timestamp=entry.timestamp)
        from companion_v01.paged_reading import slice_page
        preview, end, _ = slice_page(entry.semantic_text, start=0, budget_chars=500, budget_lines=3)
        facts["preview_complete"] = end == len(entry.semantic_text)
        return (json.dumps(facts, ensure_ascii=False, separators=(",", ":")) + "\npreview:\n" + preview
            + "\nexpand: open_memory(" + json.dumps({"memory_id": reference, "view": "content", "detail": "full"}, separators=(",", ":")) + ")")

    registry.register_prefix("tool", renderer_id="akane.tool_reference", version=1,
        renderer=render_full, compact_renderer=render_compact)

class MemcoreRenderersMixin:
    def run_assistant_history_projection_migration(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Explicit pre-traffic upgrade of final replies, including settled history.

        Preserve user/tool payloads from the frozen ledger. MemCore atomically
        updates projection hashes/generations and rebuilds affected settlements.
        """
        if not self.available or self._store is None or self._memcore_module is None:
            return {"ok": False, "status": "unavailable", "reason": self._reason or "memcore_not_ready"}
        from memcore.projection import ProjectionAdapter, default_renderer_registry
        from memcore.projection_migration import _settlement_plan_builder

        timezone = str(getattr(config, "MEMCORE_TIMEZONE", "") or "Asia/Shanghai")
        adapter = ProjectionAdapter(renderer_registry=default_renderer_registry(), timezone=timezone)
        count_text = getattr(self._token_counter, "count_text", None)
        reports = []
        for store, (tenant, user, domain, conversation) in self._projection_namespaces():
            namespace = self._memcore_module.Namespace(tenant_id=tenant, user_id=user,
                domain_id=domain, conversation_id=conversation)

            def build(profile, entries):
                finals = {entry.source_id: entry for entry in entries
                          if entry.kind == "message.assistant" and str(entry.turn_role) == "final"}
                turn_id = entries[0].turn_id
                messages = store.get_turn_projections(namespace=namespace, turn_id=turn_id, provider_profile=profile)
                def final_payload(message):
                    payload = dict(message.payload)
                    if len(message.source_ids) == 1:
                        raw = finals[message.source_ids[0]].payload.get("provider_output_raw")
                        payload = restore_final_history_content(payload, raw)
                    return project_assistant_history_payload(payload)

                return [self._memcore_module.ProjectionMessageInput(
                    provider_profile=profile,
                    payload=(final_payload(message)
                             if message.source_ids and all(source in finals for source in message.source_ids)
                             else dict(message.payload)),
                    source_ids=message.source_ids, projection_index=message.projection_index,
                    projection_status=message.projection_status,
                    projection_version=ASSISTANT_HISTORY_PROJECTION_VERSION,
                ) for message in messages]

            report = store.migrate_chat_projections(
                namespace=namespace, target_version=ASSISTANT_HISTORY_PROJECTION_VERSION,
                projection_builder=build, settlement_builder=_settlement_plan_builder(adapter, count_text=count_text),
                chat_kinds=("message.assistant",), dry_run=bool(dry_run))
            reports.append(report)
        failed = any(report.get("status") not in {"ok", "dry_run"}
                     or report.get("preserved_shape_mismatch") or report.get("preserved_reprojection_failed")
                     or report.get("settled_rebuild_failed_dropped") for report in reports)
        totals = {key: sum(int(report.get(key) or 0) for report in reports)
                  for key in ("scanned_projection_rows", "affected_chat_rows", "migrated",
                              "version_advanced_only", "preserved_without_raw_source",
                              "preserved_shape_mismatch", "preserved_reprojection_failed",
                              "preserved_irrecoverable_host_redaction", "settlements_affected",
                              "settled_rebuilt", "settled_rebuilt_noop", "settled_rebuilt_fallback",
                              "settled_rebuild_failed_dropped")}
        return {"ok": not failed, "status": "ok" if not failed else "partial",
                "dry_run": bool(dry_run), "namespace_count": len(reports), "totals": totals}

    def run_legacy_path_projection_migration(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Explicit pre-traffic maintenance: migrate legacy path-damage projections.

        Iterates every namespace with frozen projections in the store and runs
        the idempotent V3 migration (re-projection + settlement rebuild).  This
        must run during a release maintenance phase or before the service takes
        traffic, never on the first user request.  Returns per-namespace reports
        and aggregate counts without any payload text.
        """

        operation = "run_legacy_path_projection_migration"
        if not self.available or self._store is None or self._memcore_module is None:
            return self._status(operation, False, "unavailable", reason=self._reason or "memcore_not_ready")
        try:
            namespaces = self._projection_namespaces()
        except Exception as exc:
            return self._status(
                operation,
                False,
                "failed",
                reason=f"namespace_listing_failed:{type(exc).__name__}",
            )
        from memcore.projection import ProjectionAdapter, default_renderer_registry
        from memcore.projection_migration import migrate_legacy_path_projections

        timezone = str(getattr(config, "MEMCORE_TIMEZONE", "") or "Asia/Shanghai").strip() or "Asia/Shanghai"
        registry = default_renderer_registry()
        token_counter = self._token_counter
        count_text = getattr(token_counter, "count_text", None) if token_counter is not None else None
        totals: dict[str, int] = {}
        reports: list[dict[str, Any]] = []
        for store, (tenant_id, user_id, domain_id, conversation_id) in namespaces:
            try:
                namespace = self._memcore_module.Namespace(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    domain_id=domain_id,
                    conversation_id=conversation_id,
                )
                adapter = ProjectionAdapter(renderer_registry=registry, timezone=timezone)
                report = migrate_legacy_path_projections(
                    store=store,
                    adapter=adapter,
                    namespace=namespace,
                    dry_run=bool(dry_run),
                    count_text=count_text if callable(count_text) else None,
                )
            except Exception as exc:
                report = {"status": "failed", "reason": f"{type(exc).__name__}"}
            reports.append(
                {
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "domain_id": domain_id,
                    "conversation_id": conversation_id,
                    "report": report,
                }
            )
            for key in (
                "scanned_memcore_marker_rows",
                "scanned_host_local_path_rows",
                "scanned_host_tmpdir_rows",
                "migrated",
                "version_advanced_only",
                "preserved_irrecoverable_host_redaction",
                "preserved_without_raw_source",
                "settled_rebuilt",
                "settled_rebuilt_noop",
                "settled_rebuilt_fallback",
                "settled_rebuild_failed_dropped",
            ):
                if isinstance(report, dict):
                    totals[key] = totals.get(key, 0) + int(report.get(key) or 0)
        failed_namespaces = sum(1 for item in reports if str(item["report"].get("status") or "") == "failed")
        result = {
            **self._status(
                operation,
                failed_namespaces == 0,
                "ok" if failed_namespaces == 0 else "partial",
            ),
            "dry_run": bool(dry_run),
            "namespace_count": len(namespaces),
            "failed_namespace_count": failed_namespaces,
            "totals": totals,
            "reports": reports,
        }
        logger.info(
            "memcore legacy path projection migration done: namespaces=%s failed=%s dry_run=%s totals=%s",
            len(namespaces),
            failed_namespaces,
            bool(dry_run),
            json.dumps(totals, ensure_ascii=False, sort_keys=True),
        )
        return result



def build_assistant_history_projection_adapter(*, renderer_registry, timezone, reference_store=None, coordinates=None):
    """Host adapter for lazy provider profiles and terminal-turn settlement."""
    from memcore.projection import ProjectionAdapter, merge_projection_status, sanitize_projection_payload

    class AssistantHistoryProjectionAdapter(ProjectionAdapter):
        def format_memory_id(self, memory_id: str) -> str:
            raw_id = str(memory_id or "").strip()
            if not raw_id:
                return ""
            if reference_store is not None and coordinates is not None:
                from ...tools.protocol.memory_references import MemoryModelReferences
                return MemoryModelReferences(reference_store, coordinates=coordinates).memory_id(raw_id)
            return raw_id

        def project_memory_record(self, record, **kwargs):
            # MemCore freezes these new card bytes in its existing ledger and formats
            # semantic_id / summary_id via format_memory_id() on a display copy only.
            # Do not rebuild saved cards or alter the source_id used by that ledger.
            return super().project_memory_record(record, **kwargs)

        def context_surface_payload(self, entry, **kwargs):
            # Final replies already own a frozen provider payload. Returning None
            # makes ContextSurface use that ledger row instead of rehydrating raw
            # speech/metadata. It also preserves pre-migration frozen versions.
            if entry.kind == "message.assistant" and str(entry.turn_role) == "final":
                return None
            return super().context_surface_payload(_question_answer_display_entry(entry), **kwargs)

        def project_entries(self, entries, **kwargs):
            messages = super().project_entries([_question_answer_display_entry(entry) for entry in entries], **kwargs)
            finals = {entry.source_id for entry in entries
                      if entry.kind == "message.assistant" and str(entry.turn_role) == "final"}
            progress = {entry.source_id: entry.semantic_text for entry in entries
                        if entry.kind == "message.assistant.intermediate" and str(entry.turn_role) == "intermediate"}
            # A preface can be frozen before its tool action is appended. The
            # generic renderer then wraps it as a dated timeline record, which
            # becomes a misleading example of assistant speech. Use the same
            # original text as MemCore's adjacent preface + action projection.
            projected = []
            for message in messages:
                if len(message.source_ids) == 1 and message.source_ids[0] in progress:
                    payload = dict(message.payload)
                    text = progress[message.source_ids[0]]
                    content = payload.get("content")
                    payload["content"] = ([{**block, "text": text} if block.get("type") in {"text", "output_text"}
                                           else block for block in content] if isinstance(content, list) else text)
                    payload, status = sanitize_projection_payload(payload, provider_profile=message.provider_profile)
                    message = replace(message, payload=payload,
                                      projection_status=merge_projection_status(message.projection_status, status))
                elif message.source_ids and all(source in finals for source in message.source_ids):
                    message = replace(message, payload=project_assistant_history_payload(dict(message.payload)),
                                      projection_version=ASSISTANT_HISTORY_PROJECTION_VERSION)
                projected.append(message)
            return tuple(projected)

    return AssistantHistoryProjectionAdapter(renderer_registry=renderer_registry, timezone=timezone)

def configure_assistant_history_projection(system, *, reference_store=None, coordinates=None) -> None:
    # MemCore's request builder and compactor share an adapter. Keep that identity
    # when installing the host projection policy; raw/source rendering is unchanged.
    adapter = build_assistant_history_projection_adapter(
        renderer_registry=system.renderer_registry, timezone=system.timezone,
        reference_store=reference_store, coordinates=coordinates)
    system._projection = adapter
    system._projection_ledger.adapter = adapter
    system._compaction.projection_adapter = adapter
    system._compaction.projection_ledger.adapter = adapter
