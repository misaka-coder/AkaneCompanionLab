"""Isolated provider-boundary regressions; no model or production storage."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.engine import AkaneMemoryEngine
from companion_v01.prompts.context.memory_projection import _build_memcore_provider_history
from companion_v01.memcore_integration.runtime import MemcoreManager


class _NoModel:
    pass


class MemcoreRequestProjectionReplayTests(unittest.TestCase):
    scope = {"profile_user_id": "fixture-user", "session_id": "fixture-session", "character_pack_id": "fixture"}
    profile = "openai_chat"

    def setUp(self):
        self.temp = TemporaryDirectory(prefix="akane-projection-replay-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "memcore.db"
        self.manager = self.new_manager()
        opened = self.manager.begin_input_turn(
            {"source_id": "fixture-input", "content": "fixture stimulus", "timestamp": 100},
            external_event={"event_type": "job.succeeded", "source": "host.jobs", "data": {
                "job_id": "fixture-job", "status": "succeeded", "origin_turn_id": "fixture-origin"}}, **self.scope)
        self.assertTrue(opened["ok"], opened)
        self.turn_id = opened["turn_id"]

    def new_manager(self):
        manager = MemcoreManager(backend="memcore", storage_path=self.path, visible_scope="conversation",
            enable_flavor=True, shadow_compare=False, llm=_NoModel(), embedding_provider=None,
            retrieval_mode="navigation")
        self.addCleanup(manager.close)
        self.assertTrue(manager.available, manager._reason)
        return manager

    def projection(self, turn_id=None):
        result = self.manager.build_context_projection(provider_profile=self.profile, **self.scope)
        self.assertTrue(result["ok"], result)
        return [item for item in result["messages"] if item["turn_id"] == (turn_id or self.turn_id)]

    def observe(self, descriptors=None, actual=None, turn_id=None, observer=None, audit_tail=None):
        descriptors = self.projection(turn_id) if descriptors is None else deepcopy(descriptors)
        actual = [deepcopy(item["payload"]) for item in descriptors] if actual is None else deepcopy(actual)
        context = {"memcore_projection_read": {
            "current_turn_id": turn_id or self.turn_id, "current_turn_messages": descriptors}}
        if observer is None:
            engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
            engine.memcore_manager = self.manager
            engine.llm = SimpleNamespace(supports_request_observer=True)
            observer = engine._build_memcore_request_observer(generation_context=context, **self.scope)
        result = observer({"protocol": self.profile, "persistent_turn_messages": actual,
            "history_messages": actual, "audit_history_messages": [*actual, *(audit_tail or [])],
            "system_prefix": "fixture stable system", "tool_schema": [], "model_route": {"model": "fixture"}})
        return result, context, observer

    def audits(self, turn_id=None):
        system = self.manager._get_system(**self.scope)
        return self.manager._store.list_projection_audits(namespace=system.namespace,
            turn_id=turn_id or self.turn_id, provider_profile=self.profile)

    def snapshot(self):
        return [(item["projection_index"], item["projection_status"], item["projection_version"],
            tuple(item["source_ids"]), deepcopy(item["payload"]), item["payload_hash"]) for item in self.projection()]

    def freeze(self):
        descriptors = self.projection()
        actual = [deepcopy(item["payload"]) for item in descriptors]
        actual[0]["content"] = "fixture provider-visible stimulus"
        result, context, observer = self.observe(descriptors, actual)
        self.assertEqual(result["status"], "recorded", context)
        return actual, observer

    def complete(self):
        result = self.manager.complete_input_turn(turn_id=self.turn_id,
            assistant_record={"source_id": "fixture-final", "content": "fixture final", "timestamp": 102},
            memory_metadata={}, provider_output_raw='{"speech":"fixture final"}', provider_profile=self.profile,
            provider_projection={"role": "assistant", "content": "fixture final"}, **self.scope)
        self.assertTrue(result["ok"], result)

    def test_first_freeze_and_same_observer_retry_record_actual_request(self):
        actual, observer = self.freeze()
        first = self.snapshot()
        result, _, _ = self.observe(actual=actual, observer=observer,
            audit_tail=[{"role": "user", "content": "request-local retry only"}])
        self.assertEqual(result["status"], "recorded")
        self.assertEqual(self.snapshot(), first)
        self.assertEqual([audit.attempt for audit in self.audits()], [1, 2])
        self.assertNotEqual(self.audits()[0].history_hash, self.audits()[1].history_hash)

    def test_completed_notification_same_shape_replay_does_not_refreeze_final(self):
        # Production shape: one request-frozen stimulus plus one complete final.
        self.freeze()
        self.complete()
        before = self.snapshot()
        audit_count = len(self.audits())
        result, context, _ = self.observe()
        self.assertEqual(result["status"], "skipped", context)
        self.assertFalse(result["recorded"])
        self.assertEqual(result["reason"], "projection_turn_not_open")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), audit_count)
        self.assertNotIn("memcore_request_projection_failure", context)

    def record(self, descriptors, actual=None, **kwargs):
        actual = [deepcopy(item["payload"]) for item in descriptors] if actual is None else actual
        return self.manager.record_request_projection(turn_id=self.turn_id, provider_profile=self.profile,
            turn_messages=descriptors, history_messages=actual, **self.scope, **kwargs)

    def append_tool(self):
        result = self.manager.record_tool_batch(turn_id=self.turn_id, exchanges=[{
            "tool_name": "project_inspect", "tool_call_id": "fixture-call", "tool_input": {"path": "fixture.py"},
            "result": "fixture result", "source": "fixture", "timestamp": 101,
            "source_id_prefix": "fixture-tool", "result_status": "success"}], **self.scope)
        self.assertTrue(result["ok"], result)

    def test_real_context_surface_replays_completed_notification(self):
        self.freeze()
        self.complete()
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.memcore_manager = self.manager
        engine.llm = SimpleNamespace(supports_request_observer=True, chat_provider_protocol=lambda **_: "openai")
        with patch("config.MEMORY_BACKEND", "memcore"):
            projection = _build_memcore_provider_history(engine, current_source_id="fixture-input",
                chat_model_override="", **self.scope)
        self.assertTrue(projection["ok"], projection)
        self.assertEqual(len(projection["current_turn_messages"]), 2)
        result, context, _ = self.observe(projection["current_turn_messages"])
        self.assertEqual(result["status"], "skipped", context)
        self.assertEqual(context["memcore_request_projection"]["turn_status"], "closed")
        self.assertEqual(context["memcore_request_projection"]["recorded"], False)

    def test_interrupted_turn_after_manager_restore_keeps_evidence_read_only(self):
        self.freeze()
        frozen_user = self.snapshot()[0]
        self.append_tool()
        self.manager.close()
        self.manager = self.new_manager()
        restored = self.projection()
        self.assertEqual(len(restored), 3)
        result, _, _ = self.observe(restored)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.snapshot()[0], frozen_user)
        self.assertEqual([audit.attempt for audit in self.audits()], [1])
        system = self.manager._get_system(**self.scope)
        self.assertEqual(str(system.store.get_turn(namespace=system.namespace, turn_id=self.turn_id).status), "aborted")

    def test_closed_turn_after_manager_restore_is_read_only(self):
        self.freeze()
        self.complete()
        before = self.snapshot()
        self.manager.close()
        self.manager = self.new_manager()
        result, _, _ = self.observe()
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 1)

    def test_stop_before_first_freeze_then_restore_is_read_only(self):
        self.projection()
        aborted = self.manager.abort_input_turn(turn_id=self.turn_id, reason="user_stopped", **self.scope)
        self.assertTrue(aborted["ok"], aborted)
        before = self.snapshot()
        self.manager.close()
        self.manager = self.new_manager()
        result, context, _ = self.observe()
        self.assertEqual(result["status"], "skipped", context)
        self.assertEqual(result["turn_status"], "aborted")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 0)

    def test_stop_with_unfrozen_tool_suffix_does_not_promote_it(self):
        self.freeze()
        self.append_tool()
        self.manager.abort_input_turn(turn_id=self.turn_id, reason="user_stopped", **self.scope)
        before = self.snapshot()
        self.assertTrue(any(item[1] != "request_frozen" for item in before))
        result, _, _ = self.observe()
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 1)

    def test_cached_observer_after_completion_does_not_claim_new_audit(self):
        actual, observer = self.freeze()
        self.complete()
        before = self.snapshot()
        result, _, _ = self.observe(actual=actual, observer=observer)
        self.assertEqual(result["status"], "skipped")
        self.assertFalse(result["recorded"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 1)

    def test_multiple_requests_and_turns_keep_distinct_audits(self):
        self.freeze()
        self.complete()
        opened = self.manager.begin_input_turn(
            {"source_id": "fixture-input-2", "content": "second fixture", "timestamp": 103}, **self.scope)
        second_id = opened["turn_id"]
        second_messages = self.projection(second_id)
        for _ in range(2):
            result, _, _ = self.observe(second_messages, turn_id=second_id)
            self.assertEqual(result["status"], "recorded")
        for _ in range(2):
            result, _, _ = self.observe()
            self.assertEqual(result["status"], "skipped")
        self.assertEqual(len(self.audits()), 1)
        self.assertEqual([audit.attempt for audit in self.audits(second_id)], [1, 2])

    def test_changed_frozen_payload_is_still_a_real_immutable_conflict(self):
        self.freeze()
        before = self.snapshot()
        actual = [deepcopy(item["payload"]) for item in self.projection()]
        actual[0]["content"] = "illegal replacement of frozen input"
        result, context, _ = self.observe(actual=actual)
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(context["memcore_request_projection_failure"]["detail"], "projection_immutable_conflict")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 1)

    def test_terminal_payload_conflict_is_not_classified_as_replay(self):
        self.freeze()
        self.complete()
        before = self.snapshot()
        descriptors = self.projection()
        descriptors[-1]["payload"]["content"] = "illegal replacement of final"
        result = self.record(descriptors)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_immutable_conflict")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 1)

    def test_terminal_version_conflict_is_not_classified_as_replay(self):
        self.freeze()
        self.complete()
        before = self.snapshot()
        descriptors = self.projection()
        descriptors[0]["projection_version"] += 1
        result = self.record(descriptors)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_immutable_conflict")
        self.assertEqual(self.snapshot(), before)

    def test_terminal_status_conflict_is_not_classified_as_replay(self):
        self.freeze()
        self.complete()
        descriptors = self.projection()
        descriptors[0]["projection_status"] = "settled"
        result = self.record(descriptors)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_immutable_conflict")

    def test_terminal_actual_history_mismatch_is_not_classified_as_replay(self):
        self.freeze()
        self.complete()
        descriptors = self.projection()
        actual = [deepcopy(item["payload"]) for item in descriptors]
        actual[-1]["content"] = "different actual request"
        result = self.record(descriptors, actual)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_actual_history_mismatch")

    def test_terminal_invalid_request_indexes_are_not_classified_as_replay(self):
        self.freeze()
        self.complete()
        descriptors = self.projection()
        for indexes in ([1, 0], [0, 0], [0], [0, 2]):
            with self.subTest(indexes=indexes):
                result = self.record(descriptors, history_message_indexes=indexes)
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], "projection_actual_history_indexes_invalid")

    def test_terminal_source_mapping_conflict_is_not_classified_as_replay(self):
        self.freeze()
        self.complete()
        descriptors = self.projection()
        descriptors[-1]["source_ids"] = ["fixture-input"]
        result = self.record(descriptors)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_source_already_mapped")

    def test_stop_winning_atomic_commit_race_verifies_before_skipping(self):
        descriptors = self.projection()
        system = self.manager._get_system(**self.scope)
        original = system.record_request_projection

        def stop_then_record(**kwargs):
            system.abort_turn(self.turn_id, reason="user_stopped")
            return original(**kwargs)

        with patch.object(system, "record_request_projection", side_effect=stop_then_record):
            result = self.record(descriptors)
        self.assertEqual(result["status"], "skipped", result)
        self.assertEqual(result["turn_status"], "aborted")
        self.assertFalse(result["recorded"])
        self.assertEqual(len(self.audits()), 0)

    def test_stop_commit_race_with_changed_payload_still_fails(self):
        descriptors = self.projection()
        before = self.snapshot()
        actual = [deepcopy(item["payload"]) for item in descriptors]
        actual[0]["content"] = "not the persisted terminal payload"
        descriptors[0]["payload"] = actual[0]
        system = self.manager._get_system(**self.scope)
        original = system.record_request_projection

        def stop_then_record(**kwargs):
            system.abort_turn(self.turn_id, reason="user_stopped")
            return original(**kwargs)

        with patch.object(system, "record_request_projection", side_effect=stop_then_record):
            result = self.record(descriptors, actual)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_immutable_conflict")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 0)

    def test_other_namespace_cannot_skip_an_owned_terminal_projection(self):
        self.freeze()
        self.complete()
        before = self.snapshot()
        descriptors = self.projection()
        other_scope = {**self.scope, "session_id": "other-session"}
        result = self.manager.record_request_projection(turn_id=self.turn_id, provider_profile=self.profile,
            turn_messages=descriptors, history_messages=[item["payload"] for item in descriptors], **other_scope)
        self.assertFalse(result["ok"], result)
        self.assertNotEqual(result["status"], "skipped")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 1)

    def test_open_unfrozen_projection_version_conflict_is_not_overwritten(self):
        descriptors = self.projection()
        before = self.snapshot()
        descriptors[0]["projection_version"] += 1
        result = self.record(descriptors)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "projection_immutable_conflict")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.audits()), 0)

    def publish_tool_cards_and_close(self):
        from tests.test_memcore_chat_prefix import measure_main, runtime

        self.llm = runtime()
        self.llm.settings = replace(self.llm.settings, llm_auto_compact_token_limit=0)
        self.engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        self.engine.memcore_manager, self.engine.llm = self.manager, self.llm
        self.llm.supports_request_observer = True
        self.system = self.manager._get_system(**self.scope)
        exchanges = [
            {"tool_name": "lookup", "tool_call_id": f"parallel-{i}", "tool_input": {"q": f"item-{i}"},
             "result": (f"verified parallel observation {i} " * 600).strip(), "source": "fixture",
             "timestamp": 101, "source_id_prefix": f"parallel-{i}", "result_status": "success"}
            for i in range(2)
        ]
        appended = self.manager.record_tool_batch(turn_id=self.turn_id, exchanges=exchanges, **self.scope)
        self.assertTrue(appended["ok"], appended)

        def read_surface():
            with patch("config.MEMORY_BACKEND", "memcore"):
                result = _build_memcore_provider_history(
                    self.engine, current_source_id="fixture-input", chat_model_override="", **self.scope,
                )
            self.assertTrue(result["ok"], result)
            return result

        surface = read_surface()
        context = {"memcore_projection_read": surface, "history_turns": surface["history_turns"],
                   "memcore_history_start_index": 0}
        measured = measure_main(self, context, [m["payload"] for m in surface["current_turn_messages"]],
                               tokens=self.system.config.tool_card_input_token_trigger)
        self.assertEqual([item["content"] for item in measured.messages if item["role"] == "tool"],
                         [item["result"] for item in exchanges])
        self.system.config.compaction_request_mode = "independent"
        with patch.object(self.manager.llm, "call_memcore_json", create=True,
                          return_value={"tool_card_handoff": "Both parallel observations were verified."}) as summary:
            result = self.manager.compact_due_sync(provider_profile=self.profile, **self.scope)
        self.assertEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(result["stats"]["compaction_stage"], "tool_cards", result)
        self.assertEqual(result["stats"]["summary_request_mode"], "independent", result)
        summary.assert_called_once()
        self.llm._create_completion.assert_not_called()
        self.complete()

        messages = read_surface()["current_turn_messages"]
        self.assertEqual([m["payload"]["role"] for m in messages], ["user", "assistant", "tool", "tool", "assistant"])
        self.assertEqual([m["projection_index"] for m in messages], [0, 1, 2, 3, 4])
        self.assertEqual([m["turn_id"] for m in messages], [self.turn_id] * len(messages))
        self.assertEqual([m["projection_status"] for m in messages],
                         ["request_frozen", "request_frozen", "settled", "settled", "complete"])
        self.assertTrue(all("compact_reloadable" in m["payload"]["content"] for m in messages[2:4]))
        return messages, self.system

    def test_closed_turn_with_published_tool_cards_replays_the_original_slots_read_only(self):
        messages, system = self.publish_tool_cards_and_close()
        before = system.store.get_turn_projections(
            namespace=system.namespace, turn_id=self.turn_id, provider_profile=self.profile,
        )
        audits = self.audits()
        replayed, context, _ = self.observe(messages)
        self.assertTrue(replayed["ok"], context)
        self.assertEqual(replayed["status"], "skipped", context)
        self.assertFalse(replayed["recorded"])
        self.assertEqual(replayed["turn_status"], "closed")
        self.assertNotIn("memcore_request_projection_failure", context)
        # A replay of an earlier request need not include any later card batch.
        earlier = self.record(messages[:1])
        self.assertEqual(earlier["status"], "skipped", earlier)
        self.assertFalse(earlier["recorded"])
        self.assertEqual(self.audits(), audits)
        self.assertEqual(system.store.get_turn_projections(
            namespace=system.namespace, turn_id=self.turn_id, provider_profile=self.profile,
        ), before)

    def test_closed_turn_rejects_changed_or_partial_published_tool_card_batch_without_audit(self):
        messages, system = self.publish_tool_cards_and_close()
        before = system.store.get_turn_projections(
            namespace=system.namespace, turn_id=self.turn_id, provider_profile=self.profile,
        )
        audits = self.audits()

        changed_payload = deepcopy(messages)
        changed_payload[3]["payload"]["content"] += "\nchanged fixture text"
        wrong_slot = deepcopy(messages)
        wrong_slot[3]["projection_index"] = 2  # card-group ordinal, not the real slot
        implicit_slot = deepcopy(messages)
        implicit_slot[2]["projection_index"] = -1  # matches only if inferred from request ordinal
        wrong_source = deepcopy(messages)
        wrong_source[3]["source_ids"] = messages[2]["source_ids"]
        reordered_sources = deepcopy(messages)
        reordered_sources[1]["source_ids"].reverse()
        wrong_version = deepcopy(messages)
        wrong_version[3]["projection_version"] += 1
        wrong_status = deepcopy(messages)
        wrong_status[3]["projection_status"] = "complete"
        mixed_preimage = deepcopy(messages)
        mixed_preimage[3]["payload"] = deepcopy(before[3].payload)
        mixed_preimage[3]["projection_status"] = str(before[3].projection_status)
        changed_wire = [deepcopy(item["payload"]) for item in messages]
        changed_wire[3]["content"] += "\nnot what was declared"

        for kind, request in {
            "changed_payload": changed_payload,
            "wrong_slot": wrong_slot,
            "implicit_slot": implicit_slot,
            "wrong_source": wrong_source,
            "reordered_sources": reordered_sources,
            "wrong_version": wrong_version,
            "wrong_status": wrong_status,
            "mixed_preimage": mixed_preimage,
            "reordered_results": [*messages[:2], messages[3], messages[2], messages[4]],
            # No unfrozen final to conceal an accidental write in the underlying store.
            "missing_sibling_result": messages[:3],
            "bare_card": messages[2:3],
            "call_without_its_results": messages[1:2],
            "mismatched_actual_history": messages,
        }.items():
            with self.subTest(kind=kind):
                receipt = self.record(request, changed_wire if kind == "mismatched_actual_history" else None)
                self.assertFalse(receipt["ok"], receipt)
                self.assertEqual(receipt["status"], "failed", receipt)
                self.assertEqual(receipt["reason"], "projection_actual_history_mismatch"
                                 if kind == "mismatched_actual_history" else "projection_immutable_conflict", receipt)
                self.assertEqual(self.audits(), audits)
                self.assertEqual(system.store.get_turn_projections(
                    namespace=system.namespace, turn_id=self.turn_id, provider_profile=self.profile,
                ), before)

    def test_closed_turn_with_historical_overlay_replays_read_only_and_rejects_tampering(self):
        from memcore.compaction.models import WorkingSegmentInput

        self.freeze()
        result = self.manager.record_tool_batch(
            turn_id=self.turn_id,
            exchanges=[{
                "tool_name": "project_inspect", "tool_call_id": "fixture-long",
                "tool_input": {"path": "fixture.py"}, "result": "verified long output " * 400,
                "source": "fixture", "timestamp": 101, "source_id_prefix": "fixture-long",
                "result_status": "success",
            }],
            **self.scope,
        )
        self.assertTrue(result["ok"], result)
        system = self.manager._get_system(**self.scope)
        # Model an on-disk overlay from a version which condensed working turns.
        # Current finals and measured compaction must not be asked to generate it.
        source_projection = self.projection()
        stimulus, call, result = source_projection
        self.assertEqual([row["payload"]["role"] for row in source_projection], ["user", "assistant", "tool"])
        source_ids = {sid for row in source_projection for sid in row["source_ids"]}
        entries = [entry for entry in system.get_turn_entries(self.turn_id) if entry.source_id in source_ids]
        summary = (
            "[working summary; this turn's reasoning condensed, its tool trace above is kept, not a user message]\n"
            "Closed overlay verified."
        )
        written = system.store.commit_working_segments(
            namespace=system.namespace,
            provider_profile=self.profile,
            segments=(WorkingSegmentInput(
                turn_id=self.turn_id,
                source_versions=tuple((entry.source_id, entry.row_version) for entry in entries),
                projection_hashes=tuple(
                    (entry.source_id, tuple(row["payload_hash"] for row in source_projection
                                            if entry.source_id in row["source_ids"]))
                    for entry in entries
                ),
                messages=[
                    {"payload": call["payload"], "source_ids": call["source_ids"]},
                    {"payload": result["payload"], "source_ids": result["source_ids"]},
                    {"payload": {"role": "user", "content": summary}, "source_ids": stimulus["source_ids"]},
                ],
                policy="full_until_raw_compaction",
            ),),
        )
        self.assertEqual(written["status"], "committed", written)
        self.complete()

        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.memcore_manager = self.manager
        engine.llm = SimpleNamespace(supports_request_observer=True, chat_provider_protocol=lambda **_: "openai")
        with patch("config.MEMORY_BACKEND", "memcore"):
            projection = _build_memcore_provider_history(
                engine, current_source_id="fixture-input", chat_model_override="", **self.scope
            )
        self.assertTrue(projection["ok"], projection)
        messages = projection["current_turn_messages"]
        overlay = next(message for message in messages if message["payload"].get("content") == summary)
        self.assertEqual(overlay["source_ids"], stimulus["source_ids"])
        self.assertEqual(overlay["projection_status"], "settled")
        raw_rows = system.store.get_turn_projections(
            namespace=system.namespace, turn_id=self.turn_id, provider_profile=self.profile,
        )
        audit_count = len(self.audits())
        replayed, context, _ = self.observe(messages)
        self.assertEqual(replayed["status"], "skipped", context)
        self.assertFalse(replayed["recorded"])
        self.assertEqual(replayed["turn_status"], "closed")

        tampered = deepcopy(messages)
        changed = next(message for message in tampered if message["payload"].get("content") == summary)
        changed["payload"]["content"] += "\ntampered"
        bad = self.record(tampered)
        self.assertFalse(bad["ok"])
        self.assertIn(bad["reason"], {"projection_source_already_mapped", "projection_immutable_conflict"})
        self.assertEqual(len(self.audits()), audit_count)
        self.assertEqual(system.store.get_turn_projections(
            namespace=system.namespace, turn_id=self.turn_id, provider_profile=self.profile,
        ), raw_rows)

    def test_multimodal_user_turn_freezes_original_prompt_without_duplicating_image_labels(self):
        from companion_v01.model_runtime.runtime import LLMRuntime

        runtime = LLMRuntime.__new__(LLMRuntime)
        bundle = SimpleNamespace(
            client=SimpleNamespace(_akane_protocol="openai", base_url="https://gateway.example/v1"),
            model="gpt-6.2-sol",
        )
        engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        engine.memcore_manager = self.manager
        engine.llm = SimpleNamespace(supports_request_observer=True)
        image_items = [
            {"data_url": "data:image/png;base64,AAAA", "label": '【图片来源】handle="img_082"'},
            {"data_url": "data:image/png;base64,BBBB", "label": '【图片来源】handle="img_083"'},
        ]
        descriptors = self.projection()
        context = {
            "memcore_projection_read": {
                "current_turn_id": self.turn_id,
                "current_turn_messages": descriptors,
            }
        }
        state: dict[str, object] = {}
        observer = engine._build_memcore_request_observer(
            generation_context=context,
            request_projection_state=state,
            **self.scope,
        )

        # Round 1: build real multimodal completion payload and observe it.
        payload_r1 = runtime._build_completion_kwargs(
            bundle=bundle,
            system_prompt="stable system",
            user_prompt="请你看看这两张图",
            temperature=0.2,
            user_images=image_items,
        )
        self.assertEqual(payload_r1.current_user_prompt, "请你看看这两张图")
        runtime._observe_completion_request(
            bundle=bundle,
            payload=payload_r1,
            observer=observer,
            persistent_turn_messages=[
                dict(payload_r1["messages"][index]) for index in payload_r1.persistent_message_indexes
            ],
        )
        self.assertEqual(state.get("current_user_prompt"), "请你看看这两张图")
        self.assertNotIn("【图片来源】", str(state.get("current_user_prompt")))
        self.assertEqual(context["memcore_request_projection"]["status"], "recorded")

        # Record a tool exchange and run Round 2 reusing the frozen current_user_prompt.
        recorded = self.manager.record_tool_batch(
            turn_id=self.turn_id,
            exchanges=[{
                "tool_name": "project_inspect", "tool_call_id": "call_img_1",
                "tool_input": {"path": "README.md"}, "result": "ok",
                "source": "fixture", "timestamp": 101, "source_id_prefix": "img-tool",
                "result_status": "success",
            }],
            **self.scope,
        )
        self.assertTrue(recorded["ok"], recorded)
        descriptors_r2 = self.projection()
        context["memcore_projection_read"] = {
            "current_turn_id": self.turn_id,
            "current_turn_messages": descriptors_r2,
        }
        post_user_turns = [deepcopy(item["payload"]) for item in descriptors_r2[1:]]
        payload_r2 = runtime._build_completion_kwargs(
            bundle=bundle,
            system_prompt="stable system",
            user_prompt=str(state["current_user_prompt"]),
            temperature=0.2,
            user_images=image_items,
            post_user_turns=post_user_turns,
        )
        # Strict append-only: current user multimodal message must remain byte-identical across rounds.
        self.assertEqual(payload_r2["messages"][1], payload_r1["messages"][1])
        observer_r2 = engine._build_memcore_request_observer(
            generation_context=context,
            request_projection_state=state,
            **self.scope,
        )
        runtime._observe_completion_request(
            bundle=bundle,
            payload=payload_r2,
            observer=observer_r2,
            persistent_turn_messages=[
                dict(payload_r2["messages"][index]) for index in payload_r2.persistent_message_indexes
            ],
        )
        self.assertEqual(context["memcore_request_projection"]["status"], "recorded")
        self.assertEqual(state.get("current_user_prompt"), "请你看看这两张图")

        # Fallback path: _provider_message_text also stops before image blocks / synthetic image labels.
        self.assertEqual(
            engine._provider_message_text(payload_r1["messages"][1]["content"]),
            "请你看看这两张图",
        )


if __name__ == "__main__":
    unittest.main()
