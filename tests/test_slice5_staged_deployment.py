"""Staged replay in isolated SQLite: old cards, new finals, and diagnostics."""

from __future__ import annotations

import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from companion_v01.memcore_integration.runtime import MemcoreManager
from tests.memcore_historical_projection_fixture import capture_test_chat_snapshot, seed_historical_settlement

SCOPE = {"profile_user_id": "stage-user-1", "session_id": "stage-session-1", "character_pack_id": "char"}
PROFILE = "openai_chat"
LONG_BODY = "网页正文 " + "记忆引擎上下文管理策略说明内容填充。" * 200


class _OfflineLLM:
    def call_memcore_json(self, **_kwargs):
        return {"diary_summary": "完成了检索。", "memory_title": "检索结果"}


class _FakeEmbedding:
    name = "hashed"
    version = "test"
    dimension = 8

    def embed_text(self, text: str) -> list[float]:
        return [0.0] * self.dimension


def _user_record(source_id: str, content: str) -> dict:
    return {"source_id": source_id, "content": content, "timestamp": int(time.time())}


def _exchange(tool_name: str, call_id: str, result: str, *, status: str = "success") -> dict:
    return {
        "tool_name": tool_name,
        "tool_call_id": call_id,
        "tool_input": {"query": call_id},
        "result": result,
        "source": "stage-source",
        "source_id_prefix": f"stage-{call_id}",
        "result_status": status,
    }


class _StagingFixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self._path = Path(temporary.name) / "stage.sqlite3"
        self.manager = self._make_manager()

    def _make_manager(self) -> MemcoreManager:
        manager = MemcoreManager(
            backend="memcore", storage_path=self._path, visible_scope="conversation",
            enable_flavor=False, shadow_compare=False, llm=_OfflineLLM(), embedding_provider=_FakeEmbedding(),
        )
        self.addCleanup(manager.close)
        return manager

    def _open(self, source_id: str, content: str) -> str:
        opened = self.manager.begin_input_turn(_user_record(source_id, content), **SCOPE)
        self.assertTrue(opened["ok"], opened)
        return opened["turn_id"]

    def _record(self, turn_id: str, exchanges: list[dict]) -> list[dict]:
        batch = self.manager.record_tool_batch(exchanges=exchanges, turn_id=turn_id, **SCOPE)
        self.assertTrue(batch["ok"], batch)
        return batch["exchanges"]

    def _complete(self, turn_id: str, content: str) -> None:
        # As in a real request, freeze the input and any tool batches before final.
        self._projection()
        completed = self.manager.complete_input_turn(
            turn_id=turn_id, assistant_record=_user_record(f"{turn_id}-final", content), memory_metadata={},
            provider_output_raw=content, provider_profile=PROFILE, provider_projection={"role": "assistant", "content": content},
            **SCOPE,
        )
        self.assertTrue(completed["ok"], completed)

    def _run_turn(self, label: str, exchanges: list[dict] | None = None, *, content: str = "查完了。") -> tuple[str, list[dict]]:
        turn_id = self._open(f"stage-{label}-u", f"帮我查一下 {label}")
        stored = self._record(turn_id, exchanges) if exchanges else []
        self._complete(turn_id, content)
        return turn_id, stored

    def _projection(self) -> dict:
        projection = self.manager.build_context_projection(provider_profile=PROFILE, **SCOPE)
        self.assertTrue(projection["ok"], projection)
        return projection

    def _tool_payloads(self, projection: dict) -> dict[str, str]:
        return {row["tool_call_id"]: row["content"] for row in projection["payloads"] if row.get("role") == "tool"}

    def _system(self):
        return self.manager._get_system(**SCOPE)

    def _read(self, source_id: str) -> str:
        readback = self.manager.open_memory(arguments={"memory_id": source_id, "view": "content", "detail": "full"}, **SCOPE)
        self.assertTrue(readback["ok"], readback)
        return readback["text"]


class StagedDeploymentTests(_StagingFixture):
    def test_historical_long_memory_result_is_compact_and_readable_back(self) -> None:
        turn_id, (observation,) = self._run_turn("ret", [_exchange("retrieve_memory", "call_ret", LONG_BODY)])
        source_id = observation["tool_result_source_id"]
        seed_historical_settlement(self._system(), turn_id=turn_id)

        projection = self._projection()
        self.assertTrue(projection["has_compact_history"])
        tools = self._tool_payloads(projection)
        self.assertEqual(set(tools), {"call_ret"})
        self.assertIn("[compact_reloadable]", tools["call_ret"])
        self.assertIn(f"source_id: {source_id}", tools["call_ret"])
        self.assertNotIn(LONG_BODY, tools["call_ret"])
        self.assertIn(LONG_BODY, self._read(source_id))

    def test_historical_parallel_web_search_preserves_both_pairs(self) -> None:
        turn_id, exchanges = self._run_turn("parallel", [
            _exchange("web_search", "call_a", LONG_BODY + "_A"),
            _exchange("web_search", "call_b", LONG_BODY + "_B"),
        ])
        seed_historical_settlement(self._system(), turn_id=turn_id)
        tools = self._tool_payloads(self._projection())
        self.assertEqual(set(tools), {"call_a", "call_b"})
        for call_id, observation, suffix in zip(("call_a", "call_b"), exchanges, ("_A", "_B"), strict=True):
            source_id = observation["tool_result_source_id"]
            self.assertIn("[compact_reloadable]", tools[call_id])
            self.assertIn(f"source_id: {source_id}", tools[call_id])
            self.assertIn(LONG_BODY + suffix, self._read(source_id))

    def test_failed_tool_keeps_terminal_status_and_never_fakes_success(self) -> None:
        turn_id, (observation,) = self._run_turn("error", [_exchange("web_search", "call_err", "超时", status="error")])
        tools = self._tool_payloads(self._projection())
        self.assertEqual(tools, {"call_err": "超时"})
        source_id = observation["tool_result_source_id"]
        stored = next(entry for entry in self._system().get_turn_entries(turn_id) if entry.source_id == source_id)
        self.assertEqual(stored.trace_metadata["status"], "error")

    def test_cross_turn_followup_reads_old_card_without_resettling_at_final(self) -> None:
        turn_id, (observation,) = self._run_turn("follow", [_exchange("web_search", "call_follow", LONG_BODY)])
        seed_historical_settlement(self._system(), turn_id=turn_id)
        old_card = self._tool_payloads(self._projection())["call_follow"]
        self.assertIn("[compact_reloadable]", old_card)
        followup = self._open("stage-followup-u", "刚才那个结果的第三段是什么？")
        readback = self._read(observation["tool_result_source_id"])
        self.assertIn(LONG_BODY, readback)
        self._record(followup, [_exchange("open_memory", "call_readback", readback)])
        active = self._tool_payloads(self._projection())
        self.assertEqual(active["call_follow"], old_card)
        self.assertIn(LONG_BODY, active["call_readback"])
        self.assertNotIn("[compact_reloadable]", active["call_readback"])

        self._complete(followup, "这一段是……")
        final = self._projection()
        self.assertTrue(final["has_compact_history"])
        self.assertEqual(self._tool_payloads(final), active)


class StagedObservabilityTests(_StagingFixture):
    def test_final_remains_full_without_reported_provider_usage(self) -> None:
        self._run_turn("unmeasured", [_exchange("web_search", "call_full", LONG_BODY)])
        projection = self._projection()
        self.assertFalse(projection["has_compact_history"])
        self.assertEqual(self._tool_payloads(projection), {"call_full": LONG_BODY})
        self.assertEqual(self._system().settlement_metrics(), [])

    def test_historical_settlement_metrics_report_saved_tokens_without_body(self) -> None:
        turn_id, _ = self._run_turn("metrics", [_exchange("web_search", "call_metric", LONG_BODY)])
        system = self._system()
        self.assertEqual(system.settlement_metrics(), [])
        seed_historical_settlement(system, turn_id=turn_id)
        self.manager.close()
        self.manager = self._make_manager()
        metric, = self._system().settlement_metrics()
        self.assertEqual(metric["settlement_status"], "settled")
        self.assertGreater(metric["saved_projected_tokens"], 0)
        self.assertGreater(metric["saved_ratio"], 0)
        self.assertNotIn(LONG_BODY, str(metric))

    def test_measured_history_accounting_counts_old_cards_not_raw_bodies(self) -> None:
        self.manager._memory_config = replace(self.manager._memory_config, compaction_request_mode="independent")
        turn_id, _ = self._run_turn("old", [_exchange("web_search", "call_old", LONG_BODY)],
            content="早先的结果整理已经完成。" * 60)
        self._run_turn("retained-one")
        self._run_turn("retained-two")
        system = self._system()
        full = system.build_context_projection(provider_profile=PROFILE)
        full_tokens = sum(system._compaction._count_projection_tokens(row) for row in full.messages)
        seed_historical_settlement(system, turn_id=turn_id)
        historical = system.build_context_projection(provider_profile=PROFILE)
        historical_tokens = sum(system._compaction._count_projection_tokens(row) for row in historical.messages)
        self.assertLess(historical_tokens, full_tokens)

        provider_total = system.config.tool_card_input_token_trigger
        capture_test_chat_snapshot(system, input_tokens=provider_total)
        compact = self.manager.compact_due_sync(provider_profile=PROFILE, **SCOPE)
        self.assertTrue(compact["ok"], compact)
        stats = compact["stats"]
        self.assertEqual(stats["status"], "compacted", stats)
        self.assertEqual(stats["compaction_stage"], "history")
        self.assertEqual(stats["reported_input_tokens"], provider_total)
        self.assertEqual(stats["before_raw_projected_tokens"], historical_tokens)
        self.assertLess(stats["after_raw_projected_tokens"], historical_tokens)


if __name__ == "__main__":
    unittest.main()
