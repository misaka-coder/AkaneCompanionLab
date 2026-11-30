"""Owner-facing memory journal DTOs; never export native evidence envelopes."""
from datetime import date
import json
import re

from .memory_scope import JournalReadError, journal_context

_NODE_TYPES = {"episodic", "semantic"}
_MATCH_SCOPES = {"full", "summary"}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _text(value, limit=None):
    return value[:limit] if isinstance(value, str) else ""


def _strings(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _int(value, default=None):
    return value if type(value) is int else default


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _page_size(value):
    if value is not None and (type(value) is not int or not 1 <= value <= 100):
        raise JournalReadError(400, "invalid_page_size")
    return 30 if value is None else value


def _memory_id(value):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise JournalReadError(400, "invalid_memory_id")
    return value


def _card(row, *, linked=False):
    item = {
        "memory_id": _text(row.get("memory_id")), "node_type": _text(row.get("node_type")),
        "title": _text(row.get("memory_title")), "hint": _text(row.get("catalog_hint")),
        "period_start_at": _text(row.get("period_start_at")), "period_end_at": _text(row.get("period_end_at")),
        "importance": row.get("importance") if type(row.get("importance")) in (int, float) else None,
        "topics": _strings(row.get("topic_terms")),
    }
    if not linked:
        preview = row.get("match_preview")
        item.update(period_start_ts=_int(row.get("period_start_ts")), period_end_ts=_int(row.get("period_end_ts")),
                    entities=_strings(row.get("entity_anchors")), source_turn_count=_int(row.get("source_turn_count"), 0),
                    has_content=row.get("has_content") is True, has_sources=row.get("has_sources") is True,
                    matched_terms=_strings(row.get("matched_terms")),
                    match_preview=_text(preview.get("text") if isinstance(preview, dict) else preview, 320),
                    mood_tags=_strings(row.get("mood_tags")))
    return item


def _coverage(result):
    coverage = _mapping(result.get("coverage"))
    return {**{key: parsed.isoformat() if (parsed := _date(coverage.get(key))) else None
               for key in ("earliest_date", "latest_date")}, "total_cards": _int(coverage.get("total_cards"))}


def _state(status):
    return {"ok": True, "status": status}


def _cursor_options(policy, cursor, operation):
    options = policy.journal_cursor_options(cursor, operation=operation)
    if not options:
        raise JournalReadError(400, "cursor_invalid")
    return options


def _safe_card_metadata(metadata, *, sanitize=None):
    from ....memcore_integration.retrieval.journal_projection import _safe_text

    sanitize = sanitize or _safe_text
    return {**metadata, **{key: sanitize(metadata.get(key)) for key in ("memory_title", "catalog_hint")},
            **{key: [sanitize(value) for value in _strings(metadata.get(key))]
               for key in ("topic_terms", "entity_anchors")}}


def _safe_catalog_cards(page, node_type, *, first_page, summary_scope=False):
    from memcore.projection.catalog import build_memory_card

    from ....memcore_integration.retrieval.journal_projection import (
        _safe_text, journal_detail_fields, journal_mood_tags, summary_search_sanitizer,
    )

    sanitize = summary_search_sanitizer() if summary_scope else _safe_text
    cards = []
    initial_detail = None
    for index, row in enumerate(page["rows"]):
        metadata = _safe_card_metadata(build_memory_card(row, timezone=page["timezone"]), sanitize=sanitize)
        hits = page["matched_terms_by_id"].get(metadata["memory_id"])
        if hits:
            metadata["matched_terms"] = [sanitize(term) for term in hits]
        moods = journal_mood_tags(row, sanitize=sanitize)
        if moods:
            metadata["mood_tags"] = moods
        if node_type == "semantic" or (first_page and index == 0):
            detail = _detail(metadata, journal_detail_fields(row, sanitize=sanitize), moods)
            if node_type == "semantic":
                metadata["detail"] = detail
            else:
                initial_detail = detail
        cards.append(metadata)
    return cards, initial_detail


def _fast_catalog(manager, coordinates, *, native, binding):
    from ....memcore_integration.retrieval.journal_catalog import read_journal_catalog

    after = None
    if native.get("cursor"):
        try:
            after = json.loads(native["cursor"])
            if (not isinstance(after, list) or len(after) != 3 or type(after[0]) is not int
                    or type(after[1]) is not int or not isinstance(after[2], str) or not after[2]):
                raise ValueError
        except ValueError:
            raise JournalReadError(400, "cursor_invalid") from None
    page = read_journal_catalog(manager, **coordinates, node_type=binding["node_type"],
                                date_from=binding["date_from"], date_to=binding["date_to"],
                                page_size=binding["page_size"], after=after, keywords=binding.get("summary_terms", ()))
    if page is None:
        return {"status": "unavailable"}
    cards, initial = _safe_catalog_cards(page, binding["node_type"], first_page=after is None,
                                         summary_scope=binding.get("match_scope") == "summary")
    next_key = page["next_key"]
    return {"status": "ok", "cards": cards, "coverage": page["coverage"],
            "matched_card_count": page["matched_card_count"], "returned_card_count": len(cards),
            "remaining_card_count": page["remaining_card_count"], "page_complete": next_key is None,
            "next_cursor": json.dumps(next_key, separators=(",", ":")) if next_key else None,
            **({"initial_detail": initial} if initial is not None else {})}


def _read(workbench, scope, agent_id, *, operation, conversation, cursor, arguments, binding):
    context = journal_context(workbench, scope, agent_id)
    master_allowed = operation == "card" or (binding and binding.get("match_scope") == "summary")
    if not (conversation == "current" or (conversation == "master" and master_allowed)
            or isinstance(conversation, str) and re.fullmatch(r"group:[0-9]{1,32}", conversation)):
        raise JournalReadError(400, "invalid_conversation")
    if agent_id and conversation != "current":
        raise JournalReadError(403, "conversation_forbidden")
    engine = workbench.engine
    policy = getattr(engine, "memory_read_policy", None)
    service = engine._build_memory_timeline_tool_service() if policy is not None else None
    if service is None:
        return _state("unavailable")
    tool = "browse_memory" if operation == "cards" else "open_memory"
    # Omit the public current alias during continuation: the inner policy may
    # resolve it to master. The signed journal binding retains the public alias.
    call = {"cursor": cursor} if cursor else {"conversation": conversation, **arguments}
    target, native, error = policy.prepare(context=context, call=call, tool=tool, journal=binding)
    if error:
        reason = error.get("reason")
        if reason in {"forbidden", "cross_conversation_disabled", "conversation_unavailable", "memory_conversation_conflict"}:
            raise JournalReadError(403, "conversation_forbidden")
        raise JournalReadError(400, "cursor_invalid" if cursor else "invalid_conversation")
    coordinates = dict(profile_user_id=target.profile_user_id, session_id=target.session_id,
                       character_pack_id=target.character_pack_id)
    if binding and binding.get("catalog") == "summary_desc_v1":
        result = _fast_catalog(service.memcore_manager, coordinates, native=native, binding=binding)
    else:
        method = service.browse_memory if operation == "cards" else service.open_memory
        result = method(**coordinates, arguments=native, **({"journal": True} if tool == "open_memory" else {}))
    reason, status = result.get("reason"), result.get("status")
    if reason in {"catalog_changed_restart_required", "source_changed_restart_required"}:
        return _state("restart_required")
    if reason in {"memory_not_found_or_out_of_scope", "entry_not_found_or_out_of_scope"}:
        raise JournalReadError(404, "memory_not_found")
    if status in {"invalid", "invalid_filter"}:
        raise JournalReadError(400, "cursor_invalid" if cursor else "invalid_memory_query")
    if status not in {"ok", "empty", "partial"}:
        return _state("unavailable")
    return {**policy.project(context=context, target=target, tool=tool, result=result, journal=binding),
            "status": "ready", "ok": True, "conversation": conversation}


def read_cards(workbench, scope, agent_id, *, conversation=None, node_type=None,
               date_from=None, date_to=None, q=None, page_size=None, cursor=None, match_scope="full"):
    limit = _page_size(page_size)
    if match_scope not in _MATCH_SCOPES:
        raise JournalReadError(400, "invalid_match_scope")
    if node_type is not None and node_type not in _NODE_TYPES:
        raise JournalReadError(400, "invalid_node_type")
    saved = None
    if cursor is not None:
        if any(value is not None for value in (date_from, date_to, q)):
            raise JournalReadError(400, "cursor_conflicts_with_filters")
        policy = getattr(workbench.engine, "memory_read_policy", None)
        if policy is None:
            return _state("unavailable")
        saved = _cursor_options(policy, cursor, "cards")
        if saved.get("match_scope", "full") != match_scope:
            raise JournalReadError(400, "cursor_invalid")
        for key, value in (("node_type", node_type), ("conversation", conversation), ("page_size", page_size)):
            if value is not None and saved.get(key) != value:
                raise JournalReadError(400, "cursor_invalid")
        conversation, node_type, limit = saved["conversation"], saved["node_type"], saved["page_size"]
    conversation = "current" if conversation is None else conversation
    node_type = "episodic" if node_type is None else node_type
    if q and len(q) > 1024:
        raise JournalReadError(400, "invalid_keywords")
    if match_scope == "summary" and q:
        from ....memcore_integration.retrieval.journal_catalog import summary_search_terms

        keywords = summary_search_terms(q)
    else:
        keywords = q.split(maxsplit=6)[:6] if q else []
    if any(len(word) > 128 for word in keywords):
        raise JournalReadError(400, "invalid_keywords")
    for value in (date_from, date_to):
        if value is not None and (_date(value) is None or value == "9999-12-31"):
            raise JournalReadError(400, "invalid_date")
    if date_from and date_to and date_from > date_to:
        raise JournalReadError(400, "invalid_date_range")
    args = {"node_types": [node_type], "page_size": limit}
    if keywords and match_scope == "full":
        args.update(keywords=keywords, keyword_match="any")
    if date_from or date_to:
        # The native legacy selector interprets a single date as that day.
        args.update(date_from=date_from or date_to, date_to=date_to or date_from)
    binding = saved if saved is not None else dict(operation="cards", conversation=conversation,
                                                   node_type=node_type, page_size=limit)
    if saved is None and (match_scope == "summary" or not keywords):
        binding.update(catalog="summary_desc_v1", date_from=date_from, date_to=date_to)
        if match_scope == "summary":
            binding.update(match_scope="summary", summary_terms=keywords)
    result = _read(workbench, scope, agent_id, operation="cards", conversation=conversation,
                   cursor=cursor, arguments=args, binding=binding)
    cards = []
    for row in result.get("cards", []):
        if _mapping(row).get("node_type") != node_type:
            continue
        dto = _card(row)
        if node_type == "semantic" and binding.get("catalog") == "summary_desc_v1" and "detail" in row:
            dto["detail"] = row["detail"]
        cards.append(dto)
    return {**_state(result["status"]), "conversation": conversation, "source_label": _text(result.get("source_label")),
            "node_type": node_type, "coverage": _coverage(result), "cards": cards,
            **{key: _int(result.get(key), 0) for key in ("matched_card_count", "returned_card_count", "remaining_card_count")},
            "page_complete": not result.get("next_cursor") and result.get("page_complete", True),
            "next_cursor": result.get("next_cursor") or None,
            **({"initial_detail": result["initial_detail"]} if "initial_detail" in result else {})}


def read_card(workbench, scope, agent_id, *, conversation="current", memory_id):
    result = _read(workbench, scope, agent_id, operation="card", conversation=conversation, cursor=None,
                   arguments={"memory_id": _memory_id(memory_id), "view": "content"}, binding=None)
    if result["status"] != "ready":
        return {**_state(result["status"]), "conversation": conversation, "card": None}
    data = _mapping(result.get("result"))
    metadata = _mapping(data.get("card"))
    kind = metadata.get("node_type")
    if kind not in _NODE_TYPES or metadata.get("memory_id") != memory_id:
        raise JournalReadError(404, "memory_not_found")
    card = _detail(_safe_card_metadata(metadata), _mapping(result.get("journal_detail")),
                   _strings(result.get("journal_mood_tags")))
    return {**_state("ready"), "conversation": conversation, "card": card}


def _detail(metadata, data, mood_tags):
    card = _card(metadata)
    for key in ("hint", "has_content", "source_turn_count", "match_preview", "matched_terms"):
        card.pop(key)
    card.update(period_label=_text(data.get("period_label")), event_type=_text(data.get("event_type")),
                mood_tags=mood_tags,
                summary=_text(data.get("diary_summary" if metadata["node_type"] == "episodic" else "semantic_summary")))
    for key in ("key_events", "core_facts", "stable_facts", "recurring_topics", "important_people", "open_loops"):
        card[key] = _strings(data.get(key))
    return card


def read_sources(workbench, scope, agent_id, *, conversation="current", memory_id, page_size=None, cursor=None):
    memory_id = _memory_id(memory_id)
    limit = _page_size(page_size)
    if cursor is not None:
        policy = getattr(workbench.engine, "memory_read_policy", None)
        if policy is None:
            return _state("unavailable")
        saved = _cursor_options(policy, cursor, "sources")
        if page_size is None:
            limit = saved["page_size"]
    binding = dict(operation="sources", conversation=conversation, memory_id=memory_id, page_size=limit)
    result = _read(workbench, scope, agent_id, operation="sources", conversation=conversation, cursor=cursor,
                   arguments={"memory_id": memory_id, "view": "sources", "projection": "conversation", "page_size": limit},
                   binding=binding)
    data = _mapping(result.get("result"))
    page = {**_state(result["status"]), "page_complete": data.get("page_complete", True),
            "next_cursor": result.get("next_cursor") or None}
    if result["status"] != "ready":
        return {**page, "kind": "dialogue", "items": []}
    if result.get("memory_id") != memory_id or result.get("node_type") not in _NODE_TYPES:
        raise JournalReadError(404, "memory_not_found")
    if result["node_type"] == "semantic":
        return {**page, "kind": "linked_cards", "cards": [_card(row, linked=True) for row in data.get("sources", [])
                                                            if _mapping(row).get("node_type") == "episodic"]}
    dialogues = _mapping(result.get("journal_dialogues"))
    items = []
    for row in result.get("journal_dialogue_rows", []):
        sid, role = row.get("source_id"), row.get("role")
        if sid not in dialogues or role not in {"user", "assistant"}:
            continue
        items.append({"source_id": sid, "role": role,
                      "speaker": _text(row.get("actor_display_name")) or ("我" if role == "user" else "她"),
                      "time_label": " ".join(filter(None, (_text(row.get("date_label")), _text(row.get("time_of_day"))))),
                      "timestamp": _int(row.get("timestamp")), "text": dialogues[sid]})
    return {**page, "kind": "dialogue", "items": items}
