"""Real message handlers in mixed batches; no Agent, model or channel is started."""

from dataclasses import replace
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.conversation.agent_messages import AgentMessageService
from companion_v01.tools.contracts import ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.definitions.project_workspace import PROJECT_INSPECT_TOOL_SPEC
from companion_v01.tools.handlers.agent_messages import AgentMessageToolHandler
from companion_v01.tools.protocol.invocation import TOOL_INVOCATION_ID_FIELD
from companion_v01.tools.results.continuation import can_finish_tool_batch, resolve_followup, result_failed
from companion_v01.tools.scheduling.batch import execute_tool_batch


class AgentMessageBatchTests(unittest.TestCase):
    def setUp(self):
        self.context = ToolExecutionContext(
            profile_user_id="owner", session_id="conversation", now_ts=1,
            visual_payload={}, client_mode="desktop_pet", current_user_source_id="input-1",
        )
        self.service = AgentMessageService(engine=None, subagent_jobs=None)
        self.send = self.enterContext(patch.object(self.service, "send", side_effect=self.accepted))
        self.read = self.enterContext(patch.object(
            self.service, "read", side_effect=AssertionError("Sending must not poll for a reply")))
        self.message_handler = AgentMessageToolHandler(service=self.service)
        self.inspect_handler = SimpleNamespace(tool_spec=lambda: PROJECT_INSPECT_TOOL_SPEC)

    @staticmethod
    def accepted(request):
        return {"ok": True, "accepted": True, "status": "accepted", "message_id": request.message_id,
                "reply": {"status": "not_received"}}

    @staticmethod
    def message(call_id, *, finish_turn=None):
        call = {"type": "agent_message", "action": "send", "recipient": "subagent",
                "agent_id": "peer", "body": call_id, TOOL_INVOCATION_ID_FIELD: call_id}
        if finish_turn is not None:
            call["finish_turn"] = finish_turn
        return call

    @staticmethod
    def inspect(call_id):
        return {"type": "project_inspect", TOOL_INVOCATION_ID_FIELD: call_id}

    def batch(self, calls, *, inspect=None, cancelled=None):
        def execute(call):
            if call["type"] == "agent_message":
                # The real preparation path separates host invocation metadata
                # from business parameters before calling a handler.
                business = {key: value for key, value in call.items() if key != TOOL_INVOCATION_ID_FIELD}
                return self.message_handler.execute(call=business, context=replace(
                    self.context, invocation_id=call[TOOL_INVOCATION_ID_FIELD]))
            if inspect is not None:
                inspect(call)
            return ToolExecutionResult("project_inspect", followup_context=call[TOOL_INVOCATION_ID_FIELD],
                                       followup=resolve_followup())

        return execute_tool_batch(calls, execute=execute, cancelled=cancelled,
            handler_for=lambda call: self.message_handler if call["type"] == "agent_message" else self.inspect_handler)

    def test_nonfinal_send_and_independent_read_share_a_batch_without_waiting_for_a_reply(self):
        for child in (False, True):
            with self.subTest(child=child):
                self.send.reset_mock()
                self.context = replace(self.context, agent_session=AgentSessionScope(
                    "worker", "Worker", "owner", "conversation", "") if child else None)
                message = self.message("progress")
                if child:
                    message.update(recipient="parent_model", agent_id="")
                results = self.batch([message, self.inspect("source")])
                self.assertEqual([r.tool_type for r in results], ["agent_message", "project_inspect"])
                self.assertEqual(json.loads(results[0].followup_context)["reply"]["status"], "not_received")
                self.assertEqual(results[1].followup_context, "source")
                self.assertTrue(results[0].followup.requires_model)
                self.assertFalse(can_finish_tool_batch(results))
                request = self.send.call_args.args[0]
                self.assertEqual(request.sender, "subagent" if child else "parent_model")
                self.assertEqual(request.recipient, "parent_model" if child else "subagent")
                self.send.assert_called_once()
                self.read.assert_not_called()

    def test_message_is_a_barrier_between_overlapping_read_groups(self):
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        completed_before = []
        admitted = threading.Event()

        def inspect(call):
            call_id = call[TOOL_INVOCATION_ID_FIELD]
            if call_id.startswith("after"):
                self.assertTrue(admitted.is_set())
            barrier.wait(timeout=3)
            if call_id.startswith("before"):
                with lock:
                    completed_before.append(call_id)

        def send(request):
            self.assertCountEqual(completed_before, ["before-0", "before-1"])
            admitted.set()
            return self.accepted(request)

        self.send.side_effect = send
        self.assertEqual(self.message_handler.tool_spec().idempotency, "effectful")
        self.assertFalse(getattr(self.message_handler, "parallel_execution", False))
        calls = [self.inspect("before-0"), self.inspect("before-1"), self.message("progress"),
                 self.inspect("after-0"), self.inspect("after-1")]
        with patch("companion_v01.tools.scheduling.batch.tool_parallel_limit", return_value=2):
            results = self.batch(calls, inspect=inspect)
        self.assertEqual(len(results), len(calls))
        self.assertFalse(any(result_failed(result) for result in results))
        self.assertEqual([results[i].followup_context for i in (0, 1, 3, 4)],
                         ["before-0", "before-1", "after-0", "after-1"])
        self.assertEqual(results[2].stream_events[0]["type"], "agent_message_accepted")

    def test_consecutive_messages_to_one_session_keep_submission_order_and_distinct_receipts(self):
        results = self.batch([self.message("first"), self.message("second"), self.inspect("source")])
        requests = [call.args[0] for call in self.send.call_args_list]
        self.assertEqual([request.body for request in requests], ["first", "second"])
        self.assertEqual([request.recipient_agent_id for request in requests], ["peer", "peer"])
        self.assertEqual(len({request.message_id for request in requests}), 2)
        self.assertEqual([json.loads(result.followup_context)["message_id"] for result in results[:2]],
                         [request.message_id for request in requests])
        self.assertEqual(results[-1].followup_context, "source")

    def test_rejected_or_raising_send_preserves_adjacent_results_and_cannot_finish(self):
        for raises in (False, True):
            with self.subTest(raises=raises):
                self.send.side_effect = (RuntimeError("secret-provider-value") if raises else
                    lambda request: {"ok": False, "status": "rejected", "reason": "recipient_unavailable"})
                results = self.batch([self.inspect("before"), self.message("handoff", finish_turn=True),
                                      self.inspect("after")])
                self.assertEqual([results[0].followup_context, results[2].followup_context], ["before", "after"])
                self.assertTrue(result_failed(results[1]))
                self.assertFalse(can_finish_tool_batch(results))
                self.assertNotIn("secret-provider-value", str(results))

    def test_final_send_only_finishes_when_no_other_result_needs_model_attention(self):
        single = self.batch([self.message("handoff", finish_turn=True)])
        self.assertTrue(can_finish_tool_batch(single))
        for message_first in (False, True):
            with self.subTest(message_first=message_first):
                calls = [self.message("handoff", finish_turn=True), self.inspect("source")]
                if not message_first:
                    calls.reverse()
                results = self.batch(calls)
                self.assertEqual(len(results), 2)
                self.assertFalse(next(r for r in results if r.tool_type == "agent_message").followup.requires_model)
                self.assertTrue(next(r for r in results if r.tool_type == "project_inspect").followup.requires_model)
                self.assertFalse(can_finish_tool_batch(results))

    def test_cancellation_keeps_accepted_send_and_pairs_unstarted_calls_without_sending_again(self):
        stopped = threading.Event()

        def send(request):
            stopped.set()
            return self.accepted(request)

        self.send.side_effect = send
        results = self.batch([self.message("progress"), self.inspect("source"), self.message("later")],
                             cancelled=stopped.is_set)
        self.assertEqual(results[0].stream_events[0]["type"], "agent_message_accepted")
        self.assertEqual([r.tool_type for r in results[1:]], ["project_inspect", "agent_message"])
        self.assertEqual([r.stream_events[0]["status"] for r in results[1:]], ["cancelled", "cancelled"])
        self.send.assert_called_once()
        self.read.assert_not_called()
        self.assertFalse(can_finish_tool_batch(results))


if __name__ == "__main__":
    unittest.main()
