"""Read-only verification of terminal request replays, not a second ledger."""

from __future__ import annotations

from typing import Any


def verified_terminal_projection_replay(
    *,
    system: Any,
    turn_id: str,
    provider_profile: str,
    turn_messages: list[Any],
    history_messages: list[dict[str, Any]],
    history_message_indexes: list[int] | None,
) -> str:
    """Return the terminal status only for an exact, source-owned replay.

    Completing/aborting a turn does not request-freeze its final or unobserved
    suffix. Replaying that already persisted surface must not promote those
    projections to REQUEST_FROZEN. A terminal replay touching a published
    tool-card batch must match the whole batch or fail before the write path,
    where individual valid overlay slots could otherwise create an audit.
    """
    read_turn = getattr(system, "get_turn", None)
    store = getattr(system, "store", None)
    read_projections = getattr(store, "get_turn_projections", None)
    if not callable(read_turn) or not callable(read_projections) or not turn_messages:
        return ""
    handle = read_turn(turn_id)
    status = str(getattr(handle, "status", ""))
    if status not in {"closed", "aborted"}:
        return ""

    # Keep imports lazy: legacy installations must not require MemCore.
    from memcore.errors import SchemaError
    from memcore.projection import (
        ProjectionStatus,
        canonical_json_bytes,
        merge_projection_status,
        sanitize_projection_payload,
        stable_projection_hash,
    )
    from memcore.projection.contracts import TOOL_CARDS_POLICY
    from memcore.projection.settlement import load_settled_projection
    from memcore.projection.working import apply_working_segments

    working_slots: dict[tuple[int, tuple[str, ...], str], bool] = {}
    tool_card_batches: list[dict[str, Any]] = []
    read_working = getattr(store, "get_working_segments", None)
    if callable(read_working):
        try:
            segments = read_working(namespace=system.namespace, provider_profile=provider_profile)
        except (AttributeError, NotImplementedError):
            segments = []
        for segment in segments:
            if str(segment.get("turn_id") or "") != turn_id:
                continue
            if segment["policy"] == TOOL_CARDS_POLICY:
                batch_sources = set(segment["source_ids"])
                replayed_slots = [
                    (message.projection_index, tuple(message.source_ids))
                    for message in turn_messages
                    if not batch_sources.isdisjoint(message.source_ids)
                ]
                if replayed_slots:
                    # Even unchanged call/result slots belong to this batch.
                    published_slots = [
                        (item["projection_index"], tuple(item["source_ids"])) for item in segment["messages"]
                    ]
                    if replayed_slots != published_slots:
                        raise SchemaError("projection_immutable_conflict")
                    tool_card_batches.append(segment)
                continue
            for seg_index, seg_msg in enumerate(list(segment.get("messages") or [])):
                if not isinstance(seg_msg, dict):
                    continue
                seg_source_ids = tuple(str(sid) for sid in (seg_msg.get("source_ids") or ()) if str(sid))
                seg_payload, _ = sanitize_projection_payload(
                    dict(seg_msg.get("payload") or {}),
                    provider_profile=provider_profile,
                )
                working_slots[(seg_index, seg_source_ids, stable_projection_hash(seg_payload))] = True

    def mismatch(reason: str = "projection_immutable_conflict") -> str:
        if tool_card_batches:
            raise SchemaError(reason)
        return ""

    saved = read_projections(namespace=system.namespace, turn_id=turn_id, provider_profile=provider_profile)
    try:
        settled = load_settled_projection(
            store,
            namespace=system.namespace,
            turn_id=turn_id,
            provider_profile=provider_profile,
        )
    except Exception:
        return mismatch()
    authoritative = settled if settled is not None else saved
    if tool_card_batches:
        # The projection reader uses the same complete-batch preimage check;
        # retain each row's real index, source group and projection version.
        authoritative = apply_working_segments(list(authoritative), tool_card_batches)
    by_index = {item.projection_index: item for item in authoritative}
    for batch in tool_card_batches:
        for slot in batch["messages"]:
            expected = by_index.get(slot["projection_index"])
            safe, _ = sanitize_projection_payload(slot["payload"], provider_profile=provider_profile)
            # If the overlay could not be applied, do not verify against its raw preimage.
            if (expected is None or expected.source_ids != tuple(slot["source_ids"])
                    or expected.payload_hash != stable_projection_hash(safe)):
                return mismatch()

    indexes = (list(history_message_indexes) if history_message_indexes is not None
               else list(range(len(history_messages) - len(turn_messages), len(history_messages))))
    if (len(indexes) != len(turn_messages) or len(set(indexes)) != len(indexes)
            or indexes != sorted(indexes) or any(index < 0 or index >= len(history_messages) for index in indexes)):
        return mismatch("projection_actual_history_indexes_invalid")

    seen = set()
    seen_working: set[tuple[int, tuple[str, ...], str]] = set()
    for ordinal, (message, request_index) in enumerate(zip(turn_messages, indexes)):
        index = message.projection_index if message.projection_index >= 0 else ordinal
        actual, _ = sanitize_projection_payload(history_messages[request_index], provider_profile=provider_profile)
        declared = canonical_json_bytes(message.payload)
        if canonical_json_bytes(actual) != declared:
            return mismatch("projection_actual_history_mismatch")
        if working_slots and message.projection_status == ProjectionStatus.SETTLED:
            slot_key = (index, tuple(message.source_ids), stable_projection_hash(message.payload))
            if slot_key in working_slots and slot_key not in seen_working:
                seen_working.add(slot_key)
                continue
        existing = by_index.get(index)
        if existing is None or index in seen:
            return mismatch()
        seen.add(index)
        if (tuple(message.source_ids) != tuple(existing.source_ids)
                or message.projection_version != existing.projection_version):
            return mismatch()
        # An observer created before the first freeze may retain the earlier
        # rendering status. Only the existing request-frozen status can absorb
        # that stale metadata; never absorb a changed final/settled status.
        if message.projection_status != existing.projection_status and (
            existing.projection_status != ProjectionStatus.REQUEST_FROZEN
            or merge_projection_status(ProjectionStatus.REQUEST_FROZEN, message.projection_status)
                != existing.projection_status
        ):
            return mismatch()
        if canonical_json_bytes(existing.payload) != declared:
            return mismatch()
    return status
