"""Goal calls through native preparation, real managed Jobs and ExecutorBroker.

All stores and workers are temporary; no external model, QQ or desktop service
is started. The narrow engine fixture only supplies assembly/resolution hooks.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.channels.protocol import (
    ClientMode, ClientProtocolContext, default_capabilities_for_mode,
)
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.goals import GoalService
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.store import MemoryStore
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.handlers.goals import ManageGoalToolHandler
from companion_v01.tools.protocol.invocation import (
    NATIVE_ANTHROPIC, NATIVE_OPENAI, TOOL_INVOCATION_ID_FIELD,
    TOOL_MODEL_ARGUMENTS_FIELD, TOOL_MODEL_NAME_FIELD, TOOL_SOURCE_FIELD,
    ToolInvocation, invocation_to_call, invocation_from_call,
)
from companion_v01.tools.protocol.parsing import normalize_tool_call
from tests.test_host_tool_jobs import _Engine


class GoalManagedInvocationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.service = GoalService(store=MemoryStore(root / "memory"))
        self.handler = ManageGoalToolHandler(
            service=self.service, owner_qq_provider=lambda: "12345")
        self.engine = _Engine(self.handler)
        self.engine.tool_handlers = {"manage_goal": self.handler}
        self.engine.executor_broker = ExecutorBroker(None)
        self.engine._tool_hook_result_status = AkaneMemoryEngine._tool_hook_result_status
        self.runner = BackgroundTaskRunner({"host-jobs": 2, "host-job-completions": 1})
        # Registered after temporary cleanup so workers stop before files vanish.
        self.addCleanup(self.runner.close, timeout=5)
        self.engine.host_tool_jobs = HostToolJobRuntime(
            engine=self.engine, store=HostJobStore(root / "jobs.db"),
            background_tasks=self.runner,
            conversation_ref_issuer=lambda context: "isolated-goal-test",
            terminal_callback=lambda job: True,
        )
        self.parent_coordinates = {
            "profile_user_id": "owner", "session_id": "private",
            "character_pack_id": "cecilia",
        }
        self.child = AgentSessionScope(
            "subagent_" + "a" * 32, "审计", "owner", "private", "cecilia",
            conversation_ref="isolated-child-goal-test")

    def invoke(self, arguments, invocation_id, *, source=NATIVE_OPENAI,
               mode=ClientMode.DESKTOP_PET, request_context=None,
               profile_user_id="owner", session_id="private"):
        client = ClientProtocolContext(
            requested_mode=mode, effective_mode=mode,
            capabilities=default_capabilities_for_mode(mode))
        original = ToolInvocation(
            name="manage_goal", arguments=dict(arguments), id=invocation_id,
            source=source, model_name="manage_goal", model_arguments=dict(arguments))
        wire = invocation_to_call(original, include_metadata=True)
        normalized = normalize_tool_call(
            self.engine, wire, client_context=client,
            profile_user_id=profile_user_id, session_id=session_id)
        self.assertIsNotNone(normalized, wire)
        # Sidecars must survive preparation, not be mistaken for model scope
        # arguments by the handler's intentionally strict normalizer.
        self.assertEqual(normalized[TOOL_INVOCATION_ID_FIELD], invocation_id)
        self.assertEqual(normalized[TOOL_SOURCE_FIELD], source)
        self.assertEqual(normalized[TOOL_MODEL_NAME_FIELD], "manage_goal")
        self.assertEqual(normalized[TOOL_MODEL_ARGUMENTS_FIELD], arguments)
        invocation = invocation_from_call(normalized, source=source)
        self.assertIsNotNone(invocation)
        result, envelope = execute_tool_invocation(
            self.engine, invocation=invocation,
            profile_user_id=profile_user_id, session_id=session_id,
            character_pack_id="cecilia", visual_payload={}, now_ts=123,
            client_context=client, request_context=request_context or {})
        self.assertIsNotNone(result)
        self.assertEqual(envelope.invocation_id, invocation_id)
        return result

    def successful(self, arguments, invocation_id, **kwargs):
        result = self.invoke(arguments, invocation_id, **kwargs)
        self.assertFalse(result.stream_events, result.followup_context)
        payload = json.loads(result.followup_context)
        self.assertTrue(payload["ok"], payload)
        self.assertNotIn("auto_continue_available", payload)
        # This fixture intentionally has no continuation service to report execution.
        self.assertNotIn("execution", payload)
        return payload

    def test_native_metadata_reaches_real_managed_worker_and_broker(self):
        for source in (NATIVE_OPENAI, NATIVE_ANTHROPIC):
            with self.subTest(source=source), \
                 patch.object(self.engine.host_tool_jobs, "invoke",
                              wraps=self.engine.host_tool_jobs.invoke) as managed, \
                 patch.object(self.engine.executor_broker, "execute_server_local",
                              wraps=self.engine.executor_broker.execute_server_local) as broker, \
                 patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
                payload = self.successful(
                    {"action": "get"}, "metadata-" + source, source=source)
                self.assertIsNone(payload["goal"])
                managed.assert_called_once()
                broker.assert_called_once()
                business.assert_called_once()
                call = business.call_args.kwargs["call"]
                context = business.call_args.kwargs["context"]
                self.assertEqual(call, {"type": "manage_goal", "action": "get"})
                self.assertEqual(context.invocation_id, "metadata-" + source)
                self.assertEqual(context.memory_coordinates, self.parent_coordinates)

    def test_repeated_invocation_and_fresh_read_do_not_create_twice(self):
        arguments = {"action": "create", "objective": "native managed parent"}
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            first = self.successful(arguments, "create-parent")["goal"]
            repeated = self.successful(arguments, "create-parent")["goal"]
            business.assert_called_once()
        self.assertEqual(repeated, first)
        current = self.successful({"action": "get"}, "read-parent")["goal"]
        self.assertEqual({key: current[key] for key in first}, first)
        self.assertEqual(current["objective"], arguments["objective"])
        self.assertEqual(len(self.service.list_goals(**self.parent_coordinates)), 1)

    def test_create_and_complete_with_details_use_managed_cas_once(self):
        self.handler.reference_store = self.engine.host_tool_jobs.store
        created = self.successful({"action": "create", "objective": "natural lifecycle",
            "changes": {"completion_criteria": "verified", "next_step": "work",
                        "checklist": [{"text": "check", "done": False}]}}, "details-create")["goal"]
        self.assertEqual(created["revision"], 1)
        arguments = {"action": "complete", "goal_id": created["goal_id"], "expected_revision": 1,
                     "changes": {"progress": "done", "checklist": [{"text": "check", "done": True}]}}
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            result = self.successful(arguments, "details-complete")["goal"]
            repeated = self.successful(arguments, "details-complete")["goal"]
            business.assert_called_once()
        self.assertEqual(result, repeated)
        self.assertEqual((result["revision"], result["status"]), (2, "complete"))
        current = self.successful({"action": "get"}, "details-get")["goal"]
        self.assertEqual((current["progress"], current["next_step"], current["checklist"][0]["done"]), ("done", "", True))

    def test_short_reference_native_roundtrip_keeps_raw_domain_and_one_write(self):
        self.handler.reference_store = self.engine.host_tool_jobs.store
        arguments = {"action": "create", "objective": "native goal reference"}
        first = self.successful(arguments, "short-create")["goal"]
        self.assertEqual(first, {"goal_id": "goal1", "revision": 1, "status": "active"})
        raw = self.service.get_current(**self.parent_coordinates)
        self.assertTrue(raw["goal_id"].startswith("goal_"))
        arguments = {"action": "update", "goal_id": "goal1", "expected_revision": 1,
                     "changes": {"progress": "通过原生调用"}}
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            updated = self.successful(arguments, "short-update")["goal"]
            duplicate = self.successful(arguments, "short-update")["goal"]
            business.assert_called_once()
        self.assertEqual(updated, duplicate)
        self.assertEqual(updated["revision"], 2)
        self.assertEqual(arguments["goal_id"], "goal1")
        self.assertEqual(self.service.get_current(**self.parent_coordinates)["goal_id"], raw["goal_id"])
        current = self.successful({"action": "get", "goal_id": "goal1"}, "short-get")["goal"]
        self.assertEqual(current["progress"], "通过原生调用")
        self.assertEqual(current["goal_id"], "goal1")

    def test_parent_and_child_same_invocation_id_keep_separate_goal_ownership(self):
        parent = self.successful(
            {"action": "create", "objective": "parent target"}, "shared-id")["goal"]
        request = {"_agent_session_scope": self.child}
        arguments = {"action": "create", "objective": "child target"}
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            child = self.successful(arguments, "shared-id", request_context=request)["goal"]
            repeated = self.successful(arguments, "shared-id", request_context=request)["goal"]
            business.assert_called_once()
        context = business.call_args.kwargs["context"]
        self.assertEqual(context.profile_user_id, "owner")
        self.assertEqual(context.session_id, "private")
        self.assertEqual(context.memory_coordinates, self.child.memory_coordinates)
        self.assertEqual(child, repeated)
        self.assertNotEqual(child["goal_id"], parent["goal_id"])
        self.assertEqual(self.service.get_current(**self.parent_coordinates)["goal_id"], parent["goal_id"])
        self.assertEqual(self.service.get_current(**self.child.memory_coordinates)["goal_id"], child["goal_id"])
        missing = self.successful(
            {"action": "get", "goal_id": parent["goal_id"]}, "child-read-parent",
            request_context=request)
        self.assertIsNone(missing["goal"])

    def test_group_current_actor_not_old_delivery_controls_parent_and_child(self):
        group = {"mode": ClientMode.QQ_TEXT,
                 "profile_user_id": "qq_group_shared_1", "session_id": "qq_group_shared_1"}
        for child_scope in (False, True):
            with self.subTest(child=child_scope):
                suffix = "child" if child_scope else "parent"
                scope = {"_agent_session_scope": self.child} if child_scope else {}
                owner = {**scope, "actor_stable_id": "qq:12345",
                         "qq_delivery_context": {"user_id": 99999}}
                goal = self.successful(
                    {"action": "create", "objective": "owner group " + suffix},
                    "group-create-" + suffix, request_context=owner, **group)["goal"]
                for actor in ("qq:99999", ""):
                    unauthorized = {**scope, "actor_stable_id": actor,
                                    "authorization_profile_user_id": "master",
                                    "qq_delivery_context": {"user_id": 12345}}
                    result = self.invoke(
                        {"action": "cancel", "goal_id": goal["goal_id"], "expected_revision": 1},
                        "group-denied-" + suffix + actor, request_context=unauthorized, **group)
                    self.assertIn("goal_owner_required", result.followup_context)
                    self.assertEqual(result.stream_events[0]["reason"], "goal_owner_required")
                # Reading a shared goal stays permitted even for a non-owner.
                current = self.successful(
                    {"action": "get"}, "group-read-" + suffix,
                    request_context={**scope, "actor_stable_id": "qq:99999"}, **group)["goal"]
                self.assertEqual(current["goal_id"], goal["goal_id"])
                self.assertEqual(current["status"], "active")
        self.assertIsNone(self.service.get_current(**self.parent_coordinates))

    def test_terminal_result_is_idempotent_but_cannot_resume_closed_goal(self):
        goal = self.successful(
            {"action": "create", "objective": "finish once"}, "terminal-create")["goal"]
        arguments = {"action": "complete", "goal_id": goal["goal_id"], "expected_revision": 1}
        with patch.object(self.handler, "execute", wraps=self.handler.execute) as business:
            completed = self.successful(arguments, "terminal-complete")["goal"]
            duplicate = self.successful(arguments, "terminal-complete")["goal"]
            business.assert_called_once()
        self.assertEqual(completed["status"], "complete")
        self.assertEqual(completed["revision"], 2)
        self.assertEqual(duplicate, completed)
        rejected = self.invoke(
            {"action": "resume", "goal_id": goal["goal_id"], "expected_revision": 2},
            "terminal-resume")
        self.assertIn("goal_is_terminal", rejected.followup_context)
        self.assertEqual(rejected.stream_events[0]["reason"], "goal_is_terminal")
        current = self.successful({"action": "get"}, "terminal-read")["goal"]
        self.assertEqual({key: current[key] for key in completed}, completed)


if __name__ == "__main__":
    unittest.main()
