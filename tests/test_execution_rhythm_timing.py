"""Request-boundary pressure estimates must not recount old tool results."""

from types import SimpleNamespace
from dataclasses import replace
import unittest

from companion_v01.agent.contracts import TurnIdentity
from companion_v01.agent.execution_rhythm.contracts import (
    ToolBatchTelemetry,
    default_config_payload,
    normalize_rhythm_config,
)
from companion_v01.agent.execution_rhythm.evaluator import (
    build_evaluation_context,
    evaluate_rules,
    record_batch_into_round_state,
)


class ExecutionRhythmPendingPressureTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "available": True,
            "tool_card_input_token_trigger": 200000,
            "reported_input_tokens": 140000,
            "compaction_generation": 0,
            "projection_generation": 0,
        }
        self.engine = SimpleNamespace(memcore_manager=SimpleNamespace(
            chat_input_pressure_snapshot=lambda **_kwargs: dict(self.snapshot),
        ))
        self.turn = SimpleNamespace(
            identity=TurnIdentity(profile_user_id="desktop", session_id="timing-test",
                                  character_pack_id="cecilia", domain_profile_id="",
                                  actor_stable_id="desktop:master", actor_display_name="master", trace_id="timing"),
            prompt=SimpleNamespace(execution_target=SimpleNamespace(protocol="openai_chat")),
        )
        self.state = SimpleNamespace(execution_rhythm_state={}, budget=SimpleNamespace(round_index=0))
        payload = default_config_payload()
        for rule in payload["rules"]:
            rule["enabled"] = rule["id"] == "context_pressure"
            if rule["id"] == "context_pressure":
                rule["thresholdPct"] = 80
        self.config = normalize_rhythm_config(payload)

    def record_batch(self, chars, *, failed=False):
        self.state.budget.round_index += 1
        record_batch_into_round_state(self.state.execution_rhythm_state, ToolBatchTelemetry(
            round_index=self.state.budget.round_index,
            tool_types=("project_inspect",),
            read_only_only=True,
            has_anchoring=False,
            has_execution=False,
            has_failure=failed,
            failure_summary="read failed" if failed else "",
            result_chars=chars,
        ))
        return build_evaluation_context(self.engine, self.turn, self.state)

    def test_new_reported_request_already_contains_previous_batch(self):
        first = self.record_batch(35000)
        self.assertEqual(first.current_tokens, 150000)
        self.assertEqual(evaluate_rules(self.config, first, self.state.execution_rhythm_state)[0], [])

        # The next provider request includes batch 1; only batch 2 is pending.
        self.snapshot["reported_input_tokens"] = 150000
        second = self.record_batch(17500)
        self.assertEqual(self.state.execution_rhythm_state["pending_result_chars"], 17500)
        self.assertEqual(second.current_tokens, 155000)
        self.assertEqual(second.pressure_pct, 77.5)
        self.assertEqual(second.pressure_source, "reported_plus_pending")
        self.assertEqual(evaluate_rules(self.config, second, self.state.execution_rhythm_state)[0], [])

    def test_no_usage_cannot_turn_pending_results_into_pressure(self):
        self.snapshot["reported_input_tokens"] = 0
        self.record_batch(35000)
        second = self.record_batch(750000)
        self.assertEqual(second.current_tokens, 0)
        self.assertEqual(second.pressure_pct, 0)
        self.assertEqual(second.pressure_source, "none")
        self.assertEqual(evaluate_rules(self.config, second, self.state.execution_rhythm_state)[0], [])

    def test_failed_and_empty_result_replace_previous_pending_estimate(self):
        self.record_batch(35000)
        self.snapshot["reported_input_tokens"] = 150000
        failed = self.record_batch(350, failed=True)
        self.assertEqual(failed.current_tokens, 150100)
        self.assertEqual(failed.error_streak, 1)
        empty = self.record_batch(0)
        self.assertEqual(empty.current_tokens, 150000)
        self.assertEqual(empty.pressure_source, "reported")

    def test_single_large_batch_crossing_compaction_line_still_reminds(self):
        context = self.record_batch(245000)
        self.assertEqual(context.current_tokens, 210000)
        self.assertEqual(context.pressure_pct, 105.0)
        fired, _events = evaluate_rules(self.config, context, self.state.execution_rhythm_state)
        self.assertEqual([rule.id for rule, _message in fired], ["context_pressure"])

    def test_threshold_edge_latch_and_turn_limit_are_preserved(self):
        ctx = self.record_batch(0)
        state = self.state.execution_rhythm_state
        self.assertEqual(evaluate_rules(self.config, replace(ctx, pressure_pct=79.9), state)[0], [])
        self.assertEqual(len(evaluate_rules(self.config, replace(ctx, pressure_pct=80), state)[0]), 1)
        self.assertEqual(evaluate_rules(self.config, replace(ctx, pressure_pct=90), state)[1][0].reason, "hysteresis_latched")
        evaluate_rules(self.config, replace(ctx, pressure_pct=60, working_generation_token="1:1"), state)
        self.assertEqual(len(evaluate_rules(self.config, replace(ctx, pressure_pct=80, working_generation_token="1:1"), state)[0]), 1)
        evaluate_rules(self.config, replace(ctx, pressure_pct=60, working_generation_token="2:2"), state)
        self.assertEqual(len(evaluate_rules(self.config, replace(ctx, pressure_pct=80, working_generation_token="2:2"), state)[0]), 1)

        # Positive maxTriggersPerTurn still enforces turn_limit_reached.
        capped_payload = default_config_payload()
        for rule in capped_payload["rules"]:
            rule["enabled"] = rule["id"] == "context_pressure"
            if rule["id"] == "context_pressure":
                rule["maxTriggersPerTurn"] = 2
        capped_cfg = normalize_rhythm_config(capped_payload)
        capped_state: dict = {}
        self.assertEqual(len(evaluate_rules(capped_cfg, replace(ctx, pressure_pct=80, working_generation_token="0:0"), capped_state)[0]), 1)
        evaluate_rules(capped_cfg, replace(ctx, pressure_pct=60, working_generation_token="1:1"), capped_state)
        self.assertEqual(len(evaluate_rules(capped_cfg, replace(ctx, pressure_pct=80, working_generation_token="1:1"), capped_state)[0]), 1)
        evaluate_rules(capped_cfg, replace(ctx, pressure_pct=60, working_generation_token="2:2"), capped_state)
        self.assertEqual(evaluate_rules(capped_cfg, replace(ctx, pressure_pct=80, working_generation_token="2:2"), capped_state)[1][0].reason, "turn_limit_reached")


if __name__ == "__main__":
    unittest.main()
