"""Cross-turn latch lifecycle for the execution rhythm.

A tool round state is rebuilt for every turn, so a latch kept only there let the
same reminder fire again on each new turn while its condition still held. These
tests pin the ledger that carries the latch across turns and the round-trip that
restores and re-persists it.
"""

from __future__ import annotations

import unittest
from dataclasses import replace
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


def _turn(session_id: str = "master", profile: str = "desktop", pack: str = "cecilia"):
    return SimpleNamespace(
        identity=SimpleNamespace(
            profile_user_id=profile,
            session_id=session_id,
            character_pack_id=pack,
        ),
        prompt=SimpleNamespace(exclude_source_ids=[]),
    )


def _state(pressure_fields: dict | None = None) -> ToolRoundState:
    return ToolRoundState(
        final_output={"speech": ""},
        recent_raw_for_turn=[],
        budget=ToolRoundBudget(hard_limit=0, warning_remaining=0, protocol_retry_limit=2),
        execution_rhythm_state=dict(pressure_fields or {}),
    )


def _ctx(pressure_pct: float, gen_token: str = "seg:0") -> RhythmEvaluationContext:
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
    """Minimal rhythm service: one enabled pressure rule, no event storage."""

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


class RhythmLatchLedgerTests(unittest.TestCase):
    def test_ledger_is_shared_by_one_session_and_isolated_between_sessions(self):
        engine = SimpleNamespace()
        first = _rhythm_latches(engine, _turn())
        first["context_pressure"] = "seg:0"

        # A new turn rebuilds every round-scoped structure; the ledger must not.
        self.assertEqual(_rhythm_latches(engine, _turn()), {"context_pressure": "seg:0"})
        self.assertEqual(_rhythm_latches(engine, _turn(session_id="other")), {})
        self.assertEqual(_rhythm_latches(engine, _turn(pack="other_pack")), {})
        self.assertEqual(_rhythm_latches(engine, _turn(profile="other")), {})

    def test_latch_survives_turn_rebuild_and_clears_only_when_condition_clears(self):
        engine = SimpleNamespace(execution_rhythm_service=_Service())

        # Turn 1: above the trigger line -> fires once and latches.
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(88.0),
        ):
            state1 = _state()
            apply_execution_rhythm(engine, _turn(), state1)
        self.assertTrue(state1.execution_rhythm_state["rules"]["context_pressure"]["latched"])
        self.assertEqual(_rhythm_latches(engine, _turn()), {"context_pressure": "seg:0"})

        # Turn 2, fresh state, same pressure: must not fire again.
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(91.0),
        ):
            state2 = _state()
            fired_again, _ = apply_execution_rhythm(engine, _turn(), state2)
        self.assertFalse(fired_again)
        self.assertTrue(state2.execution_rhythm_state["rules"]["context_pressure"]["latched"])

        # Turn 3: pressure falls below the hysteresis line -> unlocks.
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(60.0),
        ):
            state3 = _state()
            apply_execution_rhythm(engine, _turn(), state3)
        self.assertEqual(_rhythm_latches(engine, _turn()), {})

        # Turn 4: back above the line -> fires again, because the reset happened.
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(90.0),
        ):
            state4 = _state()
            refired, _ = apply_execution_rhythm(engine, _turn(), state4)
        self.assertTrue(state4.execution_rhythm_state["rules"]["context_pressure"]["latched"])
        self.assertEqual(_rhythm_latches(engine, _turn()), {"context_pressure": "seg:0"})

    def test_generation_change_unlatches_when_pressure_drops_below_trigger(self):
        engine = SimpleNamespace(execution_rhythm_service=_Service())
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(90.0, gen_token="seg:0"),
        ):
            apply_execution_rhythm(engine, _turn(), _state())
        self.assertEqual(_rhythm_latches(engine, _turn()), {"context_pressure": "seg:0"})

        # A new compaction generation below the trigger line releases the latch,
        # so a later climb over the line may remind again.
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(78.0, gen_token="seg:1"),
        ):
            state = _state()
            apply_execution_rhythm(engine, _turn(), state)
        self.assertEqual(_rhythm_latches(engine, _turn()), {})

    def test_round_scoped_counters_stay_round_scoped(self):
        engine = SimpleNamespace(execution_rhythm_service=_Service())
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=_ctx(90.0),
        ):
            apply_execution_rhythm(engine, _turn(), _state())
        with patch(
            "companion_v01.agent.execution_rhythm.evaluator.build_evaluation_context",
            return_value=replace(_ctx(0.0), read_streak=0, rounds_since_anchor=0),
        ):
            fresh = _state()
            apply_execution_rhythm(engine, _turn(), fresh)
        # Only the latch crosses turns; per-round counters restart from the
        # values each new ToolRoundState was built with.
        entry = fresh.execution_rhythm_state["rules"]["context_pressure"]
        self.assertTrue(entry["latched"])
        self.assertNotIn("read_streak", entry)
        self.assertNotIn("pending_result_chars", entry)


if __name__ == "__main__":
    unittest.main()
