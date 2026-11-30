"""Extension cost of the declared context-injection table.

Every example injection here is built inside this module and injected by
patching the tuple for the duration of one test; none of them is registered in
``injection.CONTEXT_INJECTIONS``. Four extension scenarios are pinned:

A. a new persistent snapshot anchored at a durable source group;
B. a new transient tail block that must never become persistent history;
C. a new freezable dynamic block that replays the bytes the model already saw;
D. a new conditional reminder whose latch outlives one turn.

Plus the "extension cost" itself: one declaration is enough for
``collect_injections`` to pick the block up, and every declaration stays inside
the declared lifecycle/placement vocabulary.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

from memcore.chat_compaction import paired_tool_boundary

from companion_v01.agent.session_ledger import SessionLedger
from companion_v01.prompts.context import injection as injection_module
from companion_v01.prompts.context.injection import (
    CONTEXT_INJECTIONS,
    INJECTIONS_BY_KEY,
    ContextInjection,
    InjectionContext,
    collect_injections,
)
from tests import test_memcore_chat_prefix as prefix_fixture

ALLOWED_LIFECYCLES = {"persistent", "live_tail"}
ALLOWED_PLACEMENTS = {"history", "post_user", "immediate", "tail"}

# A complete native batch: one call and its result, in provider order.
TOOL_CALL = {
    "role": "assistant",
    "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "capability_exec", "arguments": "{}"}},
    ],
}
TOOL_RESULT = {"role": "tool", "tool_call_id": "call_1", "content": "done"}


def _bundle():
    return SimpleNamespace(
        client=SimpleNamespace(_akane_protocol="openai", base_url="https://example.test/v1"),
        model="test-model",
    )


def _runtime():
    return prefix_fixture.runtime()


def _payload(runtime, *, ephemeral=None, history=None, post_user=None, user_prompt="hello"):
    return runtime._build_completion_kwargs(
        bundle=_bundle(),
        system_prompt="system",
        user_prompt=user_prompt,
        history_turns=history if history is not None else [{"role": "assistant", "content": "prior"}],
        post_user_turns=post_user or [],
        ephemeral_turns=ephemeral or [],
        temperature=0.1,
        validate_budget=False,
        observe_request=False,
    )


def _projection(*, groups, turns, turn_id="turn_1", source_id="src_user", compaction=0):
    return SimpleNamespace(
        provider_projection={
            "active_turn_message_source_ids": [list(group) for group in groups],
            "history_message_source_ids": [],
            "current_turn_id": turn_id,
            "compaction_generation": compaction,
            "projection_generation": 0,
            "current_turn_messages": [],
        },
        effective_post_user_turns=list(turns),
        current_source_id=source_id,
        projection_read_active=True,
        projection_authoritative=True,
        projection_recovery_failure=None,
        authoritative_history_turns=[],
    )


def _request(*, state=None, turn_id="turn_1"):
    return SimpleNamespace(
        profile_user_id="desktop",
        session_id="master",
        character_pack_id="cecilia",
        request_projection_state={} if state is None else state,
        agent_config=None,
        recent_raw=[],
        turn_control_id=turn_id,
    )


def _context(*, projection, request=None, include_tool_card_handoff=False, allow_tool_call=False):
    return InjectionContext(
        engine=SimpleNamespace(),
        request=request if request is not None else _request(),
        projection=projection,
        exposure=SimpleNamespace(capability_selection=None),
        allow_tool_call=allow_tool_call,
        history_turns=[],
        history_start=0,
        include_tool_card_handoff=include_tool_card_handoff,
    )


def _collect_with(*extra: ContextInjection, context: InjectionContext) -> list[dict]:
    """Run the real collector with test-only declarations appended."""
    with patch.object(injection_module, "CONTEXT_INJECTIONS", (*CONTEXT_INJECTIONS, *extra)):
        return collect_injections(context)


# --------------------------------------------------------------------------- A


SNAPSHOT_KEY = "_extension_snapshot"


def _snapshot_producer(text: str):
    """A persistent snapshot anchored like ``goals.prepare_goal_snapshot``."""

    def producer(context: InjectionContext) -> dict | None:
        surface = context.projection.provider_projection
        groups = [tuple(group) for group in surface.get("active_turn_message_source_ids") or []]
        turns = context.projection.effective_post_user_turns
        if len(groups) != len(turns):
            return None
        anchor = next(
            (group for group in reversed(groups)
             if group and not any(sid.startswith("prompt-context:") for sid in group)),
            (),
        )
        if anchor:
            # The last occurrence: a card and its summary may cite the same sources.
            index = max(i for i, group in enumerate(groups) if group == anchor) + 1
        else:
            index = 0
        if not paired_tool_boundary(turns[:index]):
            return None
        return {"role": "user", "content": text, "_placement": "post_user", "_post_user_index": index}

    return producer


class PersistentSnapshotExtensionTests(unittest.TestCase):
    def test_snapshot_lands_after_the_source_group_it_anchors(self):
        runtime = _runtime()
        projection = _projection(
            groups=[("src_call",), ("src_result",)],
            turns=[TOOL_CALL, TOOL_RESULT],
        )
        producer = _snapshot_producer("【扩展快照】frozen text")
        declaration = ContextInjection(
            key="test_snapshot", lifecycle="persistent", placement="post_user",
            producer=producer, freeze=True, state="frozen_at_boundary",
            invalidation="锚点来源被压缩后不再重放",
        )
        ephemeral = _collect_with(declaration, context=_context(projection=projection))
        self.assertEqual(len(ephemeral), 1)
        self.assertEqual(ephemeral[0]["_post_user_index"], 2)

        payload = _payload(runtime, ephemeral=ephemeral, post_user=[TOOL_CALL, TOOL_RESULT])
        self.assertEqual(
            [message["role"] for message in payload["messages"]],
            ["system", "assistant", "user", "assistant", "tool", "user"],
        )
        self.assertEqual(payload["messages"][2], {"role": "user", "content": "hello"})
        self.assertEqual(payload["messages"][-1]["content"], "【扩展快照】frozen text")

    def test_the_same_anchor_replays_at_the_same_position(self):
        projection = _projection(
            groups=[("src_call",), ("src_result",)],
            turns=[TOOL_CALL, TOOL_RESULT],
        )
        producer = _snapshot_producer("stable")
        first = producer(_context(projection=projection))
        second = producer(_context(projection=projection))
        # Nothing about a replay depends on how many times it is prepared.
        self.assertEqual(first, second)
        self.assertEqual(first["_post_user_index"], 2)

    def test_a_reused_anchor_uses_its_last_occurrence(self):
        # A card replacement and its summary can cite the same sources twice.
        projection = _projection(groups=[("src_result",), ("src_result",)], turns=[TOOL_CALL, TOOL_RESULT])
        turn = _snapshot_producer("x")(_context(projection=projection))
        self.assertEqual(turn["_post_user_index"], 2)

    def test_a_catalog_block_is_never_used_as_an_anchor(self):
        projection = _projection(groups=[("prompt-context:catalog",)], turns=[{"role": "assistant", "content": "a"}])
        turn = _snapshot_producer("x")(_context(projection=projection))
        self.assertEqual(turn["_post_user_index"], 0)

    def test_an_unpaired_tool_batch_refuses_the_boundary(self):
        incomplete = _projection(groups=[("src_call",)], turns=[TOOL_CALL])
        self.assertIsNone(_snapshot_producer("x")(_context(projection=incomplete)))
        # The same prefix pair is refused for the inverted order too.
        dangling_result = _projection(groups=[("src_result",)], turns=[TOOL_RESULT])
        self.assertIsNone(_snapshot_producer("x")(_context(projection=dangling_result)))
        # And a mismatched group/message count is not guessed at.
        self.assertIsNone(
            _snapshot_producer("x")(_context(projection=_projection(groups=[], turns=[TOOL_CALL, TOOL_RESULT])))
        )


# --------------------------------------------------------------------------- B


class LiveTailExtensionTests(unittest.TestCase):
    @staticmethod
    def _hint(key: str, text: str, **extra) -> ContextInjection:
        return ContextInjection(
            key=key, lifecycle="live_tail", placement="immediate",
            producer=lambda context, _text=text, _extra=extra: {"role": "user", "content": _text, **_extra},
            invalidation="每轮按当前状态重建",
        )

    def test_tail_blocks_merge_into_one_message_and_never_become_history(self):
        runtime = _runtime()
        context = _context(projection=_projection(groups=[], turns=[]))
        ephemeral = _collect_with(
            self._hint("test_hint_a", "【工作台索引】entries: 1"),
            self._hint("test_hint_b", "【能力已更新】reload: yes"),
            context=context,
        )
        self.assertEqual(len(ephemeral), 2)

        history = [{"role": "assistant", "content": "prior"}]
        payload = _payload(runtime, ephemeral=ephemeral, history=history)
        self.assertEqual(
            [message["role"] for message in payload["messages"]],
            ["system", "assistant", "user", "user"],
        )
        self.assertEqual(
            payload["messages"][-1]["content"],
            "【工作台索引】entries: 1\n\n【能力已更新】reload: yes",
        )
        # Only the current user message is persistent: the hint stays request-scoped.
        self.assertEqual(tuple(payload.persistent_message_indexes), (2,))
        self.assertEqual(
            runtime._persistent_turn_messages_from_payload(
                payload=payload, bundle=_bundle(), history_turns=history,
                ephemeral_turns=ephemeral, post_user_turns=[],
            ),
            [{"role": "user", "content": "hello"}],
        )

    def test_two_turns_differ_by_exactly_one_tail_block(self):
        runtime = _runtime()
        context = _context(projection=_projection(groups=[], turns=[]))
        first = _payload(runtime, ephemeral=_collect_with(
            self._hint("test_hint_a", "index: 1"), self._hint("test_hint_b", "reload: yes"), context=context,
        ))
        second = _payload(runtime, ephemeral=_collect_with(
            self._hint("test_hint_a", "index: 2"), self._hint("test_hint_b", "reload: no"), context=context,
        ))
        self.assertEqual(len(first["messages"]), len(second["messages"]))
        differing = [
            index for index, (left, right) in enumerate(zip(first["messages"], second["messages"])) if left != right
        ]
        self.assertEqual(differing, [len(first["messages"]) - 1])

    def test_only_plain_user_text_is_mergeable(self):
        runtime = _runtime()
        context = _context(projection=_projection(groups=[], turns=[]))
        assistant_block = ContextInjection(
            key="test_hint_assistant", lifecycle="live_tail", placement="immediate",
            producer=lambda context: {"role": "assistant", "content": "note"},
        )
        ephemeral = _collect_with(assistant_block, self._hint("test_hint_c", "notice"), context=context)
        payload = _payload(runtime, ephemeral=ephemeral)
        self.assertEqual(
            [message["role"] for message in payload["messages"]],
            ["system", "assistant", "user", "assistant", "user"],
        )
        self.assertEqual(payload["messages"][-1]["content"], "notice")

    def test_an_out_of_range_post_user_index_is_a_hard_error(self):
        runtime = _runtime()
        out_of_range = ContextInjection(
            key="test_hint_positioned", lifecycle="live_tail", placement="post_user",
            producer=lambda context: {"role": "user", "content": "x", "_placement": "post_user",
                                      "_post_user_index": 3},
        )
        ephemeral = _collect_with(out_of_range, context=_context(projection=_projection(groups=[], turns=[])))
        with self.assertRaises(ValueError):
            _payload(runtime, ephemeral=ephemeral, post_user=[TOOL_CALL, TOOL_RESULT])


# --------------------------------------------------------------------------- C


@dataclass(frozen=True)
class _FrozenNotice:
    identity: tuple[str, ...]
    generation: tuple[int, ...]
    content: str
    after_source_ids: tuple[str, ...] = ()


FROZEN_KEY = "_extension_frozen_notice"


def _freezable_producer(read_live):
    """Freeze the rendered bytes on first sight; replay them across tool rounds."""

    def producer(context: InjectionContext) -> dict | None:
        state = context.request.request_projection_state
        surface = context.projection.provider_projection
        if not isinstance(state, dict):
            return None
        identity = (
            context.request.profile_user_id,
            context.request.session_id,
            str(surface.get("current_turn_id") or ""),
            context.projection.current_source_id,
        )
        generation = (int(surface.get("compaction_generation") or 0),)
        previous = state.get(FROZEN_KEY)
        if (
            isinstance(previous, _FrozenNotice)
            and previous.identity == identity
            and any(current < old for current, old in zip(generation, previous.generation))
        ):
            return None  # An older request never overwrites the newer frozen bytes.
        if not (
            isinstance(previous, _FrozenNotice)
            and previous.identity == identity
            and previous.generation == generation
        ):
            previous = _FrozenNotice(identity, generation, read_live())
            state[FROZEN_KEY] = previous
        if not previous.content:
            return None
        return {"role": "user", "content": previous.content,
                "_placement": "post_user", "_post_user_index": 0}

    return producer


class FreezableContextExtensionTests(unittest.TestCase):
    def test_live_value_changes_but_a_seen_snapshot_stays_frozen(self):
        live = {"text": "weight=3"}
        producer = _freezable_producer(lambda: live["text"])
        declaration = ContextInjection(
            key="test_frozen", lifecycle="persistent", placement="post_user",
            producer=producer, freeze=True, state="frozen_at_boundary",
            invalidation="权威值变化后不再迁移已冻结的快照",
        )
        self.assertTrue(declaration.freeze)
        state: dict = {}
        frozen_turn = {"role": "user", "content": "weight=3", "_placement": "post_user", "_post_user_index": 0}

        # Ordinary chat turn: nothing has been shown to the model yet.
        projection = _projection(groups=[], turns=[])
        first = _collect_with(declaration, context=_context(projection=projection, request=_request(state=state)))
        self.assertEqual(first, [frozen_turn])
        snapshot = state[FROZEN_KEY]

        # Tool execution round of the same turn: the live value moved on.
        live["text"] = "weight=9"
        second = _collect_with(declaration, context=_context(projection=projection, request=_request(state=state)))
        self.assertEqual(second, first)
        self.assertIs(state[FROZEN_KEY], snapshot)

        # A third round still replays the bytes the model already saw.
        live["text"] = "weight=12"
        third = _collect_with(declaration, context=_context(projection=projection, request=_request(state=state)))
        self.assertEqual(third, first)

        # The same turn after a compaction generation advance re-reads the value.
        compacted = _projection(groups=[], turns=[], compaction=1)
        fourth = _collect_with(declaration, context=_context(projection=compacted, request=_request(state=state)))
        self.assertEqual(fourth, [{"role": "user", "content": "weight=12",
                                   "_placement": "post_user", "_post_user_index": 0}])

        # A new turn starts a new era.
        next_turn = _projection(groups=[], turns=[], turn_id="turn_2", compaction=1)
        fifth = _collect_with(declaration, context=_context(projection=next_turn, request=_request(state=state)))
        self.assertEqual(fifth, [{"role": "user", "content": "weight=12",
                                  "_placement": "post_user", "_post_user_index": 0}])
        self.assertIsNot(state[FROZEN_KEY], snapshot)

    def test_a_stale_generation_never_overwrites_the_newer_snapshot(self):
        live = {"text": "v1"}
        producer = _freezable_producer(lambda: live["text"])
        state: dict = {}
        projection = _projection(groups=[], turns=[], compaction=1)
        producer(_context(projection=projection, request=_request(state=state)))
        frozen = state[FROZEN_KEY]
        live["text"] = "v2"
        # The same turn identifier with an older generation is an old request.
        stale = _projection(groups=[], turns=[], compaction=0)
        producer(_context(projection=stale, request=_request(state=state)))
        self.assertIs(state[FROZEN_KEY], frozen)
        self.assertEqual(frozen.content, "v1")


# --------------------------------------------------------------------------- D


REMINDER_NAMESPACE = "test_reminder_ledger"


def _reminder_turn(engine, identity, *, condition_active: bool, text: str = "【扩展提醒】still pending"):
    """A conditional reminder latched across turns of one session."""
    slot = SessionLedger(engine).namespace(identity, REMINDER_NAMESPACE)
    if not condition_active:
        slot.pop("reminder", None)
        return None
    if slot.get("reminder"):
        return None
    slot["reminder"] = text
    return {"role": "user", "content": text, "_placement": "tail"}


def _identity(session_id="master", profile="desktop", pack="cecilia"):
    return SimpleNamespace(profile_user_id=profile, session_id=session_id, character_pack_id=pack)


class StatefulReminderExtensionTests(unittest.TestCase):
    def test_the_latch_survives_one_turn_and_clears_with_its_condition(self):
        engine = SimpleNamespace()
        identity = _identity()

        # Turn 1: condition holds -> one reminder.
        self.assertIsNotNone(_reminder_turn(engine, identity, condition_active=True))

        # Turn 2, fresh round state, same session -> stayed latched.
        self.assertIsNone(_reminder_turn(engine, identity, condition_active=True))

        # The latch is ledger-only: a new ledger view of the same engine sees it.
        self.assertEqual(SessionLedger(engine).scoped(identity)[REMINDER_NAMESPACE]["reminder"],
                         "【扩展提醒】still pending")
        # Features sharing one ledger do not share a key space.
        self.assertEqual(SessionLedger(engine).namespace(identity, "other_feature"), {})

        # Turn 3: condition cleared -> unlock, and the slot is emptied.
        self.assertIsNone(_reminder_turn(engine, identity, condition_active=False))
        self.assertEqual(SessionLedger(engine).scoped(identity)[REMINDER_NAMESPACE], {})

        # Turn 4: condition back -> may remind again.
        self.assertIsNotNone(_reminder_turn(engine, identity, condition_active=True))

    def test_sessions_are_isolated_by_all_three_coordinates(self):
        engine = SimpleNamespace()
        base = _identity()
        self.assertIsNotNone(_reminder_turn(engine, base, condition_active=True))
        for other in (_identity(session_id="other"), _identity(profile="other"), _identity(pack="other_pack")):
            self.assertIsNotNone(_reminder_turn(engine, other, condition_active=True), other)

    def test_a_missing_ledger_store_never_breaks_the_turn(self):
        class _Frozen(SimpleNamespace):
            def __setattr__(self, name, value):  # pragma: no cover - guard surface
                raise RuntimeError("owner is frozen")

        engine = _Frozen()
        # scoped() must return a throwaway dict rather than raising; the only
        # cost is that this reminder may fire once more next turn.
        self.assertIsNotNone(_reminder_turn(engine, _identity(), condition_active=True))


# --------------------------------------------------------------------------- E


class ExtensionCostTests(unittest.TestCase):
    def test_every_declaration_is_well_formed(self):
        keys = [item.key for item in CONTEXT_INJECTIONS]
        self.assertEqual(len(keys), len(set(keys)), "keys must be unique")
        for item in CONTEXT_INJECTIONS:
            self.assertIsInstance(item, ContextInjection)
            self.assertIn(item.lifecycle, ALLOWED_LIFECYCLES, item.key)
            self.assertIn(item.placement, ALLOWED_PLACEMENTS, item.key)
            self.assertTrue(callable(item.producer), item.key)
            self.assertIsInstance(item.freeze, bool, item.key)
            self.assertIsInstance(item.state, str, item.key)
            self.assertIsInstance(item.invalidation, str, item.key)
        self.assertEqual(set(INJECTIONS_BY_KEY), set(keys))
        for key, item in INJECTIONS_BY_KEY.items():
            self.assertIs(item, next(entry for entry in CONTEXT_INJECTIONS if entry.key == key))
        # If the module publishes a lifecycle -> placement vocabulary, every
        # declaration must stay inside it. (Guarded: the vocabulary is optional.)
        vocabulary = getattr(injection_module, "ALLOWED_PLACEMENTS", None)
        if isinstance(vocabulary, dict):
            for item in CONTEXT_INJECTIONS:
                self.assertIn(item.placement, vocabulary[item.lifecycle], item.key)

    def test_a_neutral_context_produces_nothing(self):
        context = _context(projection=_projection(groups=[], turns=[]))
        self.assertEqual(collect_injections(context), [])

    def test_one_appended_declaration_is_the_whole_extension_cost(self):
        context = _context(projection=_projection(groups=[], turns=[]))
        declared_before = len(CONTEXT_INJECTIONS)
        probe = ContextInjection(
            key="test_extension_probe", lifecycle="live_tail", placement="tail",
            producer=lambda context: {"role": "user", "content": "probe"},
        )
        noop = ContextInjection(
            key="test_extension_noop", lifecycle="persistent", placement="post_user",
            producer=lambda context: None, freeze=True,
        )
        self.assertEqual(
            _collect_with(probe, context=context),
            [{"role": "user", "content": "probe"}],
        )
        # A producer returning None contributes nothing, and declaration order holds.
        self.assertEqual(
            _collect_with(probe, noop, context=context),
            [{"role": "user", "content": "probe"}],
        )
        # Patching the tuple for this test did not rewrite the module's source table.
        self.assertEqual(len(CONTEXT_INJECTIONS), declared_before)
        self.assertNotIn("test_extension_probe", INJECTIONS_BY_KEY)

    def test_an_appended_declaration_is_collected_without_touching_the_composer(self):
        runtime = _runtime()
        context = _context(projection=_projection(groups=[], turns=[]))
        probe = ContextInjection(
            key="test_extension_tail", lifecycle="live_tail", placement="immediate",
            producer=lambda context: {"role": "user", "content": "probe tail"},
        )
        ephemeral = _collect_with(probe, context=context)
        payload = _payload(runtime, ephemeral=ephemeral)
        self.assertEqual(payload["messages"][-1], {"role": "user", "content": "probe tail"})
        self.assertEqual(len(payload["messages"]), 4)

    def test_declared_placement_does_not_move_a_block(self):
        """A declaration never rewrites placement; the produced ``_placement`` decides."""
        runtime = _runtime()
        context = _context(projection=_projection(groups=[], turns=[]))
        mislabelled = ContextInjection(
            key="test_extension_mislabelled", lifecycle="persistent", placement="history",
            producer=lambda context: {"role": "user", "content": "probe"},
            freeze=True,
        )
        ephemeral = _collect_with(mislabelled, context=context)
        payload = _payload(runtime, ephemeral=ephemeral)
        # Declared as history, but without ``_placement`` the runtime keeps it in the tail.
        self.assertEqual(payload["messages"][-1], {"role": "user", "content": "probe"})
        self.assertEqual(payload["messages"][1], {"role": "assistant", "content": "prior"})


if __name__ == "__main__":
    unittest.main()
