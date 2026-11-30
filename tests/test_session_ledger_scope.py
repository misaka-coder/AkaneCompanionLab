"""Session ledger scope, generation resets, and what it does not guarantee.

``SessionLedger`` is the only home for state that must outlive a turn: a fired
execution-rhythm latch, a reminder that already happened. A turn rebuilds every
round-scoped object, so the latch has to live somewhere else and must never leak
between conversations.

These tests pin what the current storage does — the identity triplet, per-feature
namespaces, the lock around the mapping, LRU eviction at ``max_sessions`` — and
the failure modes it keeps: an identity-less turn shares one bucket, an unwritable
owner accepts a write that is then lost, and an evicted session's latch disappears
without an error (only the least recently used one, and a per-round read counts as
a use).
"""

from __future__ import annotations

import threading
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.execution_rhythm.contracts import (
    RhythmEvaluationContext,
    default_config_payload,
    normalize_rhythm_config,
)
from companion_v01.agent.execution_rhythm.evaluator import (
    _rhythm_latches,
    apply_execution_rhythm,
)
from companion_v01.agent.loop.state import ToolRoundBudget, ToolRoundState
from companion_v01.agent.session_ledger import SessionLedger


def _identity(session_id: str = "master", profile: str = "desktop", pack: str = "cecilia"):
    return SimpleNamespace(
        profile_user_id=profile,
        session_id=session_id,
        character_pack_id=pack,
    )


def _turn(identity=None):
    return SimpleNamespace(identity=identity, prompt=SimpleNamespace(exclude_source_ids=[]))


def _stored_sessions(owner) -> set[str]:
    """Session ids currently kept, read without creating or refreshing any entry."""
    return {key[1] for key in getattr(owner, "_session_ledgers")}


class SessionLedgerScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.owner = SimpleNamespace()
        self.ledger = SessionLedger(self.owner)

    def test_identity_triplet_isolates_sessions(self):
        mine = self.ledger.namespace(_identity(), "execution_rhythm")
        mine["context_pressure"] = "seg:0"

        for other in (
            _identity(session_id="other"),
            _identity(profile="other"),
            _identity(pack="other_pack"),
        ):
            self.assertEqual(self.ledger.namespace(other, "execution_rhythm"), {}, other)

        # Same values in a different role are a different session, not a match.
        swapped = SimpleNamespace(
            profile_user_id="cecilia",
            session_id="master",
            character_pack_id="desktop",
        )
        self.assertEqual(self.ledger.namespace(swapped, "execution_rhythm"), {})

    def test_scoped_mapping_is_stable_per_session(self):
        first = self.ledger.scoped(_identity())
        second = self.ledger.scoped(_identity())
        self.assertIs(first, second)
        # A fresh ledger instance over the same owner reuses the same storage.
        self.assertIs(SessionLedger(self.owner).scoped(_identity()), first)

    def test_feature_namespaces_share_storage_without_sharing_keys(self):
        rhythm = self.ledger.namespace(_identity(), "execution_rhythm")
        rhythm["context_pressure"] = "seg:0"
        other = self.ledger.namespace(_identity(), "another_feature")

        self.assertNotIn("context_pressure", other)
        other["context_pressure"] = "unrelated"
        self.assertEqual(rhythm["context_pressure"], "seg:0")
        self.assertEqual(
            set(self.ledger.scoped(_identity())),
            {"execution_rhythm", "another_feature"},
        )

    def test_a_missing_identity_shares_one_bucket(self):
        """``_rhythm_latches`` forwards ``turn.identity`` as-is.

        A turn built without an identity all falls into the ``("", "", "")``
        bucket, so two unrelated turns would share one latch. Production turns do
        carry a ``TurnIdentity``; this pins the failure mode rather than assuming
        the fallback is harmless.
        """
        engine = SimpleNamespace()
        first = _rhythm_latches(engine, _turn(identity=None))
        first["context_pressure"] = "seg:0"

        self.assertEqual(_rhythm_latches(engine, _turn(identity=None)), {"context_pressure": "seg:0"})
        self.assertEqual(
            SessionLedger(engine).namespace(None, "execution_rhythm"),
            {"context_pressure": "seg:0"},
        )
        self.assertEqual(
            SessionLedger(engine).namespace(
                SimpleNamespace(profile_user_id="", session_id="", character_pack_id=""),
                "execution_rhythm",
            ),
            {"context_pressure": "seg:0"},
        )

    def test_max_sessions_evicts_only_the_least_recently_used_session(self):
        """Bounded storage: the victim is the LRU session, and a read counts as a use."""
        owner = SimpleNamespace()
        ledger = SessionLedger(owner, max_sessions=3)
        sessions = [_identity(session_id=f"s{index}") for index in range(3)]
        for index, identity in enumerate(sessions):
            ledger.namespace(identity, "execution_rhythm")["context_pressure"] = f"seg:{index}"
        self.assertEqual(len(getattr(owner, "_session_ledgers")), 3)
        self.assertIsInstance(getattr(owner, "_session_ledgers"), OrderedDict)

        newest = _identity(session_id="s3")
        ledger.namespace(newest, "execution_rhythm")["context_pressure"] = "seg:3"

        # Exactly one session was dropped: the oldest, s0. Its latch is gone with
        # no error, which is the residual risk for anything latched here. Reading
        # an evicted identity would re-create it, so absence is checked by key.
        self.assertEqual(len(getattr(owner, "_session_ledgers")), 3)
        self.assertEqual(_stored_sessions(owner), {"s1", "s2", "s3"})
        for index, identity in ((1, sessions[1]), (2, sessions[2])):
            self.assertEqual(
                ledger.namespace(identity, "execution_rhythm")["context_pressure"],
                f"seg:{index}",
            )
        self.assertEqual(ledger.namespace(newest, "execution_rhythm"), {"context_pressure": "seg:3"})

        # Reading s1 refreshes its recency, so the next insert evicts s2 instead.
        ledger.namespace(sessions[1], "execution_rhythm")
        ledger.namespace(_identity(session_id="s4"), "execution_rhythm")["context_pressure"] = "seg:4"
        self.assertEqual(_stored_sessions(owner), {"s1", "s3", "s4"})
        self.assertEqual(
            ledger.namespace(sessions[1], "execution_rhythm")["context_pressure"],
            "seg:1",
        )

    def test_a_plain_mapping_left_by_an_older_instance_is_adopted(self):
        owner = SimpleNamespace()
        key = ("desktop", "master", "cecilia")
        owner._session_ledgers = {key: {"execution_rhythm": {"context_pressure": "seg:0"}}}

        ledger = SessionLedger(owner)
        self.assertEqual(
            ledger.namespace(_identity(), "execution_rhythm"),
            {"context_pressure": "seg:0"},
        )
        self.assertIsInstance(owner._session_ledgers, OrderedDict)

    def test_unwritable_owner_returns_a_throwaway_ledger(self):
        class _Slotted:
            __slots__ = ()

        ledger = SessionLedger(_Slotted())
        scratch = ledger.namespace(_identity(), "execution_rhythm")
        scratch["context_pressure"] = "seg:0"

        # The write is accepted locally and then lost: a missing ledger must not
        # break a turn, and the next call starts empty again.
        self.assertEqual(scratch, {"context_pressure": "seg:0"})
        self.assertEqual(ledger.namespace(_identity(), "execution_rhythm"), {})

    def test_mapping_access_is_serialized_by_a_lock(self):
        ledger = SessionLedger(SimpleNamespace())
        self.assertTrue(hasattr(ledger, "_lock"))
        # The lock is only taken for lookup/insert; this only pins that it exists
        # and is usable (producers write into the returned dict outside it).
        self.assertTrue(ledger._lock.acquire(blocking=False))
        ledger._lock.release()

    def test_concurrent_sessions_keep_their_own_latch(self):
        sessions = [_identity(session_id=f"s{index}") for index in range(32)]
        errors: list[BaseException] = []
        barrier = threading.Barrier(len(sessions))

        def write(identity):
            try:
                barrier.wait(timeout=5)
                namespace = self.ledger.namespace(identity, "execution_rhythm")
                namespace["context_pressure"] = identity.session_id
                namespace["visited"] = True
            except BaseException as exc:  # noqa: BLE001 - the assertion reports it
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(identity,)) for identity in sessions]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        for identity in sessions:
            self.assertEqual(
                self.ledger.namespace(identity, "execution_rhythm")["context_pressure"],
                identity.session_id,
            )
        self.assertEqual(len(getattr(self.owner, "_session_ledgers")), len(sessions))

    def test_concurrent_writes_into_one_session_do_not_lose_keys(self):
        identity = _identity()
        errors: list[BaseException] = []
        barrier = threading.Barrier(16)

        def write(number: int):
            try:
                barrier.wait(timeout=5)
                for _ in range(50):
                    self.ledger.namespace(identity, "execution_rhythm")[f"rule-{number}"] = str(number)
            except BaseException as exc:  # noqa: BLE001 - the assertion reports it
                errors.append(exc)

        threads = [threading.Thread(target=write, args=(number,)) for number in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        namespace = self.ledger.namespace(identity, "execution_rhythm")
        self.assertEqual(set(namespace), {f"rule-{number}" for number in range(16)})

    def test_concurrent_session_creation_never_resets_the_mapping(self):
        """At most ``max_sessions`` stay; the mapping is trimmed, never cleared."""
        sessions = [_identity(session_id=f"c{index}") for index in range(64)]
        errors: list[BaseException] = []
        barrier = threading.Barrier(16)

        def write(chunk):
            try:
                barrier.wait(timeout=5)
                for identity in chunk:
                    self.ledger.namespace(identity, "execution_rhythm")["seen"] = True
            except BaseException as exc:  # noqa: BLE001 - the assertion reports it
                errors.append(exc)

        chunks = [sessions[index::16] for index in range(16)]
        threads = [threading.Thread(target=write, args=(chunk,)) for chunk in chunks]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        stored = getattr(self.owner, "_session_ledgers")
        self.assertEqual(len(stored), len(sessions))
        self.assertTrue(all(ledger.get("execution_rhythm") for ledger in stored.values()))


def _state(pressure_fields: dict | None = None) -> ToolRoundState:
    return ToolRoundState(
        final_output={"speech": ""},
        recent_raw_for_turn=[],
        budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2),
        execution_rhythm_state=dict(pressure_fields or {}),
    )


def _ctx(pressure_pct: float, gen_token: str) -> RhythmEvaluationContext:
    return RhythmEvaluationContext(
        trigger_origin="human_working_session",
        session_id="master",
        is_subagent=True,
        tool_rounds=1,
        read_streak=1,
        rounds_since_anchor=1,
        error_streak=0,
        last_error_summary="",
        has_active_goal=False,
        has_running_subagent=False,
        current_tokens=int(pressure_pct * 2000),
        trigger_tokens=200000,
        pressure_pct=pressure_pct,
        pressure_source="reported",
        working_generation_token=gen_token,
    )


class _Service:
    """One enabled pressure rule, no event storage."""

    def __init__(self, threshold_pct: int = 80, hysteresis_pct: int = 70):
        payload = default_config_payload()
        for rule in payload["rules"]:
            rule["enabled"] = rule["id"] == "context_pressure"
            if rule["id"] == "context_pressure":
                rule["thresholdPct"] = threshold_pct
                rule["hysteresisPct"] = hysteresis_pct
        self.config = normalize_rhythm_config(payload)
        self.recorded: list = []

    def load_config(self):
        return self.config, 1

    def record_events(self, events):
        self.recorded.extend(events)


class RhythmLatchGenerationTests(unittest.TestCase):
    def _run(self, engine, identity, pressure_pct, gen_token):
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(pressure_pct, gen_token),
        ):
            state = _state()
            _appended, messages = apply_execution_rhythm(engine, _turn(identity), state)
        return state, messages

    def test_generation_change_alone_does_not_retrigger_the_latch(self):
        engine = SimpleNamespace(execution_rhythm_service=_Service())
        identity = _identity()

        _state1, fired = self._run(engine, identity, 90.0, "seg:0")
        self.assertEqual(len(fired), 1)
        self.assertEqual(_rhythm_latches(engine, _turn(identity)), {"context_pressure": "seg:0"})

        # A new generation while pressure still sits above the trigger line is
        # not a reset: the reminder must not fire again on that fact alone.
        for gen_token in ("seg:1", "seg:2", "seg:3"):
            _state_n, fired = self._run(engine, identity, 85.0, gen_token)
            self.assertEqual(fired, [], gen_token)
            self.assertEqual(_rhythm_latches(engine, _turn(identity)), {"context_pressure": "seg:0"})

        # Only a round that does not meet the condition clears it, and only then
        # may a later round remind again.
        _state_low, fired = self._run(engine, identity, 60.0, "seg:3")
        self.assertEqual(fired, [])
        self.assertEqual(_rhythm_latches(engine, _turn(identity)), {})

        _state_back, fired = self._run(engine, identity, 90.0, "seg:3")
        self.assertEqual(len(fired), 1)
        self.assertEqual(_rhythm_latches(engine, _turn(identity)), {"context_pressure": "seg:3"})


if __name__ == "__main__":
    unittest.main()
