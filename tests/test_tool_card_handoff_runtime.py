"""Closed-tool replay and level-one handoff, with real request/SQLite boundaries."""

from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from companion_v01.channels.protocol import ClientProtocolContext
from companion_v01.memcore_integration.projection.tool_reasoning import tool_reasoning_scope
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.prompts.context.composition import build_tool_card_handoff_turn
from companion_v01.prompts.context.memory_projection import _build_memcore_provider_history
from companion_v01.prompts.context.tool_catalog import _shape_capability_catalog_projection
from companion_v01.tools.contracts import ToolExecutionResult
from services import provider_continuation as continuation
from tests import test_memcore_chat_prefix as fixture


class ToolCardHandoffRuntimeTests(TestCase):
    scope = fixture.PrefixManagerTests.scope
    context = fixture.PrefixManagerTests.context
    thought = "private synthetic continuation block"
    long_result = "Synthetic verified source. " * 500
    handoff = "Verified the tool evidence; continue the task."

    def setUp(self):
        fixture.PrefixManagerTests.setUp(self)
        self.llm.chat.client.base_url = "https://opencode.ai/inference/go/v1"
        self.llm.chat = replace(self.llm.chat, model="deepseek-v4.1-flash")
        self.llm.settings = replace(self.llm.settings, llm_thinking_mode="enabled")
        self.sdk = Mock()
        self.llm.chat.client.chat = NS(completions=NS(create=self.sdk))
        self.llm._create_completion = LLMRuntime._create_completion.__get__(self.llm)

    def _tool_reply(self, *, finish="tool_calls", preface="", call_ids=("call_a",)):
        tool_calls = [
            NS(id=call_id, type="function", function=NS(
                name="lookup", arguments=json.dumps({"q": call_id.removeprefix("call_")}),
            )) for call_id in call_ids
        ]
        return NS(
            choices=[NS(
                message=NS(content=preface, reasoning_content=self.thought, tool_calls=tool_calls),
                finish_reason=finish,
            )],
            usage=None,
        )

    def _record_native_batch(self, *, finish="tool_calls", preface="", call_ids=("call_a",)):
        context, payloads = self.context()
        self.sdk.return_value = self._tool_reply(finish=finish, preface=preface, call_ids=call_ids)
        result = fixture.send_main(self, context, payloads)
        native = result.parsed["_native_tool_calls"]
        state = result.parsed.get(continuation.RESULT_FIELD)
        self.assertEqual([c["_tool_invocation_id"] for c in native], list(call_ids))
        self.assertEqual(bool(state and state.get("closed_reasoning_candidate")), finish == "tool_calls")
        if preface:
            self.assertEqual(result.parsed["speech"], preface)
            recorded = self.manager.append_turn_intermediate(
                {"source_id": "tool-preface", "content": preface, "timestamp": 101},
                turn_id=self.turn_id, **self.scope,
            )
            self.assertTrue(recorded["ok"], recorded)
        followups = []
        projected = []
        with (
            patch.object(self.engine, "_execute_tool_call_with_hooks", return_value=ToolExecutionResult(
                tool_type="lookup", followup_context=self.long_result,
            )),
            patch.object(self.engine, "_resolve_tool_handlers", return_value={}),
        ):
            results, _ = self.engine._execute_and_record_tool_batch(
                tool_calls=native, final_output={}, tool_results=[], tool_events=[], tool_followups=followups,
                tool_turns=[], recent_raw_for_turn=[], now_ts=101, current_user_source_id="input",
                client_context=ClientProtocolContext(), memory_exclude_source_ids=[], request_context={},
                tool_history_turns=projected, memcore_turn_id=self.turn_id,
                execution_target=fixture.ModelExecutionTarget(
                    role="chat", bundle=self.llm.chat, model=self.llm.chat.model, reason="fixture",
                ),
                native_reasoning_by_call_id=dict.fromkeys(call_ids, self.thought),
                provider_continuations=dict.fromkeys(call_ids, state) if state else {},
                **self.scope,
            )
        self.assertTrue(results)
        self.assertNotIn("_memcore_failure", results[0].state_updates)
        self.assertIn(self.thought, str(projected))  # Open tool loop is unchanged.
        # Freeze the provider-visible tool slots through the ordinary next request.
        context, payloads = self.context()
        self.sdk.return_value = fixture.main_completion()
        fixture.send_main(self, context, [payloads[0], *projected])
        open_wire = deepcopy(self.sdk.call_args.kwargs["messages"])
        self.assertEqual(self._assistant_call(open_wire)["reasoning_content"], self.thought)
        fixture.complete_dialogue(self, source_id="fixture-old-final", text="Completed the lookup.", timestamp=103)
        source = fixture.open_dialogue(self, source_id="new-input", text="Continue without re-running it.", timestamp=104)
        return source, open_wire

    def _send_next(self, source, *, usage=None, trimmed=False, with_tools=True):
        read = _build_memcore_provider_history(self.engine, current_source_id=source, chat_model_override="", **self.scope)
        self.assertTrue(read.get("ok"), read)
        context = {
            "system_prompt": "stable persona", "user_prompt": "Continue without re-running it.",
            "history_turns": read["history_turns"], "memcore_projection_read": read,
            "post_user_turns": read["active_turn_messages"],
            "prompt_cache_scope_hash": tool_reasoning_scope(**self.scope),
            "memcore_history_start_index": 0,
            "prompt_budget": {"trimmed_history_messages": int(trimmed)},
            "ephemeral_turns": [{"role": "user", "content": "request coordinates"}],
        }
        handoff = build_tool_card_handoff_turn(
            read, history_turns=read["history_turns"], post_user_turns=read["active_turn_messages"], history_start=0,
        ) if not trimmed else None
        if handoff:
            context["ephemeral_turns"].append(handoff)
        observer = self.engine._build_memcore_request_observer(
            generation_context=context, request_projection_state=None, **self.scope,
        )
        kwargs = self.engine._build_generation_base_request_kwargs(
            generation_context=context, request_projection_state=None, user_images=None,
            chat_model_override="", execution_target=None, prompt_cache_key="fixture:key",
            retry_note="", request_observer=observer,
        )
        self.sdk.return_value = fixture.main_completion(usage)
        with patch.object(self.manager, "compact_due_background"):
            result = self.llm.call_chat_json_result(**kwargs, native_tools=fixture.TOOLS if with_tools else [], fallback={})
        self.assertFalse(result.error, result.error)
        self.assertEqual(context["memcore_request_projection"]["status"], "recorded")
        wire = deepcopy(self.sdk.call_args.kwargs["messages"])
        snapshot = self.system._compaction._chat_context
        if snapshot is not None:
            self.assertNotIn("reasoning_content", str(snapshot.messages))
        self.assertNotIn(continuation.HISTORY_REASONING_FIELD, str(wire))
        return read, wire

    def _assistant_call(self, messages):
        return next(message for message in messages if message.get("tool_calls"))

    def test_lifting_the_catalog_preserves_the_handoff_and_replay_source_positions(self):
        catalog = "prompt-context:capability-catalog:0:base:catalog:scope:definition"
        groups = [["user"], [catalog], ["call"], ["result"], ["final"]]
        history = [
            {"role": "user", "content": "Original question."},
            {"role": "user", "content": "Stable catalog."},
            {"role": "assistant", "tool_calls": [fixture.call("lookup")]},
            {"role": "tool", "tool_call_id": "lookup", "content": "Result card."},
            {"role": "assistant", "content": "Finished."},
        ]
        projection = {
            "history_turns": history,
            "history_message_source_ids": groups,
            "history_tool_reasoning_metadata": [{"source_ids": group, "turn_id": "turn"} for group in groups],
            "retired_tool_reasoning_slots": frozenset({2}),
            "tool_card_handoff": self.handoff,
            "tool_card_handoff_after_source_ids": ("result",),
        }
        shaped, base = _shape_capability_catalog_projection(projection, compaction_generation=0)
        self.assertEqual(base, "Stable catalog.")
        self.assertEqual(shaped["history_turns"], [history[i] for i in (0, 2, 3, 4)])
        self.assertEqual([item["source_ids"] for item in shaped["history_tool_reasoning_metadata"]],
                         shaped["history_message_source_ids"])
        self.assertEqual(shaped["retired_tool_reasoning_slots"], frozenset({1}))
        handoff = build_tool_card_handoff_turn(
            shaped, history_turns=shaped["history_turns"], post_user_turns=[], history_start=0,
        )
        self.assertEqual(handoff["_after_history_index"], 3)

    def test_accepted_final_reply_replays_private_state_after_real_turn_close(self):
        context, payloads = self.context()
        raw = '{"speech":"Verified result."}'
        self.sdk.return_value = NS(choices=[NS(
            message=NS(content=raw, reasoning_content=self.thought),
            finish_reason="stop",
        )], usage=None)
        result = fixture.send_main(self, context, payloads)
        self.assertNotIn(self.thought, str(result.parsed))
        self.assertTrue(self.engine._finalize_memcore_input_turn_for_delivery(
            final_output=result.parsed, turn_id=self.turn_id,
            assistant_record={"source_id": "reply", "content": "Verified result.", "timestamp": 103},
            memory_metadata=None, provider_output_raw=result.raw_text, chat_model_override="",
            annotation_status="accepted_model", provider_continuation=result.provider_continuation,
            **self.scope,
        ))
        source = fixture.open_dialogue(self, source_id="follow-up", text="Continue.", timestamp=104)
        read, wire = self._send_next(source)
        final = next(message for message in wire if message.get("role") == "assistant")
        self.assertEqual(final["reasoning_content"], self.thought)
        self.assertNotIn(self.thought, str(read["history_turns"]))

    def test_prefaced_parallel_tool_batch_keeps_wire_prefix_across_turns(self):
        preface = "I will check both sources."
        source, open_wire = self._record_native_batch(preface=preface, call_ids=("call_a", "call_b"))
        read, closed_wire = self._send_next(source)
        history_call = self._assistant_call(read["history_turns"])
        position = read["history_turns"].index(history_call)
        group = read["history_tool_reasoning_metadata"][position]["source_ids"]
        self.assertIn("tool-preface", group)
        self.assertEqual(len(group), 3)
        self.assertEqual(self._assistant_call(open_wire)["content"], preface)
        self.assertEqual(self._assistant_call(closed_wire), self._assistant_call(open_wire))
        self.assertEqual(closed_wire[:len(open_wire)], open_wire)
        self.assertNotIn(self.thought, str(read["history_turns"]))

    def test_closed_batch_replays_until_real_level_one_then_keeps_handoff_only(self):
        source, _ = self._record_native_batch()
        read, before = self._send_next(source, usage=200_000)
        self.assertFalse(read["tool_card_handoff"])
        self.assertEqual(self._assistant_call(before)["reasoning_content"], self.thought)
        self.assertIn(self.long_result.strip(), str(before))

        self.sdk.return_value = fixture.tool_card_handoff_stream()
        count = self.sdk.call_count
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(result["stats"]["compaction_stage"], "tool_cards", result)
        self.assertEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(self.sdk.call_count, count + 1)
        stale = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(stale["stats"]["status"], "not_due", stale)
        self.assertEqual(self.sdk.call_count, count + 1)
        read, after = self._send_next(source, usage=180_000)
        published = self.handoff + (
            "\n\nFor verbatim tool evidence, use the source_id on the corresponding card with open_memory(view=content)."
        )
        self.assertEqual(read["tool_card_handoff"], published)
        self.assertNotIn("reasoning_content", self._assistant_call(after))
        self.assertIn("compact_reloadable", str(after))
        self.assertEqual(before[0], after[0])
        notes = [m for m in after if m.get("content", "").endswith(published)]
        self.assertEqual(len(notes), 1)
        fixture.PrefixManagerTests.tools(self, identifier="new_tool", body="Verified later tool result.")
        _, appended = self._send_next(source)
        self.assertEqual(appended[:len(after)], after)
        self.assertLess(appended.index(notes[0]), next(
            index for index, message in enumerate(appended) if message.get("tool_call_id") == "new_tool"
        ))
        fixture.complete_dialogue(self, source_id="later-final", text="Later result authorized.", timestamp=105)
        later_source = fixture.open_dialogue(self, source_id="next-user", text="Continue.", timestamp=106)
        later_read, later = self._send_next(later_source)
        self.assertEqual(later_read["tool_card_handoff_after_source_ids"], read["tool_card_handoff_after_source_ids"])
        self.assertEqual(later.count(notes[0]), 1)
        self.assertLess(later.index(notes[0]), next(
            index for index, message in enumerate(later) if message.get("tool_call_id") == "new_tool"
        ))
        self.assertIn("Completed the lookup.", str(after))
        self.assertIn("Continue without re-running it.", str(after))
        self.assertNotIn(self.handoff, str(read["history_turns"]))
        self.assertNotIn(self.thought, str(read["history_turns"]))

    def test_route_tools_budget_and_failed_handoff_do_not_fake_retirement(self):
        source, _ = self._record_native_batch()
        _, wire = self._send_next(source, with_tools=False)
        self.assertNotIn("reasoning_content", self._assistant_call(wire))
        _, wire = self._send_next(source, trimmed=True)
        self.assertNotIn("reasoning_content", self._assistant_call(wire))
        with patch.object(self.llm.chat.client, "base_url", "https://example.test/v1"):
            _, wire = self._send_next(source)
        self.assertNotIn("reasoning_content", self._assistant_call(wire))

        self._send_next(source, usage=200_000)
        self.sdk.return_value = fixture.CompletionStream('{"tool_card_handoff":""}')
        count = self.sdk.call_count
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertNotEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(result["stats"]["tool_card_failure_code"], "summary_missing", result)
        # Stage-one handoff fails then falls back once to stage-two history (2 bounded attempts).
        self.assertEqual(self.sdk.call_count, count + 2)
        self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(self.sdk.call_count, count + 2)
        read, wire = self._send_next(source)
        self.assertFalse(read["tool_card_handoff"])
        self.assertNotIn("compact_reloadable", str(wire))
        self.assertEqual(self._assistant_call(wire)["reasoning_content"], self.thought)

    def test_retired_tool_reasoning_slots_apply_even_without_ephemeral_handoff_turn(self):
        captured: dict[str, object] = {}

        class _OverlayProbe:
            def overlay(self, **kwargs):
                captured.update(kwargs)
                return kwargs["history"]

        self.engine.memcore_manager = NS(closed_tool_reasoning=_OverlayProbe())
        self.engine._build_generation_base_request_kwargs(
            generation_context={
                "system_prompt": "sys",
                "user_prompt": "hi",
                "history_turns": [
                    {"role": "user", "content": "q"},
                    {"role": "assistant", "tool_calls": [fixture.call("lookup")]},
                    {"role": "tool", "tool_call_id": "lookup", "content": "card"},
                ],
                "ephemeral_turns": [],
                "memcore_projection_read": {
                    "ok": True,
                    "history_tool_reasoning_metadata": [{"source_ids": ["u"]}, {"source_ids": ["c"]}, {"source_ids": ["r"]}],
                    "retired_tool_reasoning_slots": frozenset({1}),
                },
                "prompt_budget": {},
                "prompt_cache_scope_hash": "scope-hash",
                "memcore_history_start_index": 0,
            },
            request_projection_state=None,
            user_images=None,
            chat_model_override="",
            execution_target=None,
            prompt_cache_key="k",
            retry_note="",
            request_observer=None,
        )
        self.assertEqual(captured.get("retired_slots"), frozenset({1}))
