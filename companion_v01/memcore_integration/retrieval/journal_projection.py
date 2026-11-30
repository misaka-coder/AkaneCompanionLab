"""Host-only projection for the workbench journal, from authorized native records."""
from __future__ import annotations

from collections.abc import Mapping
import re

import config

from ...credential_redaction import configured_evidence_secrets, redact_evidence_credentials
from .evidence import MemoryEvidenceCapture


def _safe_text(value: object, *, known_secrets: tuple[str, ...] | None = None) -> str:
    # Use the same structured-value sanitizer as MemCore's timeline, but never
    # feed its rendered text (which appends state) back into the journal.
    from memcore.projection.sanitizing import sanitize_timeline_value

    if not isinstance(value, str):
        return ""
    text, _ = sanitize_timeline_value(value)
    if not isinstance(text, str):
        return ""
    text = redact_evidence_credentials(text, configured_values=vars(config), known_secrets=known_secrets)
    return re.sub(r"(?i)(\bbearer\s+)[a-z0-9._~+/=-]+", r"\1[redacted]", text)


_SUMMARY_REDACTION_CANDIDATE = re.compile(r"(?i)(?:bearer|sk-|eyj|^data:|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f])")


def summary_search_sanitizer():
    """Reuse live credential values within one summary read, not across requests."""
    secrets = configured_evidence_secrets(vars(config))

    def sanitize(value):
        # The timeline sanitizer's string-only rules (including data URI and
        # control characters) and the Journal's Bearer rules all have a prefix
        # or character here. Only those or known literal secrets need masking.
        if isinstance(value, str) and not _SUMMARY_REDACTION_CANDIDATE.search(value) and not any(
                secret in value for secret in secrets):
            return value
        return _safe_text(value, known_secrets=secrets)

    return sanitize


def _mood_tags(evidence: MemoryEvidenceCapture, selected: Mapping) -> list[str]:
    memory_id = selected.get("memory_id")
    if not isinstance(memory_id, str) or not memory_id:
        return []
    system = evidence.system
    record = system.store.get_retrieval_record(namespace=system.namespace, source_id=memory_id,
                                                cross_conversation=False)
    if not record:
        return []
    return journal_mood_tags(record)


def journal_mood_tags(record: Mapping, *, sanitize=_safe_text) -> list[str]:
    metadata = record.get("memory_metadata")
    values = metadata.get("mood_tags") if isinstance(metadata, Mapping) else None
    if not isinstance(values, (list, tuple)):
        return []
    return list(dict.fromkeys(text for value in values if (text := sanitize(value).strip())))


_DIALOGUE_ROLES = {
    "message.user": ("user", {"", "stimulus"}),
    "message.user.voice": ("user", {"", "stimulus"}),
    "message.assistant": ("assistant", {"", "final"}),
    "message.assistant.voice": ("assistant", {"", "final"}),
}


def _is_dialogue(kind: str, origin: str, role: str, turn_role: str) -> bool:
    rules = _DIALOGUE_ROLES.get(kind)
    return rules is not None and origin == role == rules[0] and turn_role in rules[1]


def _dialogues(evidence: MemoryEvidenceCapture, payload: Mapping) -> dict[str, str]:
    system = evidence.system
    rows = {row["source_id"]: row for unit in payload.get("source_units", []) for row in unit["entries"]
            if row.get("entry_type") == "raw" and row.get("source_id")
            and row.get("conversation_id") == system.namespace.conversation_id
            and _is_dialogue(row.get("kind"), row.get("origin"), row.get("role"), row.get("turn_role"))}
    if not rows:
        return {}
    # Look up only IDs admitted to this page; never accept a client-supplied
    # list, widen scope, or supplement selection from sibling entries.
    entries = system.store.get_entries_by_source_ids(namespace=system.namespace, source_ids=tuple(rows),
                                                     cross_conversation=False)
    dialogues = {}
    for entry in entries:
        row = rows.get(entry.source_id)
        if row is None or not _is_dialogue(entry.kind, entry.origin.value, entry.compatibility_role,
                                          entry.turn_role.value if entry.turn_role else ""):
            continue
        if entry.kind == row["kind"] and entry.seq_no == row["seq_no"]:
            text = _safe_text(entry.semantic_text)
            if text.strip():
                dialogues[entry.source_id] = text
    return dialogues


def journal_detail_fields(payload: Mapping, *, sanitize=_safe_text) -> dict:
    fields = ("diary_summary", "semantic_summary", "key_events", "core_facts", "period_label", "event_type",
              "stable_facts", "recurring_topics", "important_people", "open_loops")
    detail = {}
    for key in fields:
        value = payload.get(key)
        if isinstance(value, str):
            detail[key] = sanitize(value)
        elif isinstance(value, list):
            detail[key] = [sanitize(item) for item in value if isinstance(item, str)]
    return detail


def project_journal(evidence: MemoryEvidenceCapture) -> dict:
    """Enrich one successful journal open; do not export its evidence sidecar."""
    selected = evidence.result or {}
    payload = selected.get("result")
    if (selected.get("status") not in {"ok", "partial"} or selected.get("cross_conversation")
            or not isinstance(payload, Mapping)):
        return {}
    if selected.get("view") == "content" and selected.get("node_type") in {"episodic", "semantic"}:
        return {"journal_mood_tags": _mood_tags(evidence, selected), "journal_detail": journal_detail_fields(payload)}
    if selected.get("view") == "sources" and selected.get("node_type") == "episodic":
        text_by_id = _dialogues(evidence, payload)
        return {"journal_dialogues": text_by_id, "journal_dialogue_rows": [
            {key: row[key] for key in ("source_id", "role", "actor_display_name", "date_label", "time_of_day", "timestamp")
             if key in row}
            for unit in payload.get("source_units", []) for row in unit["entries"]
            if row.get("source_id") in text_by_id
        ]}
    return {}
