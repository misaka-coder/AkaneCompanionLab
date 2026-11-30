"""Real request assembly/ledger integration without APIs or production databases."""

from __future__ import annotations
from companion_v01.prompts.contracts import ContextRequest

from concurrent.futures import Future
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import threading
import unittest
from unittest.mock import Mock, patch

from memcore import ChatContextSnapshot, LLMRequest, TaskType
from memcore.chat_compaction import ChatCompactionPrefix
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.prompts.context.tool_catalog import _overlay_ephemeral_provider_evidence
from companion_v01.agent.completions.tracking import HostCompletionWork
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.runtime import LLMRuntime
from companion_v01.model_runtime.contracts import ModelBundle, ModelExecutionTarget
from companion_v01.memcore_integration.adapters import build_akane_llm_client
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.model_runtime.calls.memory_prefix import CapturedCompletionRequest
from companion_v01.configuration.runtime import BotSettingsView
from services import provider_continuation as continuation
from services.internal_stream_observation import internal_stream_event
from services.gemini_native_client import _build_gemini_payload
from services.llm_client import _build_anthropic_payload


TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]


class CompletionStream:
    """Replayable normalized Chat chunks, with an explicit adapter terminal.

    Native protocol tests below mock the dispatch boundary after their wire
    adapter. Real raw-SSE completion is covered in test_memcore_stream_atomicity.
    """
    def __init__(self, content, *, finish_reason="stop"):
        self.content, self.finish_reason = content, finish_reason

    def __iter__(self):
        yield NS(choices=[NS(index=0, delta=NS(content=self.content), finish_reason=None)])
        yield NS(choices=[NS(index=0, delta=NS(content=None), finish_reason=self.finish_reason)])
        internal_stream_event("terminal")

    def close(self):
        internal_stream_event("closed")


def tool_card_handoff_stream():
    return CompletionStream('{"tool_card_handoff":"Verified the tool evidence; continue the task."}')


def runtime(protocol="openai"):
    llm = LLMRuntime.__new__(LLMRuntime)
    llm.settings = BotSettingsView(
        llm_context_window=300000,
        llm_auto_compact_token_limit=10,
        llm_chat_max_output_tokens=1024,
        prompt_cache_hints_enabled=True,
    )
    llm._metrics, llm._metrics_lock, llm._bundle_lock = {}, threading.RLock(), threading.RLock()
    client = NS(_akane_protocol=protocol, _akane_bundle_role="chat", base_url="https://example.test/v1")
    llm.chat = ModelBundle(client, "test-model")
    llm._record_prompt_audit_if_enabled = Mock()
    llm._record_responses_request_audit_if_enabled = Mock()
    llm._create_completion = Mock(
        return_value=CompletionStream('{"memo":"A completed; continue with B."}')
    )
    return llm


def prefix(captured, *, start=1, end=None, purpose="working"):
    messages = tuple(captured.public_messages())
    boundary = end or len(messages)
    groups = tuple((f"fixture-source-{i}",) if start <= i < boundary else () for i in range(len(messages)))
    snapshot = ChatContextSnapshot("openai_chat", messages, groups, captured)
    return ChatCompactionPrefix(snapshot, start, boundary, purpose)


def call(identifier="a", content="x"):
    return {
        "id": identifier,
        "type": "function",
        "function": {"name": "lookup", "arguments": '{"q":"' + content + '"}'},
    }


def send_main(test, context, payloads, *, stream=False, request_projection_state=None, **overrides):
    """Dispatch an ordinary request with the projection actually read for this wire."""
    observer = test.engine._build_memcore_request_observer(
        generation_context=context, request_projection_state=request_projection_state, **test.scope,
    )
    arguments = {
        "system_prompt": "stable persona", "user_prompt": payloads[0]["content"],
        "history_turns": context["history_turns"], "post_user_turns": payloads[1:],
        "native_tools": TOOLS, "prompt_cache_key": "fixture:key", "fallback": {},
        "request_observer": observer, **overrides,
    }
    if stream:
        events = test.llm.stream_chat_json(**arguments)
        try:
            while True:
                next(events)
        except StopIteration as stopped:
            result = stopped.value
    else:
        result = test.llm.call_chat_json_result(**arguments)
    test.assertFalse(result.error, result.error)
    test.assertEqual(context["memcore_request_projection"]["status"], "recorded")
    return result


def main_completion(tokens=None):
    usage = None if tokens is None else NS(prompt_tokens=tokens, completion_tokens=9, total_tokens=tokens + 9)
    return NS(
        choices=[NS(message=NS(content='{"speech":"Fixture probe."}'), finish_reason="stop")],
        usage=usage, raw_response=NS(status="completed"),
    )


def measure_main(test, context, payloads, *, tokens=None, **kwargs):
    """Send a real assembled request through the fixture dispatch; drive scheduling separately."""
    with (
        patch.object(test.llm, "_create_completion", return_value=main_completion(tokens)) as dispatch,
        patch.object(test.manager, "compact_due_background") as schedule,
    ):
        send_main(test, context, payloads, **kwargs)
    dispatch.assert_called_once()
    snapshot = test.system._compaction._chat_context
    test.assertIsNotNone(snapshot, context)
    test.assertEqual(snapshot.reported_input_tokens, tokens or 0)
    if tokens is None:
        schedule.assert_not_called()
    else:
        schedule.assert_called_once_with(provider_profile=snapshot.provider_profile, **test.scope)
    return snapshot


def complete_dialogue(test, *, source_id, text, timestamp, provider_profile="openai_chat"):
    text = text.strip()
    result = test.manager.complete_input_turn(
        turn_id=test.turn_id,
        assistant_record={"source_id": source_id, "content": text, "timestamp": timestamp},
        memory_metadata=None, provider_output_raw=text, provider_profile=provider_profile,
        provider_projection={"role": "assistant", "content": text}, **test.scope,
    )
    test.assertTrue(result["ok"], result)
    return result


def open_dialogue(test, *, source_id, text, timestamp):
    result = test.manager.begin_input_turn(
        {"source_id": source_id, "content": text, "timestamp": timestamp}, **test.scope,
    )
    test.assertTrue(result["ok"], result)
    test.turn_id = result["turn_id"]
    return source_id


def seed_closed_history(test, *, current_source_id="input", provider_profile="openai_chat"):
    """Leave an eligible closed prefix, two recent verbatim turns, and an open probe."""
    source = current_source_id
    for index in range(4):
        context, payloads = test.context(source, provider_profile=provider_profile)
        current = {"role": "user", "content": payloads[0]["content"].strip()}
        receipt = test.manager.record_request_projection(
            turn_id=test.turn_id, provider_profile=provider_profile,
            turn_messages=[{**context["memcore_projection_read"]["current_turn_messages"][0], "payload": current}],
            history_messages=[current], **test.scope,
        )
        test.assertEqual(receipt["status"], "recorded", receipt)
        complete_dialogue(
            test, source_id=f"history-final-{index}", timestamp=101 + 2 * index,
            text=f"Verified historical evidence {index}. " * (170 if index < 2 else 1),
            provider_profile=provider_profile,
        )
        source = open_dialogue(
            test, source_id=f"history-input-{index}", timestamp=102 + 2 * index,
            text=f"Continue from history {index}.",
        )
    return source


def measure_history_fixture(test, *, provider_profile="openai_chat", background=None, bundle=None):
    """Seed an already measured view for tests of the maintenance adapter/lifecycle.

    The real chat observer and its source/usage binding are tested separately.
    Here a frozen provider request stands in for an already completed main send.
    """
    projection = test.manager.build_context_projection(provider_profile=provider_profile, **test.scope)
    test.assertTrue(projection["ok"], projection)
    bundle = bundle or test.llm.chat
    messages = [{"role": "system", "content": "stable persona"}]
    groups = [()]
    if background:
        messages.append({"role": "user", "content": background})
        groups.append(())
    for row in projection["messages"]:
        payload = test.llm._normalize_post_user_turn_for_payload(row["payload"], bundle=bundle)
        test.assertIsNotNone(payload, row["source_ids"])
        messages.append(payload)
        groups.append(tuple(row["source_ids"]))
    captured = CapturedCompletionRequest.capture(bundle, {
        "model": bundle.model, "messages": messages, "tools": deepcopy(TOOLS),
        "prompt_cache_key": "fixture:key", "temperature": 0.1, "max_tokens": 1024,
    }, context_window=test.llm.settings.llm_context_window)
    snapshot = ChatContextSnapshot(
        provider_profile, tuple(captured.public_messages()), tuple(groups), captured,
        projection_generations=(projection["compaction_generation"], projection["projection_generation"]),
    )
    test.system.capture_chat_context(snapshot)
    test.assertTrue(test.system.report_chat_input_usage(snapshot, test.system.config.tool_card_input_token_trigger))
    return snapshot


class PrefixRuntimeTests(unittest.TestCase):
    def test_frozen_route_controls_tools_and_cache_key_survive_live_settings_change(self):
        llm = runtime()
        payload = {
            "model": "test-model",
            "messages": [
                {"role": "system", "content": "stable"},
                {"role": "user", "content": "A"},
                {"role": "assistant", "content": "answer A"},
                {"role": "user", "content": "new B"},
            ],
            "tools": deepcopy(TOOLS),
            "tool_choice": "auto",
            "extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
            "prompt_cache_key": "stable-user-key",
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        captured = CapturedCompletionRequest.capture(llm.chat, payload, context_window=300000)
        original = deepcopy(captured.payload)
        llm.chat.model = "changed-model"
        llm.settings = replace(llm.settings, llm_context_window=1, llm_chat_reasoning_effort="max")
        payload["tools"].clear()
        value = llm.call_memcore_prefix_json(
            chat_prefix=prefix(captured, end=3), contract='JSON {"memo":"..."}', fallback={}
        )
        self.assertIn("memo", value)
        sent = llm._create_completion.call_args.kwargs
        self.assertEqual(sent["bundle"].model, "test-model")
        self.assertEqual(sent["payload"]["messages"][:-1], original["messages"][:3])
        self.assertEqual(sent["payload"]["tools"], TOOLS)
        self.assertEqual(sent["payload"]["extra_body"], original["extra_body"])
        self.assertEqual(sent["payload"]["prompt_cache_key"], original["prompt_cache_key"])
        self.assertEqual(sent["payload"]["tool_choice"], "none")
        self.assertIs(sent["payload"]["stream"], True)
        self.assertEqual(captured.payload, original)
        self.assertEqual(llm._metrics["memcore_prefix_calls"], 1)
        self.assertEqual(llm._metrics["memcore_internal_requests"], 1)
        self.assertEqual(llm._metrics["memcore_body_events"], 1)
        self.assertTrue(all(key.startswith("memcore_") for key in llm._metrics), llm._metrics)

    def test_adapter_never_switches_to_dedicated_summary_route_after_prefix_failure(self):
        llm = NS(call_memcore_prefix_json=Mock(side_effect=ValueError("503")), call_memcore_json=Mock())
        result = build_akane_llm_client(llm).call(
            LLMRequest(
                TaskType.SUMMARY,
                "contract",
                "independent source",
                max_retries=0,
                fallback={},
                chat_prefix=prefix(
                    CapturedCompletionRequest.capture(
                        runtime().chat,
                        {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "A"}]},
                    )
                ),
            )
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "503")
        llm.call_memcore_json.assert_not_called()

    def test_freezing_existing_request_has_no_provider_or_audit_side_effects(self):
        llm = runtime()
        capture = CapturedCompletionRequest.capture(
            llm.chat, {"messages": [{"role": "user", "content": "A"}], "tools": TOOLS, "prompt_cache_key": "same-key"},
        )
        self.assertTrue(capture.payload["tools"])
        llm._create_completion.assert_not_called()
        llm._record_prompt_audit_if_enabled.assert_not_called()
        self.assertEqual(llm._metrics, {})

    def test_physical_limit_and_invalid_json_preserve_failure(self):
        llm = runtime()
        captured = CapturedCompletionRequest.capture(
            llm.chat, {"messages": [{"role": "user", "content": "long " * 100}]}, context_window=1
        )
        with self.assertRaisesRegex(ValueError, "context_window"):
            llm.call_memcore_prefix_json(chat_prefix=prefix(captured, start=0), contract="JSON", fallback={})
        llm._create_completion.assert_not_called()
        captured = CapturedCompletionRequest.capture(llm.chat, {"messages": [{"role": "user", "content": "A"}]})
        for content, reason in (("not JSON", "invalid_json"), ('{"summary":"x"}', "truncated")):
            llm._create_completion.return_value = CompletionStream(
                content, finish_reason="length" if reason == "truncated" else "stop"
            )
            with self.assertRaisesRegex(ValueError, reason):
                llm.call_memcore_prefix_json(chat_prefix=prefix(captured, start=0), contract="JSON", fallback={})

    def test_fresh_prefix_replays_only_matching_ephemeral_native_signatures(self):
        for protocol in ("gemini", "responses", "anthropic"):
            with self.subTest(protocol=protocol):
                llm = runtime(protocol)
                if protocol == "anthropic":
                    durable = {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "b", "name": "lookup", "input": {"q": "x"}}],
                    }
                    result = {
                        "role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": "b", "content": "done"}],
                    }
                    wire_data = [
                        {"type": "thinking", "thinking": "private", "signature": "signature-b"},
                        *durable["content"],
                    ]
                else:
                    durable = {"role": "assistant", "tool_calls": [call("b")]}
                    result = {"role": "tool", "tool_call_id": "b", "content": "done"}
                    wire_data = (
                        [
                            {
                                "functionCall": {"id": "b", "name": "lookup", "args": {"q": "x"}},
                                "thoughtSignature": "signature-b",
                            }
                        ]
                        if protocol == "gemini"
                        else [
                            {"type": "reasoning", "id": "reason-b", "encrypted_content": "signature-b"},
                            {"type": "function_call", "call_id": "b", "name": "lookup", "arguments": '{"q":"x"}'},
                        ]
                    )
                carrier = {
                    "route": continuation.route(llm.chat),
                    "calls": continuation.batch(durable),
                    "data": {protocol: wire_data},
                }
                prepared = [
                    {"role": "assistant", "tool_calls": [call("a")]},
                    {"role": "tool", "tool_call_id": "a", "content": "old body"},
                    continuation.overlay(durable, {"b": carrier}),
                    result,
                ]
                carded = deepcopy(result)
                if protocol == "anthropic":
                    carded["content"][0]["content"] = "compact_reloadable result b"
                else:
                    carded["content"] = "compact_reloadable result b"
                authoritative = [
                    {"role": "user", "content": "Earlier dialogue summarized."}, durable, carded,
                    {"role": "assistant", "content": "final verified"},
                ]

                def capture(messages):
                    overlaid = _overlay_ephemeral_provider_evidence(messages, prepared, allow_folded_history=True)
                    payload = llm._build_completion_kwargs(
                        bundle=llm.chat, system_prompt="stable", user_prompt="task", temperature=0.1,
                        native_tools=TOOLS, post_user_turns=overlaid, validate_budget=False,
                    )
                    return CapturedCompletionRequest.capture(llm.chat, payload)

                captured = capture(authoritative)
                llm.call_memcore_prefix_json(chat_prefix=prefix(captured), contract="JSON summary", fallback={})
                sent = llm._create_completion.call_args.kwargs["payload"]
                wire = (
                    _build_gemini_payload(sent)
                    if protocol == "gemini"
                    else _build_anthropic_payload(sent)
                    if protocol == "anthropic"
                    else llm._responses_payload_from_chat(sent)
                )
                self.assertIn("signature-b", str(wire))
                self.assertNotIn("old body", str(wire))
                self.assertNotIn("signature-b", str(captured.public_messages()))
                self.assertIn("final verified", str(sent))
                self.assertIn("compact_reloadable result b", str(sent))
                changed = deepcopy(authoritative)
                signed_call = changed[1]
                if protocol == "anthropic":
                    signed_call["content"][0]["input"]["q"] = "changed argument"
                else:
                    signed_call["tool_calls"][0]["function"]["arguments"] = '{"q":"changed argument"}'
                with self.assertRaisesRegex(continuation.ProviderContinuationError, "provider_continuation_batch_changed"):
                    capture(changed)
                llm._create_completion.assert_called_once()


class PrefixManagerTests(unittest.TestCase):
    scope = {"profile_user_id": "fixture-user", "session_id": "fixture-session", "character_pack_id": "fixture"}

    def setUp(self):
        self.temp = TemporaryDirectory(prefix="akane-prefix-")
        self.addCleanup(self.temp.cleanup)
        self.mode = patch("config.MEMCORE_COMPACTION_REQUEST_MODE", "chat_prefix")
        self.mode.start()
        self.addCleanup(self.mode.stop)
        self.llm = runtime()
        self.llm.settings = replace(self.llm.settings, llm_auto_compact_token_limit=0)
        self.llm._create_completion.return_value = tool_card_handoff_stream()
        self.manager = MemcoreManager(
            backend="memcore",
            storage_path=Path(self.temp.name) / "memory.db",
            visible_scope="conversation",
            enable_flavor=True,
            shadow_compare=False,
            llm=self.llm,
            embedding_provider=None,
            retrieval_mode="navigation",
        )
        self.addCleanup(self.manager.close)
        self.assertTrue(self.manager.available, self.manager._reason)
        self.engine = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
        self.engine.memcore_manager, self.engine.llm = self.manager, self.llm
        self.llm.supports_request_observer = True
        opened = self.manager.begin_input_turn(
            {"source_id": "input", "content": "Please develop fixture", "timestamp": 100}, **self.scope
        )
        self.turn_id = opened["turn_id"]
        self.system = self.manager._get_system(**self.scope)

    def tools(self, identifier="a", body=None, scope=None, turn_id=None):
        result = self.manager.record_tool_batch(
            turn_id=turn_id or self.turn_id,
            exchanges=[
                {
                    "tool_name": "lookup",
                    "tool_call_id": identifier,
                    "tool_input": {"q": identifier},
                    "result": body or ("verified output " * 800),
                    "source": "fixture",
                    "timestamp": 101,
                    "source_id_prefix": "tool-" + identifier,
                    "result_status": "success",
                }
            ],
            **(scope or self.scope),
        )
        self.assertTrue(result["ok"], result)

    def context(self, current_source_id="input", *, provider_profile="openai_chat"):
        surface = self.manager.build_context_surface(
            provider_profile=provider_profile, current_source_id=current_source_id, **self.scope
        )
        self.assertTrue(surface["ok"], surface)
        metadata = surface["message_projection_metadata"]
        history = surface["history_messages"]
        payloads = [surface["current_message"], *surface["active_turn_messages"]]
        context = {
            "history_turns": history,
            "memcore_history_start_index": 0,
            "memcore_projection_read": {
                "provider_profile": surface["provider_profile"],
                "compaction_generation": surface["compaction_generation"],
                "projection_generation": surface["projection_generation"],
                "current_turn_id": self.turn_id,
                "history_message_source_ids": [meta["source_ids"] for meta in metadata[: len(history)]],
                "current_turn_messages": [
                    {**meta, "payload": payload} for meta, payload in zip(metadata[len(history) :], payloads)
                ],
            },
        }
        return context, payloads

    def capture(self, context, payloads, **kwargs):
        """Return the DTO from an ordinary observed fixture send with no usage."""
        return measure_main(self, context, payloads, **kwargs).transport

    def terminal_summary_response(self):
        return CompletionStream('{"diary_summary":"fixture verified"}')

    def test_missing_usage_and_final_write_cannot_admit_history_compaction(self):
        source = seed_closed_history(self)
        context, payloads = self.context(source)
        snapshot = measure_main(self, context, payloads)
        self.assertEqual(snapshot.reported_input_tokens, 0)
        with patch.object(self.manager, "compact_due_background") as schedule:
            completed = self.engine._complete_memcore_input_turn(
                turn_id=self.turn_id,
                assistant_record={"source_id": "probe-final", "content": "probe delivered", "timestamp": 112},
                memory_metadata=None, provider_output_raw="probe delivered", **self.scope,
            )
        self.assertTrue(completed["ok"], completed)
        schedule.assert_not_called()
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(result["stats"]["status"], "not_due", result)
        self.assertEqual(result["stats"]["reason"], "awaiting_chat_input_usage", result)
        self.assertEqual(self.wait_for_compaction(), [])
        self.llm._create_completion.assert_not_called()

    def wait_for_compaction(self, system=None):
        target = system or self.system
        key = self.manager._compaction_namespace_key(target)
        # Follow coalesced maintenance to quiescence, never ask for another
        # sync compaction merely to make an immediate-terminal test pass.
        with self.manager._jobs_condition:
            ready = self.manager._jobs_condition.wait_for(
                lambda: key not in self.manager._background_compactions,
                timeout=5,
            )
        self.assertTrue(ready, "fixture compaction did not finish")
        return target.store.get_visible_episodic_summaries(
            namespace=target.namespace, limit=10, cross_conversation=False
        )

    def test_history_uses_frozen_prefix_route_and_marks_unmapped_background(self):
        seed_closed_history(self)
        measured = measure_history_fixture(self, background="fixture transient render evidence")
        captured = measured.transport
        original = deepcopy(captured.payload)
        self.llm.chat.model = "new-live-model"
        self.llm.settings = replace(self.llm.settings, llm_context_window=1, llm_chat_reasoning_effort="max")
        self.llm._create_completion.return_value = self.terminal_summary_response()
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(result["stats"]["compaction_stage"], "history", result)
        self.assertEqual(result["stats"]["source_turn_count"], 4, result)
        self.llm._create_completion.assert_called_once()
        sent = self.llm._create_completion.call_args.kwargs
        self.assertEqual(sent["bundle"].model, "test-model")
        for key in ("model", "tools", "prompt_cache_key", "temperature"):
            self.assertEqual(sent["payload"][key], original[key])
        messages = sent["payload"]["messages"]
        self.assertEqual(messages[:-1], original["messages"][:10])
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIn("Internal memory maintenance", messages[-1]["content"])
        self.assertIn("background, not memory sources", messages[-1]["content"])
        self.assertEqual(measured.message_source_ids[1], ())
        self.assertEqual(captured.payload, original)
        projection = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertNotIn("history-final-2", projection["source_ids"])
        self.assertNotIn("history-final-3", projection["source_ids"])
        self.assertIn("history-input-3", projection["source_ids"])
        self.assertNotIn("fixture transient render evidence", str(projection))

    def test_history_wait_does_not_block_new_input_or_change_its_evidence(self):
        seed_closed_history(self)
        measure_history_fixture(self)
        entered, release = threading.Event(), threading.Event()

        def provider_wait(**kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("fixture provider timed out")
            return self.terminal_summary_response()

        self.llm._create_completion.side_effect = provider_wait
        try:
            scheduled = self.manager.compact_due_background(provider_profile="openai_chat", **self.scope)
            self.assertEqual(scheduled["status"], "scheduled", scheduled)
            self.assertTrue(entered.wait(2))
            open_dialogue(self, source_id="arrived-during-summary", text="new request during summary", timestamp=120)
            self.tools("new", body="new tool evidence during prior summary")
            self.assertNotIn("new request during summary", str(self.llm._create_completion.call_args))
        finally:
            release.set()
        self.assertTrue(self.wait_for_compaction())
        self.llm._create_completion.assert_called_once()
        projection = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertIn("new request during summary", str(projection["payloads"]))
        self.assertIn("new tool evidence during prior summary", str(projection["payloads"]))

    def _bind_child_session(self, identifier):
        parent_llm = self.llm
        self.scope = dict(profile_user_id=identifier, session_id=identifier, character_pack_id="")
        self.llm = runtime("responses")
        self.llm.settings = replace(self.llm.settings, llm_auto_compact_token_limit=0)
        self.llm.supports_request_observer = True
        self.engine.llm = self.llm
        self.manager.bind_subagent_runtime(identifier, self.llm)
        source = open_dialogue(self, source_id="child-input", text="child task", timestamp=100)
        self.system = self.manager._get_system(**self.scope)
        return parent_llm, source

    def test_measured_child_history_uses_its_own_frozen_route_and_namespace(self):
        parent_llm, source = self._bind_child_session("subagent_history_fixture")
        source = seed_closed_history(self, current_source_id=source)
        context, payloads = self.context(source)
        measured = measure_main(self, context, payloads, tokens=180_000)
        self.assertEqual(measured.provider_profile, "openai_chat")
        self.llm._create_completion.return_value = self.terminal_summary_response()
        result = self.manager.compact_due_sync(provider_profile="responses", **self.scope)
        self.assertEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(result["stats"]["compaction_stage"], "history", result)
        self.llm._create_completion.assert_called_once()
        parent_llm._create_completion.assert_not_called()
        frozen = self.llm._create_completion.call_args.kwargs
        self.assertEqual(frozen["bundle"].client._akane_protocol, "responses")
        self.assertIn("child task", str(frozen["payload"]["messages"]))
        self.assertTrue(self.wait_for_compaction())
        parent = self.manager.build_context_projection(provider_profile="openai_chat", **PrefixManagerTests.scope)
        self.assertNotIn("child task", str(parent["payloads"]))

    def test_real_history_layout_never_binds_same_text_host_context(self):
        source = seed_closed_history(self)
        context, payloads = self.context(source)
        history = context["history_turns"]
        expected = context["memcore_projection_read"]["history_message_source_ids"]
        host_copy = dict(history[2])
        # Simulate prepending host context and trimming the oldest whole turn in
        # the hard-window guard, whose original surface source groups remain.
        context["history_turns"] = [host_copy, *history[2:]]
        context["memcore_history_start_index"] = 1
        measured = measure_main(self, context, payloads, tokens=200_000)
        self.assertEqual(measured.messages[1], measured.messages[2])
        self.assertEqual(measured.message_source_ids[1], ())
        self.assertEqual(list(measured.message_source_ids[2:-1]), [tuple(ids) for ids in expected[2:]])
        self.assertEqual(measured.message_source_ids[-1], (source,))

    def test_measured_wire_publishes_tool_cards_then_summarizes_only_a_fresh_closed_prefix(self):
        self.tools()
        context, payloads = self.context()
        measure_main(self, context, payloads)
        # Historical dialogue can have auxiliary text on the user surface and
        # whitespace at the end of the final provider projection.
        final = "First turn retained its source evidence. "
        finished = self.manager.complete_input_turn(
            turn_id=self.turn_id, assistant_record={"source_id": "old-final", "timestamp": 102, "content": final},
            memory_metadata=None, provider_output_raw=final, provider_profile="openai_chat",
            provider_projection={"role": "assistant", "content": final}, **self.scope,
        )
        self.assertTrue(finished["ok"], finished)
        source = open_dialogue(self, source_id="second", text="Continue the investigation", timestamp=103)
        for index in range(3):
            # Ordinary historical records without an explicit provider freeze
            # also appear on the native surface, with user text metadata.
            finding = f"Finding {index}"
            receipt = self.manager.complete_input_turn(
                turn_id=self.turn_id,
                assistant_record={"source_id": f"later-{index}", "content": finding, "timestamp": 105 + 2 * index},
                memory_metadata=None, provider_output_raw=finding, **self.scope,
            )
            self.assertTrue(receipt["ok"], receipt)
            source = open_dialogue(self, source_id=f"probe-{index}", text=f"Request {index}", timestamp=106 + 2 * index)
        context, payloads = self.context(source)
        stale = measure_main(self, context, payloads, tokens=200_000)
        self.assertIn(("old-final",), stale.message_source_ids)
        self.assertTrue(any("text" in item for item in context["history_turns"] if item["role"] == "user"))
        first = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(first["stats"]["compaction_stage"], "tool_cards", first)
        self.assertEqual(first["stats"]["status"], "compacted", first)
        waiting = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(waiting["stats"]["reason"], "awaiting_current_projection_usage", waiting)
        self.llm._create_completion.assert_called_once()
        context, payloads = self.context(source)
        fresh = measure_main(self, context, payloads, tokens=180_000)
        self.assertIn("compact_reloadable", str(fresh.messages))
        self.assertNotEqual(stale.projection_generations, fresh.projection_generations)
        self.llm._create_completion.return_value = self.terminal_summary_response()
        second = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(second["stats"]["status"], "compacted", second)
        self.assertEqual(second["stats"]["compaction_stage"], "history", second)
        self.assertEqual(self.llm._create_completion.call_count, 2)
        projection = self.manager.build_context_projection(provider_profile="openai_chat", **self.scope)
        self.assertNotIn("later-2", projection["source_ids"])
        self.assertIn(source, projection["source_ids"])

    def test_open_history_prefix_advances_directly_to_stage_two_on_next_measured_wire_request(self):
        def measure(tokens):
            context, payloads = self.context()
            return measure_main(self, context, payloads, tokens=tokens)

        def due():
            return self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)["stats"]

        def body(snapshot, call_id):
            return next(msg["content"] for msg in snapshot.messages if msg.get("tool_call_id") == call_id)

        self.tools("first")
        before = measure(200_000)
        self.assertNotIn("compact_reloadable", body(before, "first"))
        first = due()
        self.assertEqual((first["status"], first["compaction_stage"]), ("compacted", "tool_cards"), first)
        self.assertEqual(due()["reason"], "awaiting_current_projection_usage")

        original = ("second result is immutable " * 800).strip()
        self.tools("second", original)
        measured = measure(221_000)
        self.assertIn("compact_reloadable", body(measured, "first"))
        self.assertEqual(body(measured, "second"), original)
        self.llm._create_completion.return_value = self.terminal_summary_response()
        advanced = due()
        self.assertEqual((advanced["status"], advanced["compaction_stage"]), ("compacted", "history"), advanced)
        self.assertEqual(advanced["compaction_generation"], 1)
        self.assertEqual(self.llm._create_completion.call_count, 2)
        self.assertEqual(body(measured, "second"), original)

    def test_actual_tool_batch_cards_without_changing_immutable_request_evidence(self):
        self.tools()
        context, payloads = self.context()
        first = measure_main(self, context, payloads, tokens=self.system.config.tool_card_input_token_trigger)
        self.assertIn("tool-a:tool_result", {source for ids in first.message_source_ids for source in ids})
        result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
        self.assertEqual(result["stats"]["status"], "compacted", result)
        self.assertEqual(result["stats"]["compaction_stage"], "tool_cards", result)
        self.llm._create_completion.assert_called_once()
        self.tools("b", "B result")
        context, payloads = self.context()
        latest = measure_main(self, context, payloads)
        messages = str(latest.transport.payload["messages"])
        self.assertLess(messages.index("compact_reloadable"), messages.index("B result"))
        self.assertIn("Please develop fixture", messages)
        self.assertNotIn("[working summary;", messages)
        stored = self.system.store.get_turn_projections(
            namespace=self.system.namespace, turn_id=self.turn_id, provider_profile="openai_chat",
        )
        self.assertIn(("verified output " * 800).strip(), str([m.payload for m in stored]))
        self.assertNotIn("compact_reloadable", str([m.payload for m in stored]))
        self.assertTrue(any("B result" in str(m.payload) and m.projection_status.value == "request_frozen" for m in stored))

    def test_normal_transports_reach_provider_with_real_completion_work(self):
        self.llm.settings = replace(self.llm.settings, llm_auto_compact_token_limit=0)
        store = HostJobStore(Path(self.temp.name) / "normal-jobs.db")
        registry = HostCompletionWork(store, Mock())
        owner = HostJobOwner(self.scope["profile_user_id"], self.scope["session_id"])
        work = registry.begin(owner=owner, character_pack_id=self.scope["character_pack_id"],
                              channel="qq_text", turn_id=self.turn_id, request_bound=True)
        self.addCleanup(registry.close, work)
        self.engine.host_tool_jobs = NS(completion_work=registry)
        self.engine._resolve_turn_speaker_identity = lambda *_: {"assistant_name": "fixture"}
        self.engine._normalize_model_output = lambda *, result, **_: dict(result)
        self.engine._attach_memory_annotation_truth = lambda *_, **__: None
        self.engine._generation_max_attempts = lambda: 1

        def complete(*, payload, **_):
            body = '{"speech":"fixture valid reply"}'
            if payload.get("stream"):
                return [NS(choices=[NS(finish_reason="stop", delta=NS(content=body))])]
            return NS(choices=[NS(finish_reason="stop", message=NS(content=body))])

        self.llm._create_completion.side_effect = complete
        for transport in ("sync", "stream"):
            with self.subTest(transport=transport):
                context, _ = self.context()
                context.update(system_prompt="fixture system", user_prompt="Please develop fixture",
                               fallback={"speech": "", "tool_call": None}, visual_defaults={},
                               debug_enabled=False, allow_tool_call=True)
                args = {**self.scope, "user_message": "Please develop fixture", "now_ts": 100,
                        "recent_raw": [],
                        "confirmed_snippets": [], "request_projection_state": {"current_user_source_id": "input"}}
                with (
                    patch.object(self.engine, "_prepare_generation_context",
                                 autospec=True, return_value=context),
                    patch.object(self.manager, "compact_due_background", return_value={"ok": True}),
                ):
                    if transport == "sync":
                        output = self.engine._generate_model_response(
                            inputs=ContextRequest(
                                **args,
                            ),
                        )
                    else:
                        stream = self.engine._stream_model_response(
                            inputs=ContextRequest(
                                **args,
                            ),
                        )
                        while True:
                            try:
                                next(stream)
                            except StopIteration as stop:
                                output = stop.value
                                break
                self.assertEqual(output["speech"], "fixture valid reply")
                self.assertEqual(context["memcore_request_projection"]["status"], "recorded")
                self.assertEqual(self.system._compaction._chat_context.pending_task_ids, ())
                self.assertEqual(bool(self.system._compaction._chat_context.transport.payload.get("stream")),
                                 transport == "stream")
        self.assertEqual(self.llm._create_completion.call_count, 2)

    def test_same_background_future_is_waited_without_a_second_provider_call(self):
        future = Future()
        key = self.manager._compaction_namespace_key(self.system)
        self.manager._background_compactions[key] = future
        with patch.object(self.system, "compact_due_sync") as duplicate:
            timer = threading.Timer(
                0.05, lambda: future.set_result({"status": "compacted", "compaction_generation": 0})
            )
            timer.start()
            try:
                result = self.manager.compact_due_sync(provider_profile="openai_chat", **self.scope)
                self.assertTrue(result["ok"], result)
                duplicate.assert_not_called()
            finally:
                timer.join()
                self.manager._background_compactions.pop(key, None)

    def test_pending_task_and_media_are_bound_to_the_real_child_request(self):
        parent_llm, source = self._bind_child_session("subagent_observed_fixture")
        self.tools("child", body="child pending: verified evidence")
        context, payloads = self.context(source, provider_profile="responses")
        observe = self.engine._build_memcore_request_observer(generation_context=context, **self.scope)

        def observe_with_pending_task(request):
            request["_pending_task_ids"] = ["fixture-task-1"]
            return observe(request)

        observe_with_pending_task.capture_compaction_context = observe.capture_compaction_context

        image = "data:image/png;base64,AAAB"
        snapshot = measure_main(
            self, context, payloads, request_observer=observe_with_pending_task, tokens=1000,
            user_images=[{"url": image}],
        )
        self.assertEqual(snapshot.provider_profile, "openai_chat")
        self.assertEqual(snapshot.pending_task_ids, ("fixture-task-1",))
        self.assertIn(image, str(snapshot.transport.payload["messages"]))
        self.assertIn("child pending: verified evidence", str(snapshot.transport.payload["messages"]))
        self.assertNotIn(image, str(self.manager.build_context_projection(provider_profile="responses", **self.scope)))
        parent_llm._create_completion.assert_not_called()


class PrefixChildProtocolTests(unittest.TestCase):
    """Exercise existing child delivery paths under the opt-in request mode."""

    def setUp(self):
        from tests.test_subagent_engine import SubagentEngineTests

        SubagentEngineTests.setUp(self)
        mode = patch("config.MEMCORE_COMPACTION_REQUEST_MODE", "chat_prefix")
        mode.start()
        self.addCleanup(mode.stop)
        manager = self.engine.memcore_manager
        manager._memory_config = replace(manager._memory_config, compaction_request_mode="chat_prefix")

    def projection(self, agent=None):
        from tests.test_subagent_continuation import SubagentContinuationTests

        return SubagentContinuationTests.projection(self, agent)

    def normalize_scripted_requests(self):
        # Verify what the provider receives, rather than counting duplicated
        # text/content bookkeeping fields in the unnormalized ContextSurface.
        llm = runtime()
        original = self.engine.llm.call_chat_agent_result

        def call(**kwargs):
            kwargs["post_user_turns"] = llm._normalize_history_turns_for_payload(
                kwargs.get("post_user_turns"), bundle=self.engine.llm.target.bundle
            )
            return original(**kwargs)

        self.engine.llm.call_chat_agent_result = call

    def test_pending_tool_image_survives_context_refresh(self):
        from tests.test_subagent_engine import SubagentEngineTests

        SubagentEngineTests.test_tool_images_and_verified_artifact_receipts_reach_child_and_parent(self)

    def test_real_adapter_keeps_native_calls_reasoning_and_prefix_capture(self):
        from tests.test_subagent_engine import SubagentEngineTests

        SubagentEngineTests.test_real_llm_adapter_preserves_multi_round_native_calls_and_reasoning(self)

    def test_final_boundary_instruction_appears_once_on_provider_wire(self):
        from tests.test_subagent_continuation import SubagentContinuationTests

        self.normalize_scripted_requests()
        SubagentContinuationTests.test_instruction_arriving_with_final_response_starts_a_separate_run_once(self)

    def test_signed_continuation_and_instruction_survive_refresh(self):
        from tests.test_subagent_continuation import SubagentContinuationTests

        self.normalize_scripted_requests()
        SubagentContinuationTests.test_signed_tool_replay_survives_instruction_history_refresh(self)


if __name__ == "__main__":
    unittest.main()
