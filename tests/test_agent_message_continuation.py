"""Explicit Agent messages reuse ordinary persistent inputs without joining runs."""
from dataclasses import replace
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.completions.collection import collect_agent_messages
from companion_v01.agent.completions.dispatch import _dispatch_host_job_completion
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.qq.context import QQMessageContext
from companion_v01.channels.qq.delivery.agent_replies import build_qq_agent_reply_sender
from companion_v01.channels.qq.gateway import NapCatQQGateway
from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
from companion_v01.conversation.intents import HostTurnResult, apply_turn_intent
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.protocol.invocation import NATIVE_TOOL_CALL_FIELD, NATIVE_OPENAI, TOOL_SOURCE_FIELD, TOOL_INVOCATION_ID_FIELD
from tests import test_subagent_engine as fixtures


class AgentQuestionContinuationTests(unittest.TestCase):
    setUp = fixtures.SubagentEngineTests.setUp

    def start_question(self):
        self.owner = HostJobOwner(self.request.parent_profile_user_id, self.request.parent_session_id)
        self.store = HostJobStore(self.root / "question-jobs.db")
        self.background = BackgroundTaskRunner({"subagents": 1})
        self.addCleanup(self.background.close)
        self.runtime = build_subagent_runtime(engine=self.engine, store=self.store, background_tasks=self.background,
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        self.engine.job_store = self.store
        self.service = self.engine.agent_messages
        self.intents = []
        def admit(intent):
            self.intents.append(intent)
            return HostTurnResult(True, "queued", item_id="question-item")
        self.enterContext(patch.object(self.service, "submit_host_turn", side_effect=admit))
        self.engine.llm.responses = [fixtures.response({NATIVE_TOOL_CALL_FIELD: {
            "type": "agent_message", "action": "send", "recipient": "parent_model",
            "body": "Should the output include an index?", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
            TOOL_INVOCATION_ID_FIELD: "ask-parent"}}), fixtures.response({"text": "The question has been sent."})]
        self.started = self.runtime.submit(owner=self.owner, task=self.request.task, label="开发伙伴",
            working_directory=self.request.working_directory, allowed_tools=("agent_message",),
            model=self.request.model, reasoning_effort=self.request.reasoning_effort,
            execution_context={**self.request.execution_context, "client_mode": "qq_text",
                "character_pack_id": "cecilia", "actor_stable_id": "qq:10001"},
            conversation_ref="parent-ref", character_pack_id="cecilia", channel="qq_text",
            message_id="original-assignment", sender_kind="parent_model", sender_id="parent_model",
            idempotency_key="original-assignment")
        self.assertTrue(self.started["ok"], self.started)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        self.assertEqual(self.store.get(self.started["job_id"], owner=self.owner).status, "succeeded")
        self.assertEqual(len(self.engine.llm.requests), 2)
        self.assertEqual(len(self.intents), 1)
        self.scope = AgentMessageScope(profile_user_id=self.owner.profile_user_id, session_id=self.owner.session_id,
            character_pack_id="cecilia", actor_stable_id="qq:10001", channel="qq_text")
        return self.intents[0].data["message_id"]

    def test_send_does_not_join_parent_and_normal_final_is_not_a_reply(self):
        message_id = self.start_question()
        self.assertFalse(hasattr(self.intents[0], "reply_target"))
        receipt = self.service.read(message_id=message_id, scope=self.scope)
        self.assertTrue(receipt["accepted"], receipt)
        self.assertFalse(receipt["in_history"])
        self.assertEqual(receipt["reply"]["status"], "not_received")
        original = self.service.read(message_id="original-assignment", scope=self.scope)
        self.assertEqual(original["reply"]["status"], "not_received")
        self.assertEqual(len(self.engine.llm.requests), 2)

    def test_delegated_worker_can_report_to_character_and_finish_without_a_public_final(self):
        import asyncio
        owner = HostJobOwner(self.request.parent_profile_user_id, self.request.parent_session_id)
        store = HostJobStore(self.root / "silent-handoff.db")
        background = BackgroundTaskRunner({"subagents": 1})
        self.addCleanup(background.close)
        runtime = build_subagent_runtime(engine=self.engine, store=store, background_tasks=background,
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        self.engine.job_store = store
        intents = []
        self.enterContext(patch.object(self.engine.agent_messages, "submit_host_turn",
            side_effect=lambda intent: intents.append(intent) or HostTurnResult(True, "queued", item_id="parent-reply")))
        gateway = NapCatQQGateway()
        transport = self.enterContext(patch.object(gateway, "_call_and_track_outbound", side_effect=AssertionError("no public final")))
        self.engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(
            engine=self.engine, qq_gateway=gateway))
        context = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id=owner.profile_user_id, session_id=owner.session_id)
        self.engine.llm.responses = [fixtures.response({NATIVE_TOOL_CALL_FIELD: {
            "type": "agent_message", "action": "send",
            "body": "检查完成，结果可以交付。", "reply_to": "handoff-source", "finish_turn": True,
            TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "report-and-finish"}})]
        started = runtime.submit(owner=owner, task="核对后把结果回复给我。", label="开发伙伴",
            working_directory=self.request.working_directory, allowed_tools=("agent_message",),
            model=self.request.model, execution_context={**self.request.execution_context, "client_mode": "qq_text"},
            conversation_ref="parent-ref", channel="qq_text", message_id="handoff-source",
            sender_kind="parent_model", sender_id="parent_model",
            reply_delivery={"channel": "qq", "context": context.to_delivery_context()})
        self.assertTrue(started["ok"], started)
        self.assertTrue(background.wait_idle(lane="subagents", timeout=4))
        job = store.get(started["job_id"], owner=owner)
        self.assertEqual(job.status, "succeeded", job)
        self.assertEqual(job.result["reply_text"], "")
        self.assertEqual(len(self.engine.llm.requests), 1)
        self.assertEqual(len(intents), 1)
        final = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertTrue(final.ok, final)
        transport.assert_not_called()
        scope = AgentMessageScope(profile_user_id=owner.profile_user_id, session_id=owner.session_id, channel="qq_text")
        receipt = self.engine.agent_messages.read(message_id="handoff-source", scope=scope)
        self.assertEqual(receipt["reply"]["text"], "检查完成，结果可以交付。")

    def test_agent_notification_preserves_the_characters_normal_qq_sentence_delivery(self):
        from companion_v01.channels.qq.turns.streaming import _process_qq_turn_streaming
        from tests.test_qq_voice_delivery import FakeQQGateway

        self.start_question()
        segments = ["我收到了开发伙伴的消息。", "现在继续检查。"]

        class CharacterEngine:
            def process_turn_stream(self, _payload):
                for text in segments:
                    yield {"type": "speech_segment", "text": text}
                yield {"type": "assistant_stage_decision", "has_tool_call": False}
                yield {"type": "final_ui", "payload": {
                    "speech": "".join(segments), "speech_segments": segments, "tool_events": []}}

        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                gateway = FakeQQGateway()
                result = _process_qq_turn_streaming(
                    engine=CharacterEngine(), qq_gateway=gateway,
                    context=SimpleNamespace(session_id=self.owner.session_id,
                        profile_user_id=self.owner.profile_user_id, character_pack_id="cecilia", reply_mode="text"),
                    turn_payload=apply_turn_intent({}, self.intents[0]),
                    config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=streaming,
                        QQ_STREAM_IMMEDIATE_SEGMENTS=8, QQ_REPLY_MAX_SEGMENTS=8))
                self.assertTrue(result["send_result"]["ok"], result)
                self.assertEqual([text for batch in gateway.text_sends for text in batch], segments)

    def test_explicit_late_answer_opens_next_run_of_same_persistent_agent(self):
        message_id = self.start_question()
        self.engine.llm.responses = [fixtures.response({"text": "The index is included."})]
        request = AgentMessageRequest(message_id="explicit-answer", sender="parent_model", sender_id="parent_model",
            recipient="", body="Yes, include the index.",
            reply_to=message_id, scope=self.scope)
        answer = self.service.send(request)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["agent_id"], self.started["agent_id"])
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=4))
        job = self.store.get(answer["job_id"], owner=self.owner)
        self.assertEqual(job.status, "succeeded", job)
        self.assertNotEqual(job.job_id, self.started["job_id"])
        self.assertEqual(len(self.engine.llm.requests), 3)
        last = self.engine.llm.requests[-1]
        self.assertIn("The question has been sent.", str(last["history_turns"]))
        self.assertIn("event.agent.message", last["user_prompt"])
        self.assertIn("Yes, include the index.", last["user_prompt"])
        self.assertIn(message_id, last["user_prompt"])
        self.assertIn("agent_sender_name", last["user_prompt"])
        receipt = self.service.read(message_id=message_id, scope=self.scope)
        self.assertEqual(receipt["reply"]["text"], "Yes, include the index.")
        duplicate = self.service.send(request)
        self.assertTrue(duplicate["duplicate"], duplicate)
        self.assertEqual(len(self.engine.llm.requests), 3)
        projection = self.engine.memcore_manager.build_context_projection(provider_profile="openai_chat",
            profile_user_id=self.started["agent_id"], session_id=self.started["agent_id"], character_pack_id="")
        incoming = [m for m in projection["payloads"] if "Yes, include the index." in str(m.get("content"))]
        self.assertEqual(len(incoming), 1)
        self.assertEqual(incoming[0]["role"], "user")

    def test_busy_parent_collects_message_once_without_requiring_an_answer(self):
        message_id = self.start_question()
        parent_scope = dict(profile_user_id=self.owner.profile_user_id, session_id=self.owner.session_id,
            character_pack_id="cecilia")
        opened = self.engine.memcore_manager.begin_input_turn(
            {"source_id": "parent-input", "content": "Continue the review", "timestamp": 100}, **parent_scope)
        turn = SimpleNamespace(agent_session=None, identity=SimpleNamespace(**parent_scope, actor_stable_id="qq:10001"),
            request=SimpleNamespace(plugin_external_event={}, payload={},
                client_context=SimpleNamespace(effective_mode=SimpleNamespace(value="qq_text"))),
            memory=SimpleNamespace(turn_id=opened["turn_id"]))
        state = SimpleNamespace(tool_followups=[])
        self.assertTrue(collect_agent_messages(self.engine, turn, state))
        self.assertFalse(collect_agent_messages(self.engine, turn, state))
        self.assertEqual(len(state.tool_followups), 1)
        self.assertTrue(self.service.parent_message_recorded(message_id, owner=self.owner))
        projection = self.engine.memcore_manager.build_context_projection(provider_profile="openai_chat", **parent_scope)
        self.assertIn("Should the output include an index?", str(projection))
        self.assertEqual(len(self.engine.llm.requests), 2)

    def test_native_preface_is_preserved_before_the_call_and_in_persistent_projection(self):
        self.engine.llm.responses = [fixtures.response({"speech": "I found the relevant entry; checking it now.",
            NATIVE_TOOL_CALL_FIELD: {"type": "web_search", "query": "test", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                                   TOOL_INVOCATION_ID_FIELD: "preface-search"}}),
            fixtures.response({"text": "Checked."})]
        result = self.driver(self.request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        history = self.engine.llm.requests[-1]["post_user_turns"]
        self.assertIn("I found the relevant entry; checking it now.", str(history[0]["content"]))
        self.assertEqual(history[-1]["tool_call_id"], "preface-search")
        projection = self.engine.memcore_manager.build_context_projection(
            provider_profile=NATIVE_OPENAI, profile_user_id=self.request.child_session_id,
            session_id=self.request.child_session_id, character_pack_id="")
        self.assertIn("I found the relevant entry; checking it now.", str(projection["messages"]))

    def test_resident_search_can_also_be_called_through_the_real_directory(self):
        request = replace(self.request, allowed_tools=("web_search", "capability_invoke"))
        self.engine.llm.responses = [fixtures.response({NATIVE_TOOL_CALL_FIELD: {
            "type": "capability_invoke", "capability_id": "web_search", "arguments": {"query": "test"},
            TOOL_SOURCE_FIELD: NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD: "directory-search"}}),
            fixtures.response({"text": "Search completed."})]
        result = self.driver(request, cancelled=lambda: False)
        self.assertEqual(result.status, "succeeded", result)
        tools = {tool["function"]["name"] for tool in self.engine.llm.requests[0]["native_tools"]}
        self.assertIn("capability_invoke", tools)
        self.assertIn("web_search", tools)
        self.assertIn("ok", str(self.engine.llm.requests[-1]["post_user_turns"][-1]))

    def run_direct_progress(self, *, fail_progress=False):
        import asyncio
        owner = HostJobOwner(self.request.parent_profile_user_id, self.request.parent_session_id)
        store = HostJobStore(self.root / "direct-progress.db")
        background = BackgroundTaskRunner({"subagents": 1})
        self.addCleanup(background.close)
        runtime = build_subagent_runtime(engine=self.engine, store=store, background_tasks=background,
            completion_publisher=None, completion_work=None, conversation_ref_issuer=lambda _: "parent-ref")
        self.engine.job_store = store
        sends = []
        gateway = NapCatQQGateway()
        def send_reply(context, text, **kwargs):
            sends.append(text)
            if fail_progress and len(sends) == 1:
                return {"ok": False, "reason": "fixture_transport_failure"}
            return {"ok": True}
        self.enterContext(patch.object(gateway, "send_reply", side_effect=send_reply))
        self.enterContext(patch("config.QQ_REPLY_SEGMENT_DELAY_SECONDS", 0))
        self.engine.agent_reply_senders.register("qq", build_qq_agent_reply_sender(
            engine=self.engine, qq_gateway=gateway,
            config_module=SimpleNamespace(QQ_STREAM_REPLIES_ENABLED=True)))
        context = QQMessageContext(should_respond=True, reason="test", user_id=10001, target_id=10001,
            profile_user_id=owner.profile_user_id, session_id=owner.session_id)
        original_stream = self.engine._process_turn_stream_inner
        def observed_stream(payload):
            for event in original_stream(payload):
                yield event
                if event.get("type") == "speech_segment":
                    # The sender must already have attempted delivery before
                    # the generator advances to the next stage or completion.
                    self.assertIn(event["text"], sends)
        self.enterContext(patch.object(self.engine, "_process_turn_stream_inner", side_effect=observed_stream))
        self.engine.llm.responses = [fixtures.response({"speech": "Checking the source now.",
            NATIVE_TOOL_CALL_FIELD: {"type": "web_search", "query": "test", TOOL_SOURCE_FIELD: NATIVE_OPENAI,
                                   TOOL_INVOCATION_ID_FIELD: "progress-search"}}), fixtures.response({"text": "Checked."})]
        admitted = runtime.submit(owner=owner, task=self.request.task, label="开发伙伴",
            working_directory=self.request.working_directory, allowed_tools=self.request.allowed_tools,
            model=self.request.model, reasoning_effort=self.request.reasoning_effort,
            execution_context=dict(self.request.execution_context), conversation_ref="parent-ref", channel="qq_text",
            reply_delivery={"channel": "qq", "context": context.to_delivery_context()}, origin="dialogue")
        self.assertTrue(admitted["ok"], admitted)
        self.assertTrue(background.wait_idle(lane="subagents", timeout=4))
        job = store.get(admitted["job_id"], owner=owner)
        self.assertEqual(job.status, "succeeded", job)
        self.assertEqual(sends, ["Checking the source now.", "Checked."])
        replay = self.engine.publish_subagent_progress(agent_id=admitted["agent_id"], run_id=job.job_id, owner=owner,
            event={"type": "progress", "text": "Checking the source now.", "progress_id": next(e["progress_id"] for e in store.subagent_progress(job.job_id, owner=owner) if e["type"] == "progress")})
        self.assertTrue(replay["duplicate"], replay)
        self.assertEqual(len(sends), 2)
        final = asyncio.run(_dispatch_host_job_completion(self.engine, None, job))
        self.assertTrue(final.ok, final)
        self.assertEqual(sends, ["Checking the source now.", "Checked."]
            + (["Checking the source now."] if fail_progress else []))
        again = asyncio.run(_dispatch_host_job_completion(self.engine, None, store.get(job.job_id, owner=owner)))
        self.assertTrue(again.ok, again)
        self.assertEqual(len(sends), 3 if fail_progress else 2)
        return runtime.store.subagent_progress(job.job_id, owner=owner)

    def test_real_direct_child_sends_process_text_and_final_once_each(self):
        events = self.run_direct_progress()
        self.assertTrue(next(event for event in events if event["type"] == "progress_delivery")["ok"])

    def test_progress_transport_failure_does_not_fail_the_work_or_its_final_reply(self):
        events = self.run_direct_progress(fail_progress=True)
        receipt = next(event for event in events if event["type"] == "progress_delivery")
        self.assertFalse(receipt["ok"])
        self.assertEqual(receipt["reason"], "fixture_transport_failure")


if __name__ == "__main__":
    unittest.main()
