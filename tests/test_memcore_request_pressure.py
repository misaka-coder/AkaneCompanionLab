"""Real main request usage, stage-one card publication and scope/recovery boundaries."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from memcore.chat_compaction import paired_tool_boundary

from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.prompts.context.tool_catalog import _split_active_projection_turns
from companion_v01.tools.contracts import ToolExecutionResult
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, TOOL_SOURCE_FIELD
from companion_v01.tools.protocol.schema import build_openai_native_tool_from_spec
from services import provider_continuation as continuation
from tests import test_memcore_chat_prefix as fixtures


class RequestPressureHostTests(unittest.TestCase):
    scope = fixtures.PrefixManagerTests.scope
    setUp = fixtures.PrefixManagerTests.setUp
    tools = fixtures.PrefixManagerTests.tools
    context = fixtures.PrefixManagerTests.context

    def incoming_image(self):
        result = self.manager.record_material_reference(item={
            "attachment_id": "fixture-image", "attachment_handle": "att_fixture_image",
            "kind": "image", "filename": "fixture.png", "mime_type": "image/png", "file_status": "ready",
        }, timestamp=102, **self.scope)
        self.assertTrue(result["ok"], result)
        return result["source_id"]

    def compact(self, provider_profile="openai_chat"):
        receipt = self.manager.compact_due_sync(provider_profile=provider_profile, **self.scope)
        self.assertTrue(receipt["ok"], receipt)
        return receipt["stats"]

    def segments(self):
        return self.system.store.get_working_segments(namespace=self.system.namespace, provider_profile="openai_chat")

    def test_real_material_writer_and_request_capture_keep_prefix_and_private_state(self):
        self.llm.chat.model = "deepseek-fixture"
        self.llm.settings = replace(self.llm.settings, llm_thinking_mode="enabled")
        self.tools(identifier="before-image", body="first verified result")

        def capture_current():
            context, payloads = self.context()
            metadata = context["memcore_projection_read"]
            records = metadata["current_turn_messages"]
            prepared = [dict(record["payload"]) for record in records[1:] if record["turn_id"] == self.turn_id]
            for turn in prepared:
                if continuation.batch(turn):
                    turn["reasoning_content"] = "private continuation " + continuation.batch(turn)[0]["id"]
            projection = {**metadata, "active_turn_messages": payloads[1:],
                          "active_turn_message_source_ids": [record["source_ids"] for record in records[1:]]}
            payloads[1:] = _split_active_projection_turns(projection, prepared)
            return fixtures.measure_main(self, context, payloads)

        before = capture_current()
        image_id = self.incoming_image()
        with_image = capture_current()
        self.tools(identifier="after-image", body="next verified result")
        after = capture_current()
        messages = after.transport.payload["messages"]
        for earlier, later in ((before, with_image), (with_image, after)):
            frozen = earlier.transport.payload["messages"]
            self.assertEqual(later.transport.payload["messages"][:len(frozen)], frozen)
        self.assertEqual(sum(image_id in ids for ids in after.message_source_ids), 1)
        self.assertEqual(sum(bool(turn.get("reasoning_content")) for turn in messages), 2)
        self.assertNotIn("private continuation", str(after.messages))
        self.assertEqual(after.reported_input_tokens, 0)
        self.assertEqual(self.compact()["reason"], "awaiting_chat_input_usage")

    def test_stage_one_changes_only_tool_result_bodies_on_either_side_of_material(self):
        self.tools("before-image", "verified first output " * 800)
        image_id = self.incoming_image()
        self.tools("after-image", "verified second output " * 800)
        context, payloads = self.context()
        before = fixtures.measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
        frozen = deepcopy(before.transport.payload)
        before_entries = self.system.get_turn_entries(self.turn_id)
        first = self.compact()
        self.assertEqual(first["status"], "compacted", first)
        self.assertEqual(first["compaction_stage"], "tool_cards", first)
        self.assertEqual(first["tool_card_batch_count"], 2, first)
        self.assertGreater(first["estimated_tool_card_saved_tokens"], 0, first)
        self.llm._create_completion.assert_called_once()

        context, payloads = self.context()
        after = fixtures.measure_main(self, context, payloads)
        self.assertEqual(after.message_source_ids, before.message_source_ids)
        self.assertEqual(sum(image_id in ids for ids in after.message_source_ids), 1)
        self.assertTrue(paired_tool_boundary(after.messages))
        for old, new in zip(before.messages, after.messages, strict=True):
            if old["role"] == "tool":
                self.assertIn("[compact_reloadable]", new["content"])
                self.assertNotEqual(old["content"], new["content"])
                self.assertEqual({**new, "content": old["content"]}, old)
            else:
                self.assertEqual(old, new)
        self.assertEqual(after.projection_generations[0], before.projection_generations[0])
        self.assertGreater(after.projection_generations[1], before.projection_generations[1])
        self.assertEqual(before.transport.payload, frozen)
        self.assertEqual(self.system.get_turn_entries(self.turn_id), before_entries)

    def test_three_card_cycles_require_distinct_real_usage_in_the_same_open_turn(self):
        threshold = self.system.config.tool_card_input_token_trigger
        user_prompt = "Please develop fixture"
        previous = None
        for count in range(1, 4):
            with self.subTest(count=count):
                self.tools(str(count), f"verified output {count} " * 800)
                context, payloads = self.context()
                sent = fixtures.measure_main(self, context, payloads)
                self.assertEqual(sum("[compact_reloadable]" in str(message) for message in sent.messages), count - 1)
                self.assertIn(user_prompt, str(sent.messages))
                self.assertEqual(self.compact()["reason"], "awaiting_chat_input_usage")
                self.assertEqual(len(self.segments()), count - 1)
                if previous is not None:
                    fixtures.measure_main(self, context, payloads, tokens=170_000)
                    self.assertEqual(self.compact()["reason"], "below_history_input_threshold")
                measured = fixtures.measure_main(self, context, payloads, tokens=threshold)
                self.assertTrue(any(item.get("role") == "tool"
                                    and len(item["content"]) > 5_000
                                    and str(item["content"]).startswith(f"verified output {count} ")
                                    for item in measured.messages))
                receipt = self.compact()
                self.assertEqual(receipt["compaction_stage"], "tool_cards", receipt)
                self.assertEqual(receipt["tool_card_batch_count"], 1, receipt)
                self.assertEqual(self.compact()["reason"], "awaiting_current_projection_usage")
                self.assertEqual(len(self.segments()), count)
                if previous:
                    self.assertGreater(measured.projection_generations[1], previous.projection_generations[1])
                previous = measured
                self.assertEqual(self.llm._create_completion.call_count, count)

    def test_stage_two_waits_for_new_usage_of_actual_card_wire_and_keeps_open_evidence(self):
        source = fixtures.seed_closed_history(self)
        self.tools("open", "Actual in-progress tool output. " * 800)
        context, payloads = self.context(source)
        threshold = self.system.config.tool_card_input_token_trigger
        stale = fixtures.measure_main(self, context, payloads, tokens=threshold)
        stale_wire = deepcopy(stale.transport.payload)
        self.assertEqual(self.compact()["compaction_stage"], "tool_cards")
        self.assertEqual(self.compact()["reason"], "awaiting_current_projection_usage")
        self.assertEqual(self.compact("anthropic")["reason"], "awaiting_chat_input_usage")
        new_output = ("Newly paired output after card publication. " * 800).rstrip()
        self.tools("new-after-cards", new_output)
        context, payloads = self.context(source)
        unmeasured = fixtures.measure_main(self, context, payloads)
        self.assertIn("[compact_reloadable]", str(unmeasured.messages))
        self.assertTrue(any(message.get("content") == new_output for message in unmeasured.messages))
        self.assertEqual(self.compact()["status"], "not_due")
        self.llm._create_completion.assert_called_once()

        fresh = fixtures.measure_main(self, context, payloads, tokens=threshold)
        self.assertNotEqual(fresh.projection_generations, stale.projection_generations)
        self.llm._create_completion.return_value = fixtures.CompletionStream('{"diary_summary":"Verified older history"}')
        receipt = self.compact()
        self.assertEqual(receipt["status"], "compacted", receipt)
        self.assertEqual(receipt["compaction_stage"], "history", receipt)
        self.assertEqual(receipt["source_turn_count"], 5, receipt)
        self.assertEqual(self.llm._create_completion.call_count, 2)
        summary_wire = self.llm._create_completion.call_args.kwargs["payload"]["messages"]
        self.assertEqual(summary_wire[:-1], fresh.transport.payload["messages"][:len(summary_wire) - 1])
        # Post-cut tool appended after stage-two commit remains intact after the new summary.
        post_cut_output = "Post-cut output appended after stage-two summary."
        self.tools("after-stage-two", post_cut_output)
        visible = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertIn("tool-after-stage-two:tool_result", visible["source_ids"])
        self.assertNotIn("history-final-2", visible["source_ids"])
        _, tail = self.context(source)
        self.assertTrue(
            any(isinstance(message, dict) and message.get("content") == post_cut_output for message in tail)
        )
        self.assertEqual(stale.transport.payload, stale_wire)

    def test_pre_cut_mutation_during_summary_prevents_stale_publication(self):
        source = fixtures.seed_closed_history(self)
        context, payloads = self.context(source)
        measured = fixtures.measure_main(
            self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger,
            ephemeral_turns=[{"role": "user", "content": "Private runtime tail for the measured send", "_placement": "tail"}],
        )
        frozen = deepcopy(measured.transport.payload)
        self.assertIn("Private runtime tail for the measured send", str(frozen["messages"][-1]))
        in_flight = []

        def summarize(**kwargs):
            self.tools("new-during-summary", "A new tool completed during maintenance")
            with self.manager._store._lock:
                self.manager._store._conn.execute(
                    "UPDATE messages SET row_version = row_version + 1 WHERE source_id = 'history-final-0'"
                )
                self.manager._store._conn.commit()
            context, payloads = self.context(source)
            latest = fixtures.measure_main(self, context, payloads)
            in_flight.append((kwargs["payload"]["messages"], latest))
            return fixtures.CompletionStream('{"diary_summary":"An obsolete maintenance candidate"}')

        self.llm._create_completion.side_effect = summarize
        receipt = self.compact()
        self.assertEqual(receipt["status"], "stale_batch", receipt)
        self.assertEqual(receipt["reason"], "source_version_changed", receipt)
        self.assertEqual(receipt["summaries_created"], 0, receipt)
        self.llm._create_completion.assert_called_once()
        summary_wire, latest = in_flight[0]
        self.assertEqual(summary_wire[:-1], frozen["messages"][:len(summary_wire) - 1])
        self.assertNotIn("Private runtime tail for the measured send", str(summary_wire))
        self.assertIsNot(latest, measured)
        self.assertIs(self.system._compaction._chat_context, latest)
        self.assertEqual(measured.transport.payload, frozen)
        projection = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertIn("history-final-0", projection["source_ids"])
        self.assertIn("tool-new-during-summary:tool_result", projection["source_ids"])
        self.assertNotIn("An obsolete maintenance candidate", str(projection["messages"]))

    def test_background_history_uses_coalesced_usage_after_stale_tool_card_handoff(self):
        source = fixtures.seed_closed_history(self)
        self.tools("before-handoff", "Large corroborated result. " * 800)
        context, payloads = self.context(source)
        fixtures.measure_main(self, context, payloads, tokens=303_291)

        entered, release, finished = Event(), Event(), Event()
        self.addCleanup(release.set)
        calls = []

        def summarize(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                entered.set()
                self.assertTrue(release.wait(5))
                return fixtures.tool_card_handoff_stream()
            return fixtures.CompletionStream('{"diary_summary":"Verified history."}')

        def schedule():
            return self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)

        self.llm._create_completion.side_effect = summarize
        self.assertEqual(schedule()["status"], "scheduled")
        self.assertTrue(entered.wait(5))
        key = self.manager._compaction_namespace_key(self.system)
        first = self.manager._background_compactions[key]
        first.add_done_callback(lambda _: finished.set())

        reminder = self.manager.append_standalone_event(
            {"event_type": "execution_rhythm_reminder", "source": "host.execution_rhythm",
             "fields": {"rule_id": "fixture", "message": "Review the measured pressure."}},
            source_id="fixture-rhythm", turn_id=self.turn_id, timestamp=110, **self.scope,
        )
        self.assertTrue(reminder["ok"], reminder)
        self.tools("new-tail", "Small verified output added after the first measurement")
        context, payloads = self.context(source)
        latest = fixtures.measure_main(self, context, payloads, tokens=205_000)
        self.assertIn(("fixture-rhythm",), latest.message_source_ids)
        self.assertEqual(schedule()["status"], "coalesced")
        fixtures.complete_dialogue(self, source_id="reply-after-handoff", text="Task finished.", timestamp=111)
        self.assertEqual(schedule()["status"], "coalesced")

        release.set()
        self.assertTrue(finished.wait(5))
        stale = first.result()
        self.assertEqual((stale["status"], stale["reason"]), ("stale_batch", "tool_card_handoff_request_changed"), stale)
        with self.manager._jobs_condition:
            self.assertTrue(self.manager._jobs_condition.wait_for(
                lambda: key not in self.manager._background_compactions, timeout=5,
            ))
        self.assertGreaterEqual(len(calls), 2, "the coalesced receipt should drive follow-up maintenance")
        self.assertIn("Verified historical evidence 0", str(calls[-1]["payload"]["messages"]))
        self.assertEqual(self.segments(), [])

        source = fixtures.open_dialogue(self, source_id="after-history", text="Continue after compaction.",
                                        timestamp=112)
        context, payloads = self.context(source)
        after = fixtures.measure_main(self, context, payloads, tokens=154_312)
        self.assertEqual(after.projection_generations,
                         (latest.projection_generations[0] + 1, latest.projection_generations[1]))
        next_wire = str(after.transport.payload["messages"])
        self.assertIn("Verified history.", next_wire)
        self.assertIn("Task finished.", next_wire)
        self.assertNotIn("Verified historical evidence 0", next_wire)
        self.assertNotIn("[compact_reloadable]", next_wire)
        self.assertLess(len(next_wire), len(str(latest.transport.payload["messages"])))

    def test_mismatched_historical_tool_body_neither_cards_nor_allows_history(self):
        self.tools("old")
        context, payloads = self.context()
        fixtures.measure_main(self, context, payloads)
        fixtures.complete_dialogue(self, source_id="old-final", text="Old result verified", timestamp=102)
        source = fixtures.open_dialogue(self, source_id="next", text="Continue fixture", timestamp=103)
        source = fixtures.seed_closed_history(self, current_source_id=source)
        context, payloads = self.context(source)
        target = next(i for i, item in enumerate(context["history_turns"]) if item.get("tool_call_id") == "old")
        context["history_turns"][target] = {**context["history_turns"][target], "content": "Different body on wire"}
        measured = fixtures.measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
        self.assertTrue(any(item.get("content") == "Different body on wire" and "tool-old:tool_result" in ids
                            for item, ids in zip(measured.messages, measured.message_source_ids, strict=True)))
        self.assertEqual(self.compact()["reason"], "tool_card_batch_not_ready")
        self.assertEqual(self.segments(), [])
        self.llm._create_completion.assert_not_called()
        fresh_context, fresh_payloads = self.context(source)
        fixtures.measure_main(self, fresh_context, fresh_payloads, tokens=self.system.config.tool_card_input_token_trigger)
        receipt = self.compact()
        self.assertEqual((receipt["status"], receipt["compaction_stage"]), ("compacted", "tool_cards"), receipt)
        self.llm._create_completion.assert_called_once()

    def test_parallel_batch_cards_keep_progress_pairing_and_reasoning_transport_only(self):
        progress = self.manager.append_turn_intermediate(
            {"source_id": "parallel-progress", "content": "Checking two files in parallel.", "timestamp": 101},
            turn_id=self.turn_id, **self.scope,
        )
        self.assertTrue(progress["ok"], progress)
        batch = self.manager.record_tool_batch(
            turn_id=self.turn_id, exchanges=[{
                "tool_name": "lookup", "tool_call_id": name, "tool_input": {"q": name},
                "result": "parallel verified output " * 800, "source": "fixture", "timestamp": 101,
                "source_id_prefix": "tool-" + name, "result_status": "success",
            } for name in ("b", "c")], **self.scope,
        )
        self.assertTrue(batch["ok"], batch)
        context, payloads = self.context()
        mixed = next(message for message in payloads if len(message.get("tool_calls") or []) == 2)
        self.assertIn("Checking two files in parallel.", mixed["content"])
        before = fixtures.measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
        first = self.compact()
        self.assertEqual(first["compaction_stage"], "tool_cards", first)
        self.assertEqual(first["tool_card_batch_count"], 1, first)
        self.llm._create_completion.assert_called_once()

        self.tools("d", "Later verified output")
        projection = self.manager.build_open_turn_projection(
            turn_id=self.turn_id, provider_profile="openai_chat", **self.scope)
        prepared_history = []
        rebuilt = self.engine._append_tool_history_batch(
            tool_history_turns=prepared_history,
            items=[({"type": "lookup", TOOL_SOURCE_FIELD: NATIVE_OPENAI},
                    ToolExecutionResult(tool_type="lookup", followup_context="Later verified output"), "Later verified output")],
            trace_source_ids=[sid for row in projection["messages"] for sid in row["source_ids"] if sid.startswith("tool-d:")],
            provider_profile="openai_chat", memcore_turn_id=self.turn_id, current_user_source_id="input",
            native_reasoning_by_call_id={"b": "old private thought", "c": "old private thought", "d": "new private thought"},
            **self.scope,
        )
        self.assertTrue(rebuilt["ok"], rebuilt)
        self.assertTrue(paired_tool_boundary(prepared_history))
        old_batch = next(message for message in prepared_history if len(message.get("tool_calls") or []) == 2)
        self.assertEqual(continuation.public_message(old_batch),
                         next(message for message in before.messages if len(message.get("tool_calls") or []) == 2))
        self.assertEqual(old_batch["reasoning_content"], "old private thought")
        new_batch = next(message for message in prepared_history
                         if any(call["id"] == "d" for call in continuation.batch(message)))
        self.assertEqual(new_batch["reasoning_content"], "new private thought")
        self.assertNotIn("private thought", str(projection["messages"]))
        self.assertIn("Later verified output", str(prepared_history))
        self.assertEqual(sum("[compact_reloadable]" in str(item) for item in prepared_history), 2)

    def test_usage_callback_is_bound_to_exact_actual_request_not_last_global_metrics(self):
        context, payloads = self.context()
        receipts = []

        def late_response(**_kwargs):
            receipts.append(self.system._compaction._chat_context)
            self.tools("new", "Latest request tool output")
            newer_context, newer_payloads = self.context()
            with patch.object(self.llm, "_create_completion", return_value=fixtures.main_completion()):
                fixtures.send_main(self, newer_context, newer_payloads)
            receipts.append(self.system._compaction._chat_context)
            late = fixtures.main_completion(250_000)
            late.usage.prompt_tokens_details = NS(cached_tokens=249_000)
            return late

        with (patch.object(self.llm, "_create_completion", side_effect=late_response),
              patch.object(self.manager, "compact_due_background") as schedule):
            fixtures.send_main(self, context, payloads)
        older, latest = receipts
        self.assertIsNot(older, latest)
        self.assertIs(self.system._compaction._chat_context, latest)
        self.assertEqual(latest.reported_input_tokens, 0)
        self.assertNotIn("Latest request tool output", str(older.messages))
        self.assertIn("Latest request tool output", str(latest.messages))
        schedule.assert_not_called()
        self.assertEqual(self.compact()["reason"], "awaiting_chat_input_usage")

    def test_measured_usage_and_material_sources_do_not_cross_session_scope(self):
        self.tools("first")
        image_id = self.incoming_image()
        context, payloads = self.context()
        first_capture = fixtures.measure_main(self, context, payloads)
        other_scope = {**self.scope, "session_id": "another-fixture-session"}
        other_system = self.manager._get_system(**other_scope)
        with patch.multiple(self, scope=other_scope, system=other_system, turn_id=""):
            source = fixtures.open_dialogue(self, source_id="other-input", text="Other scope work", timestamp=105)
            self.tools("other")
            context, payloads = self.context(source)
            other = fixtures.measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
            self.assertFalse(any(image_id in ids for ids in other.message_source_ids))
            receipt = self.compact()
            self.assertEqual((receipt["status"], receipt["compaction_stage"]), ("compacted", "tool_cards"), receipt)
        self.assertIs(self.system._compaction._chat_context, first_capture)
        self.assertEqual(self.compact()["reason"], "awaiting_chat_input_usage")
        self.assertEqual(self.segments(), [])
        self.llm._create_completion.assert_called_once()

    def test_terminal_write_neither_cards_nor_refreshes_old_capture(self):
        self.tools()
        context, payloads = self.context()
        before = fixtures.measure_main(self, context, payloads)
        original = deepcopy(before.transport.payload)
        with patch.object(self.manager, "compact_due_background") as schedule:
            finished = self.engine._complete_memcore_input_turn(
                turn_id=self.turn_id, assistant_record={"source_id": "final", "content": "Delivered", "timestamp": 103},
                memory_metadata=None, provider_output_raw="Delivered", **self.scope,
            )
        self.assertTrue(finished["ok"], finished)
        schedule.assert_not_called()
        self.assertEqual(self.segments(), [])
        self.assertIs(self.system._compaction._chat_context, before)
        self.assertEqual(before.transport.payload, original)
        self.assertFalse(any("final" in ids for ids in before.message_source_ids))
        self.assertEqual(self.compact()["reason"], "awaiting_chat_input_usage")
        self.llm._create_completion.assert_not_called()

        new_source = fixtures.open_dialogue(self, source_id="next-input", text="Next fixture request", timestamp=104)
        context, payloads = self.context(new_source)
        after = fixtures.measure_main(self, context, payloads)
        self.assertIn(("final",), after.message_source_ids)
        self.assertIn(("tool-a:tool_result",), after.message_source_ids)
        self.assertNotIn("[compact_reloadable]", str(after.messages))
        self.assertIn("Delivered", str(after.messages))
        self.assertIn(("verified output " * 800).strip(), str(after.messages))


class RequestPressureRuntimeTests(unittest.TestCase):
    def test_hard_window_estimator_counts_native_tools_and_private_wire(self):
        llm = fixtures.runtime()
        assistant = {"role": "assistant", "tool_calls": [fixtures.call("a")],
                     "reasoning_content": "private reasoning " * 3000}
        messages = [{"role": "user", "content": "frozen request"}, assistant,
                    {"role": "tool", "tool_call_id": "a", "content": "done"}]
        payload = {"messages": messages, "tools": fixtures.TOOLS}
        before = deepcopy(payload)
        full = llm._estimate_prompt_payload_tokens(payload)
        public = {**payload, "messages": [continuation.public_message(m) for m in messages]}
        public_estimate = llm._estimate_prompt_payload_tokens(public)
        self.assertGreater(full, public_estimate + 10_000)
        self.assertGreater(public_estimate, llm._estimate_prompt_payload_tokens({"messages": public["messages"]}))
        llm.settings = replace(llm.settings, llm_auto_compact_token_limit=public_estimate)
        llm._enforce_prompt_token_limits(public)
        with self.assertRaisesRegex(ValueError, "llm_prompt_token_limit_exceeded"):
            llm._enforce_prompt_token_limits(payload)
        self.assertEqual(payload, before)
        llm._create_completion.assert_not_called()

    def test_production_catalog_reaches_transport_with_request_pressure_capture(self):
        tools = [build_openai_native_tool_from_spec(spec) for spec in TOOL_SPEC_BY_TYPE.values()]
        status_tool = next(tool for tool in tools if tool["function"]["name"] == "read_task_output")
        self.assertEqual(status_tool["function"]["parameters"]["properties"]["cursor"]["type"], ["string", "null"])
        for protocol in ("openai", "anthropic", "gemini", "responses"):
            with self.subTest(protocol=protocol):
                llm = fixtures.runtime(protocol)
                llm.settings = replace(llm.settings, llm_auto_compact_token_limit=0)
                observer = Mock(return_value={"ok": True})
                observer.capture_compaction_context = True
                llm._create_completion.return_value = fixtures.main_completion()
                result = llm._call_json_result(
                    bundle=llm.chat, system_prompt="stable", user_prompt="hello", fallback={},
                    temperature=0.1, prompt_cache_key="", native_tools=tools, request_observer=observer,
                )
                self.assertFalse(result.error, result.error)
                self.assertFalse(result.fallback_used)
                llm._create_completion.assert_called_once()
                observer.assert_called_once()
                captured = observer.call_args.args[0]["_compaction_request"]
                self.assertEqual(captured.payload, llm._create_completion.call_args.kwargs["payload"])
                self.assertGreater(llm._estimate_prompt_payload_tokens(captured.payload), 0)
                self.assertEqual(len(captured.payload["tools"]), len(tools))

    def test_hard_window_estimator_ignores_encoded_image_size_not_the_image(self):
        llm = fixtures.runtime()
        for shape in ("image_url", "input_image", "image", "inline_data"):
            with self.subTest(shape=shape):
                def estimate(size):
                    data = "A" * size
                    block = ({"type": shape, shape: {"url": "data:image/png;base64," + data}}
                             if shape != "inline_data" else {shape: {"data": data}})
                    return llm._estimate_prompt_payload_tokens({"messages": [{"role": "user", "content": [block]}]})
                self.assertEqual(estimate(100), estimate(100_000))
                self.assertGreater(estimate(100), llm._estimate_prompt_payload_tokens({"messages": [
                    {"role": "user", "content": []}]}))

    def test_legacy_folded_calls_do_not_regain_private_state_but_new_batch_does(self):
        a = {"role": "assistant", "tool_calls": [fixtures.call("a")]}
        b = {"role": "assistant", "tool_calls": [fixtures.call("b")]}
        material = {"role": "user", "content": "material new-image"}
        prepared = [dict(a, reasoning_content="old private thought"), dict(b, reasoning_content="new private thought"),
                    {"role": "user", "content": [{"type": "text", "text": "material new-image"},
                                                  {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]
        projection = {
            "active_turn_messages": [a, {"role": "tool", "tool_call_id": "a", "content": "card A"},
                                     {"role": "user", "content": "[working summary;] A verified"}, b, material],
            "active_turn_message_source_ids": [["a-call"], ["a-result"], ["a-call", "a-result"], ["b-call"], ["new-media"]],
            "current_turn_messages": [{"turn_id": "working.A", "source_ids": ["a-call", "a-result"]}],
        }
        turns = _split_active_projection_turns(projection, prepared)
        self.assertNotIn("reasoning_content", turns[0])
        self.assertEqual(turns[-2]["reasoning_content"], "new private thought")
        self.assertIn("data:image/png;base64,AAAA", str(turns[-1]))

    def test_stream_usage_reports_once_and_missing_usage_is_not_zero(self):
        llm = fixtures.runtime()
        llm._record_cache_metrics = Mock()
        report = Mock()
        source = llm._record_stream_cache_metrics(NS(usage={"prompt_tokens": 200}), {"usage": {"prompt_tokens": 150}},
                                                prompt_cache_key="fixture", model="fixture")
        llm._notify_input_usage(source, report)
        report.assert_called_once_with(200)
        llm._notify_input_usage({"usage": None}, report)
        report.assert_called_once()

    def test_process_recovery_does_not_abort_a_live_manager_namespace(self):
        with TemporaryDirectory() as tmp:
            options = dict(backend="memcore", storage_path=Path(tmp) / "memory.db", visible_scope="conversation",
                           enable_flavor=False, shadow_compare=False, llm=fixtures.runtime(),
                           embedding_provider=None, retrieval_mode="navigation")
            first = MemcoreManager(**options)
            second = MemcoreManager(**options)
            self.addCleanup(first.close)
            self.addCleanup(second.close)
            opened = first.begin_input_turn({"source_id": "live", "content": "live task", "timestamp": 1},
                                           **fixtures.PrefixManagerTests.scope)
            system = second._get_system(**fixtures.PrefixManagerTests.scope)
            self.assertEqual(str(system.store.get_turn(namespace=system.namespace, turn_id=opened["turn_id"]).status), "open")
            second.close()
            first.close()
            restored = MemcoreManager(**options)
            self.addCleanup(restored.close)
            # A read/hidden entry, before any new normal user turn, restores ownership.
            system = restored._get_system(**fixtures.PrefixManagerTests.scope)
            turn = system.store.get_turn(namespace=system.namespace, turn_id=opened["turn_id"])
            self.assertEqual(str(turn.status), "aborted")
            restored.close()


if __name__ == "__main__":
    unittest.main()
