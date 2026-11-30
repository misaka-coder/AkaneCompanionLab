"""Seed a pre-upgrade settled projection in a real, test-owned SQLite store."""

from __future__ import annotations

from memcore import ChatContextSnapshot, MemorySystem, SQLiteMemoryStore, TurnRole, TurnStatus
from memcore.projection.settlement import SETTLED_PROJECTION_SCHEMA_VERSION
from memcore.projection.status import normalize_provider_profile
from memcore.projection_migration import _settlement_plan_builder
from memcore.timeline.models import TurnProjectionSettlement


def capture_test_chat_snapshot(
    system: MemorySystem, *, provider_profile: str = "openai_chat", input_tokens: int | None = None,
) -> ChatContextSnapshot:
    """Pair a real ordered projection with optionally simulated SDK input usage.

    For independent maintenance tests only. This does not send a main request or
    exercise the host observer; it stands in for inputs the provider already saw.
    """
    profile = normalize_provider_profile(provider_profile)
    projection = system.build_context_projection(provider_profile=profile)
    snapshot = ChatContextSnapshot(
        provider_profile=profile,
        messages=projection.payloads,
        message_source_ids=tuple(item.source_ids for item in projection.messages),
        transport=object(),
        projection_generations=(projection.compaction_generation, projection.projection_generation),
    )
    system.capture_chat_context(snapshot)
    if input_tokens is not None:
        assert system.report_chat_input_usage(snapshot, input_tokens)
    return snapshot


def seed_historical_settlement(
    system: MemorySystem, *, turn_id: str, provider_profile: str = "openai_chat",
    policy: str = "compact_after_terminal",
) -> None:
    """Seed an old receipt from the source/ledger of an already closed test turn.

    Use the planner retained for explicit legacy imports, not the retired
    terminal hook or the current compaction scheduler. The caller owns the
    temporary database and remains responsible for testing what final does.
    """

    store, namespace = system.store, system.namespace
    assert isinstance(store, SQLiteMemoryStore)
    turn = system.get_turn(turn_id)
    assert turn is not None and turn.status is TurnStatus.CLOSED, turn
    entries = system.get_turn_entries(turn_id)
    terminal, = (entry for entry in entries if entry.turn_role is TurnRole.FINAL)
    profile = normalize_provider_profile(provider_profile)
    assert policy in {"compact_after_terminal", "compact_arguments_after_terminal"}
    assert store.get_turn_projection_settlement(
        namespace=namespace, turn_id=turn_id, provider_profile=profile,
    ) is None

    system.build_context_projection(provider_profile=profile)
    full = store.get_turn_projections(namespace=namespace, turn_id=turn_id, provider_profile=profile)
    plan = _settlement_plan_builder(
        system._projection,
        count_text=system.token_counter.count_text if system.token_counter is not None else None,
    )(
        namespace, turn_id, profile, entries, full, policy=policy,
        min_inline_bytes=turn.operation_settlement_min_utf8_bytes,
        required_savings_ratio=turn.operation_settlement_min_saved_ratio,
        argument_min_utf8_bytes=turn.operation_argument_min_utf8_bytes,
        argument_preview_chars=turn.operation_argument_preview_chars,
    )
    assert plan is not None and plan.settlement_status == "settled", plan

    # This is fixture data, not a persisted setting for subsequently opened turns.
    db = store._db
    with db._lock, db._conn:
        updated = db._conn.execute(
            """UPDATE turns SET operation_projection_policy = ?
               WHERE turn_id = ? AND tenant_id = ? AND user_id = ? AND domain_id = ? AND conversation_id = ?
                 AND status = 'closed' AND operation_projection_policy = 'full_until_raw_compaction'""",
            (policy, turn_id, namespace.tenant_id, namespace.user_id, namespace.domain_id, namespace.conversation_id),
        )
        assert updated.rowcount == 1
    receipt = TurnProjectionSettlement(
        turn_id=turn_id,
        policy=policy,
        settlement_status=plan.settlement_status,
        settlement_schema_version=SETTLED_PROJECTION_SCHEMA_VERSION,
        provider_profile=profile,
        terminal_source_id=terminal.source_id,
        full_projection_hash=plan.full_projection_hash,
        settled_projection_hash=plan.settled_projection_hash,
        first_changed_projection_index=plan.first_changed_projection_index,
        full_projected_tokens=plan.full_projected_tokens,
        settled_projected_tokens=plan.settled_projected_tokens,
        token_count_quality=plan.token_count_quality,
        settled_at=terminal.timestamp,
        settlement_min_utf8_bytes=turn.operation_settlement_min_utf8_bytes,
        settlement_min_saved_ratio=turn.operation_settlement_min_saved_ratio,
        settlement_config_hash=plan.settlement_config_hash,
        settlement_argument_min_utf8_bytes=turn.operation_argument_min_utf8_bytes,
        settlement_argument_preview_chars=turn.operation_argument_preview_chars,
    )
    assert store.commit_turn_projection_settlement(
        namespace=namespace, settlement=receipt, projections=list(plan.messages),
    )
