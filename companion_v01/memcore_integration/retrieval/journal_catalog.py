"""Read only saved summary cards in an already authorized MemCore scope."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone as utc
from functools import lru_cache
import json
import logging
import sqlite3
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


logger = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=utc.utc)
_START = "COALESCE(NULLIF(period_start_ts, 0), timestamp)"
_END = "COALESCE(NULLIF(period_end_ts, 0), timestamp)"
_SCOPE = ("tenant_id = ? AND user_id = ? AND domain_id = ? AND conversation_id = ? "
          "AND retrieval_visibility = 'default'")
_LAYOUT = {
    "episodic": ("summaries", "summary_id", _END, _START, " AND kind = 'memory.episode_summary'"),
    "semantic": ("semantic_summaries", "semantic_id", "last_reinforced_ts", "timestamp", ""),
}
_SEARCH_COLUMNS = {
    "episodic": ("diary_summary", "period_label", "event_type", "key_events_json", "core_facts_json"),
    "semantic": ("semantic_summary", "stable_facts_json", "recurring_topics_json", "important_people_json", "open_loops_json"),
}


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def summary_search_terms(query: str) -> list[str]:
    """Keep the first spelling of up to six distinct normalized words."""
    unique: dict[str, str] = {}
    for word in unicodedata.normalize("NFKC", query).split():
        unique.setdefault(word.casefold(), word)
        if len(unique) == 6:
            break
    return list(unique.values())


def _decode_json(value):
    try:
        return json.loads(value or "null")
    except (TypeError, ValueError):
        return None


def _summary_fields(row, columns, decode_json):
    for column in columns:
        value = row[column]
        if column.endswith("_json"):
            values = decode_json(value)
            if column == "memory_metadata_json":
                if isinstance(values, dict):
                    for key in ("topic_terms", "entity_anchors", "mood_tags"):
                        items = values.get(key)
                        if isinstance(items, list):
                            yield from (item for item in items if isinstance(item, str))
            elif isinstance(values, list):
                yield from (item for item in values if isinstance(item, str))
        elif isinstance(value, str):
            yield value


def _search_summary_page(conn, *, table, id_column, sort_first, sort_second, node_type,
                         filtered, query_params, after, page_size, keywords):
    from .journal_projection import summary_search_sanitizer

    # Only narrow, whitelisted summary columns are scanned. Read full DTO rows
    # for the requested page only, within the same read snapshot.
    columns = ("memory_title", "catalog_hint", "topic_headings_json", "semantic_tags_json", "memory_metadata_json",
               *_SEARCH_COLUMNS[node_type])
    search_rows = conn.execute(
        f"SELECT {id_column}, {sort_first} AS sort_first, {sort_second} AS sort_second, {', '.join(columns)} "
        f"FROM {table} WHERE {filtered} ORDER BY sort_first DESC, sort_second DESC, {id_column} DESC",
        query_params,
    )
    selected = {}
    matched = left = 0
    query_words = [(term, term.casefold()) for term in keywords]
    normalize = lru_cache(maxsize=128)(_normalized)
    decode_json = lru_cache(maxsize=128)(_decode_json)
    sanitize = lru_cache(maxsize=128)(summary_search_sanitizer())
    for row in search_rows:
        values = list(_summary_fields(row, columns, decode_json))
        # Query words contain no whitespace, so joining fields with a space
        # cannot create a match that crosses a field boundary.
        text = " ".join(map(normalize, values))
        candidates = [(term, key) for term, key in query_words if key in text]
        if not candidates:
            continue
        # Do not expose matches against portions the Journal redacts.
        safe = " ".join(normalize(sanitize(value)) for value in values)
        found = [term for term, key in candidates if key in safe]
        if not found:
            continue
        matched += 1
        identity = row[id_column]
        if after is not None and (row["sort_first"], row["sort_second"], identity) >= after:
            continue
        left += 1
        if len(selected) < page_size:
            selected[identity] = found
    if not selected:
        return [], matched, left, selected
    markers = ", ".join("?" for _ in selected)
    batch = conn.execute(f"SELECT * FROM {table} WHERE {filtered} AND {id_column} IN ({markers})",
                         (*query_params, *selected)).fetchall()
    by_id = {row[id_column]: row for row in batch}
    return [by_id[identity] for identity in selected], matched, left, selected


def _day_start(day: date, zone: ZoneInfo) -> int:
    return int((datetime.combine(day, time(), tzinfo=zone) - _EPOCH).total_seconds())


def _local_date(timestamp: int | None, zone: ZoneInfo) -> str | None:
    if timestamp is None:
        return None
    return (_EPOCH + timedelta(seconds=timestamp)).astimezone(zone).date().isoformat()


def read_journal_catalog(manager, *, profile_user_id, session_id, character_pack_id,
                         node_type, date_from, date_to, page_size, after, keywords=()):
    """Page a scoped catalog snapshot without reading raw entries or materializing all cards.

    Dates are inclusive local calendar dates, optional at either end. The caller
    owns authorization and cursor signing; cursor values never enter SQL text.
    Empty coverage dates are represented as ``None``.
    """
    if node_type not in _LAYOUT or type(page_size) is not int or not 1 <= page_size <= 200:
        raise ValueError("invalid_journal_catalog_selector")
    if after is not None and not (isinstance(after, (list, tuple)) and len(after) == 3
            and type(after[0]) is int and type(after[1]) is int and isinstance(after[2], str) and after[2]):
        raise ValueError("invalid_journal_catalog_key")
    first = date.fromisoformat(date_from) if date_from else None
    last = date.fromisoformat(date_to) if date_to else None
    if first is not None and last is not None and first > last:
        raise ValueError("invalid_journal_catalog_date_range")
    if not manager or not manager.enabled or not manager.available:
        return None
    try:
        from memcore.store.records import _row_to_record
        from memcore.store.sqlite_store import SQLiteMemoryStore
    except ImportError:
        return None

    table, id_column, sort_first, sort_second, kind = _LAYOUT[node_type]
    scope_clause = _SCOPE + kind
    try:
        system = manager._get_system(profile_user_id=profile_user_id, session_id=session_id,
                                     character_pack_id=character_pack_id, warm_index=False)
        store = system.store
        if not isinstance(store, SQLiteMemoryStore):
            return None
        zone = ZoneInfo(system.timezone)
        ns = system.namespace
        scope_params = (ns.tenant_id or "", ns.user_id, ns.domain_id or "", ns.conversation_id or "")
        date_clause, dates = "", []
        if first is not None and first > date.min:
            date_clause += f" AND {_END} >= ?"
            dates.append(_day_start(first, zone))
        if last is not None and last < date.max:
            date_clause += f" AND {_START} < ?"
            dates.append(_day_start(last + timedelta(days=1), zone))
        filtered = scope_clause + date_clause
        query_params = (*scope_params, *dates)
        cursor_clause = f" AND ({sort_first}, {sort_second}, {id_column}) < (?, ?, ?)" if after else ""
        page_where = filtered + cursor_clause
        page_params = (*query_params, *(after or ()))

        # Keep totals and the page on one SQLite snapshot even when a second
        # connection writes; savepoint nests harmlessly under an existing owner.
        with store._lock:
            conn = store._conn
            conn.execute("SAVEPOINT journal_catalog_read")
            try:
                lo, hi, total = conn.execute(
                    f"SELECT MIN({_START}), MAX({_END}), COUNT(*) FROM {table} WHERE {scope_clause}",
                    scope_params,
                ).fetchone()
                if keywords:
                    page, matched, left, hits = _search_summary_page(
                        conn, table=table, id_column=id_column, sort_first=sort_first, sort_second=sort_second,
                        node_type=node_type, filtered=filtered, query_params=query_params,
                        after=tuple(after) if after else None, page_size=page_size, keywords=keywords,
                    )
                else:
                    hits = {}
                    matched = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {filtered}", query_params).fetchone()[0] if dates else total
                    left = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {page_where}", page_params).fetchone()[0] if after else matched
                    page = conn.execute(
                        f"SELECT * FROM {table} WHERE {page_where} "
                        f"ORDER BY {sort_first} DESC, {sort_second} DESC, {id_column} DESC LIMIT ?",
                        (*page_params, page_size),
                    ).fetchall()
            finally:
                conn.execute("RELEASE SAVEPOINT journal_catalog_read")
        coverage = {"earliest_date": _local_date(lo, zone), "latest_date": _local_date(hi, zone), "total_cards": total}
    except (sqlite3.Error, ZoneInfoNotFoundError, OSError, OverflowError, RuntimeError) as exc:
        logger.warning("journal catalog unavailable: %s", type(exc).__name__)
        return None

    remaining = max(0, left - len(page))
    next_key = None
    if page and remaining:
        row = page[-1]
        next_key = ([(row["period_end_ts"] or row["timestamp"]), (row["period_start_ts"] or row["timestamp"])]
                    if node_type == "episodic" else [row["last_reinforced_ts"], row["timestamp"]]) + [row[id_column]]
    return {"rows": [_row_to_record(row, table) for row in page], "coverage": coverage,
            "timezone": system.timezone, "matched_card_count": matched,
            "remaining_card_count": remaining, "next_key": next_key, "matched_terms_by_id": hits}
