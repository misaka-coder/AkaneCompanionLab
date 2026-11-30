"""Native preparation, real Jobs/Broker and host question-routing policy."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext, default_capabilities_for_mode
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.engine_services.tool_capabilities import ToolCapabilitiesMixin
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.questions import QuestionService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.handlers.questions import ManageQuestionToolHandler
from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, ToolInvocation, invocation_to_call, invocation_from_call
from companion_v01.tools.protocol.parsing import normalize_tool_call
from tests.test_host_tool_jobs import _Engine


class QuestionManagedInvocationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.service = QuestionService(store=MemoryStore(root / "memory"))
        self.handler = ManageQuestionToolHandler(service=self.service, question_receiver_available=lambda context: True,
                                               owner_qq_provider=lambda: "12345")
        self.engine = _Engine(self.handler)
        self.engine.tool_handlers = {"manage_question": self.handler}
        self.engine.executor_broker = ExecutorBroker(None)
        self.engine._tool_hook_result_status = AkaneMemoryEngine._tool_hook_result_status
        self.runner = BackgroundTaskRunner({"host-jobs": 2, "host-job-completions": 1})
        self.addCleanup(self.runner.close, timeout=5)
        self.engine.host_tool_jobs = HostToolJobRuntime(engine=self.engine, store=HostJobStore(root / "jobs.db"),
            background_tasks=self.runner, conversation_ref_issuer=lambda context: "isolated-question",
            terminal_callback=lambda job: True)
        self.coords = dict(profile_user_id="owner", session_id="private", character_pack_id="cecilia")

    def invoke(self, arguments, invocation_id, *, request=None):
        mode = ClientMode.DESKTOP_PET
        client = ClientProtocolContext(requested_mode=mode, effective_mode=mode,
                                      capabilities=default_capabilities_for_mode(mode))
        wire = invocation_to_call(ToolInvocation(name="manage_question", arguments=arguments,
            id=invocation_id, source=NATIVE_OPENAI, model_name="manage_question", model_arguments=arguments), include_metadata=True)
        normalized = normalize_tool_call(self.engine, wire, client_context=client,
                                        profile_user_id="owner", session_id="private")
        self.assertIsNotNone(normalized)
        result, envelope = execute_tool_invocation(self.engine, invocation=invocation_from_call(normalized, source=NATIVE_OPENAI),
            **self.coords, visual_payload={}, now_ts=123, client_context=client, request_context=request or {})
        self.assertEqual(envelope.invocation_id, invocation_id)
        failure = result.state_updates.get("operation_failure")
        if failure:
            return {"ok": False, **failure}
        return json.loads(result.followup_context)

    def test_native_publish_is_a_completed_paired_result_without_waiting_for_answer(self):
        self.assertIs(TOOL_SPEC_BY_TYPE["manage_question"], self.handler.tool_spec())
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            first = self.invoke({"action": "publish", "prompt": "选哪一项？", "kind": "single", "options": [
                {"option_id": "a", "label": "第一项"}, {"option_id": "b", "label": "第二项"}]}, "publish")
            duplicate = self.invoke({"action": "publish", "prompt": "选哪一项？", "kind": "single", "options": [
                {"option_id": "a", "label": "第一项"}, {"option_id": "b", "label": "第二项"}]}, "publish")
            self.assertEqual(business.call_count, 1)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first, duplicate)
        self.assertFalse(first["displayed"])
        self.assertEqual(first["question"]["status"], "pending")
        self.assertEqual(len(self.service.list_questions(**self.coords)), 1)
        self.assertTrue(self.runner.wait_idle(lane="host-jobs", timeout=3))
        self.assertTrue(self.invoke({"action": "list"}, "continue-working")["ok"])

    def test_short_reference_native_publish_update_and_read(self):
        self.handler.reference_store = self.engine.host_tool_jobs.store
        published = self.invoke({"action": "publish", "prompt": "非阻塞短引用问题", "kind": "text"}, "short-publish")
        self.assertEqual(published["question"], {"question_id": "question1", "revision": 1, "status": "pending"})
        raw = self.service.list_questions(**self.coords)[0]
        self.assertTrue(raw["question_id"].startswith("question_"))
        arguments = {"action": "update", "question_id": "question1", "expected_revision": 1,
                     "changes": {"prompt": "更新后问题"}}
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            updated = self.invoke(arguments, "short-update")
            duplicate = self.invoke(arguments, "short-update")
            business.assert_called_once()
        self.assertEqual(updated, duplicate)
        self.assertEqual(arguments["question_id"], "question1")
        self.assertEqual(updated["question"]["revision"], 2)
        read = self.invoke({"action": "get", "question_id": "question1"}, "short-get")["question"]
        self.assertEqual(read["question_id"], "question1")
        self.assertEqual(read["prompt"], "更新后问题")
        self.assertEqual(self.service.list_questions(**self.coords)[0]["question_id"], raw["question_id"])

    def test_child_question_namespace_is_separate_and_live_delegation_must_coordinate(self):
        child = AgentSessionScope("subagent_" + "a" * 32, "工作", "owner", "private", "cecilia",
                                  conversation_ref="isolated-child-question")
        args = {"action": "publish", "prompt": "直接工作会话的问题", "kind": "text"}
        posted = self.invoke(args, "direct", request={"_agent_session_scope": child})
        self.assertTrue(posted["ok"], posted)
        self.assertEqual(self.service.list_questions(**self.coords), [])
        self.assertEqual(len(self.service.list_questions(**child.memory_coordinates)), 1)
        delegated = replace(child, run_id="job_" + "b" * 32)
        denied = self.invoke(args, "delegated", request={"_agent_session_scope": delegated})
        self.assertEqual(denied["reason"], "question_coordinator_required")

    def context(self, scope=None):
        return ToolExecutionContext(**self.coords, now_ts=1, visual_payload={}, client_mode="desktop_pet", agent_session=scope)

    def test_host_policy_uses_current_run_origin_not_fork_history_or_name(self):
        scope = AgentSessionScope("subagent_" + "a" * 32, "coordinator", "owner", "private", "cecilia", run_id="job_" + "b" * 32)
        current = SimpleNamespace(character_pack_id="cecilia", status="running",
                                  payload={"child_session_id": scope.agent_id, "origin": "dialogue"})
        class Store:
            def get(self, run_id, *, owner):
                self.seen = run_id, owner
                return current
        store = Store()
        engine = SimpleNamespace(host_subagent_jobs=SimpleNamespace(store=store))
        self.assertFalse(ToolCapabilitiesMixin._question_delegation_active(engine, self.context(scope)))
        current.payload["origin"] = "delegation"
        self.assertTrue(ToolCapabilitiesMixin._question_delegation_active(engine, self.context(scope)))
        current.status = "succeeded"
        self.assertFalse(ToolCapabilitiesMixin._question_delegation_active(engine, self.context(scope)))
        current.payload["child_session_id"] = "another-agent"
        self.assertTrue(ToolCapabilitiesMixin._question_delegation_active(engine, self.context(scope)))
        self.assertFalse(ToolCapabilitiesMixin._question_delegation_active(engine, self.context()))
        self.assertEqual(store.seen[1].profile_user_id, "owner")

    def test_registered_receiver_does_not_mean_displayed_or_answered(self):
        engine = SimpleNamespace()
        self.assertFalse(ToolCapabilitiesMixin._question_receiver_available(engine, self.context()))
        engine.desktop_workbench = object()
        self.assertTrue(ToolCapabilitiesMixin._question_receiver_available(engine, self.context()))
        self.assertFalse(ToolCapabilitiesMixin._question_receiver_available(engine, replace(self.context(), client_mode="qq_text")))


if __name__ == "__main__":
    unittest.main()
