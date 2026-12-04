"""Explicit Skill selection crosses real MemCore and the first model wire request."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.collaboration.service import CollaborationService
from companion_v01.execution.local.executor import TrustedLocalExecutor
from companion_v01.tools.handlers.rooms import AgentRoomToolHandler
from companion_v01.skills.registry import SkillRegistry
from companion_v01.tools.handlers.skills import LoadSkillToolHandler
from tests import test_agent_session_runtime as fixtures
from tests.test_skill_runtime import _write_skill


class WorkbenchSkillPreloadTests(unittest.TestCase):
    setUp = fixtures.AgentSessionRuntimeTests.setUp
    wire_model = fixtures.AgentSessionRuntimeTests.wire_model
    wire_jobs = fixtures.AgentSessionRuntimeTests.wire_jobs

    def install_skills(self):
        _write_skill(self.root / "managed", "preload-demo", "Example workflow.",
                     "# Preload fixture\nExact private manual text.", required_tools=["web_search"])
        _write_skill(self.root / "managed", "unavailable-demo", "Unavailable workflow.",
                     "Unauthorized manual text.", required_tools=["not_a_real_tool"])
        registry = SkillRegistry(bundled_root=self.root / "bundled", managed_root=self.root / "managed",
                                 execution_workspace_root=self.root / "workspace")
        self.engine.tool_handlers["load_skill"] = LoadSkillToolHandler(registry=registry)

    def assert_bundle_after_current(self, wire, phrase):
        messages = wire["messages"]
        current = next(index for index, message in enumerate(messages) if phrase in str(message.get("content")))
        suffix = json.dumps(messages[current + 1:], ensure_ascii=False)
        self.assertIn("Exact private manual text.", suffix)
        self.assertIn("declare function web_search", suffix)
        self.assertIn("本次任务请使用所选技能：preload-demo。", suffix)
        self.assertNotIn("Unauthorized manual text.", str(messages))
        self.assertEqual([m for m in messages if m["role"] == "tool" or m.get("tool_calls")], [])

    def test_role_first_projection_mixed_and_repeat(self):
        finale = {"role": "assistant", "content": '{"speech":"完成。","emotion":"neutral"}'}
        self.wire_model([finale, finale, finale])
        self.install_skills()
        def run(message, source, names=None):
            payload = {"user_id": "parent", "real_user_id": "alice", "client_mode": "desktop_pet",
                       "message": message, "source_message_id": source}
            if names is not None:
                payload["_workbench_requested_skills"] = names
            result = self.engine.process_turn(payload)
            self.assertFalse(result.get("_transient_final_failure"), result)

        with self.assertLogs("akane.workbench", level="INFO") as log:
            run("Baseline role", "role-baseline")
            run("First role preload", "role-first", ["unavailable-demo", "preload-demo"])
            run("Repeat role preload", "role-repeat", ["preload-demo"])
        self.assertIn("name=unavailable-demo publication=skipped reason=capability_not_available", str(log.output))
        self.assertIn("name=preload-demo publication=loaded", str(log.output))
        self.assertIn("name=preload-demo publication=already_visible", str(log.output))
        baseline, first, repeat = self.wire_requests
        self.assert_bundle_after_current(first, "First role preload")
        self.assertEqual(str(repeat["messages"]).count("Exact private manual text."), 1)
        self.assertEqual(str(repeat["messages"]).count("本次任务请使用所选技能：preload-demo。"), 2)
        self.assertEqual(baseline["tools"], first["tools"])
        self.assertEqual([m for m in baseline["messages"] if m["role"] == "system"],
                         [m for m in first["messages"] if m["role"] == "system"])

    def test_working_session_first_request(self):
        finale = {"role": "assistant", "content": "Done."}
        self.wire_model([finale, finale])
        self.wire_jobs()
        self.install_skills()
        service = DesktopWorkbench(engine=self.engine,
            queue=SimpleNamespace(register_handler=lambda *a, **kw: None), references=None, turn_requests=None)
        self.engine.desktop_workbench = service
        self.engine.agent_reply_senders.register("desktop_workbench", build_workbench_reply_sender(service))
        scope = WorkbenchScope("alice", "parent", "", "parent-ref")
        registered = service.sessions.create(scope, name="Skill test", request_id="make-skill-agent",
                                             working_directory=str(self.root))
        self.assertTrue(registered["ok"], registered)
        for idx, text in enumerate(("Baseline work", "First work preload")):
            with patch.object(service, "history_boundary", return_value=0):
                receipt = asyncio.run(service.submit(scope, agent_id=registered["agent_id"], text=text,
                    request_id=f"work-{idx}", **({"requested_skills": ["preload-demo"]} if idx else {})))
            self.assertTrue(receipt["ok"], receipt)
            self.assertTrue(self.background.wait_idle(lane="subagents", timeout=8))
            job = self.jobs.get(receipt["job_id"], owner=scope.owner)
            self.assertEqual(job.status, "succeeded", job)
        baseline, first = self.wire_requests
        self.assert_bundle_after_current(first, "First work preload")
        self.assertEqual(baseline["tools"], first["tools"])
        self.assertEqual([m for m in baseline["messages"] if m["role"] == "system"],
                         [m for m in first["messages"] if m["role"] == "system"])

    def collaboration_tails(self, choices, *, with_executor):
        self.wire_model([{"role": "assistant", "content": "<line>好。</line>"}] * len(choices))
        self.wire_jobs()
        self.engine.collaboration = CollaborationService(self.engine.store.db_path, bot_id="local_default", engine=self.engine)
        self.engine.tool_handlers["agent_room"] = AgentRoomToolHandler(engine=self.engine)
        registry = SkillRegistry(bundled_root=Path(__file__).resolve().parents[1] / "skills",
                                 managed_root=self.root / "managed", execution_workspace_root=self.root / "workspace")
        self.engine.tool_handlers["load_skill"] = LoadSkillToolHandler(registry=registry)
        # Jobs alone do not expose the desktop execution module (which owns spawn_subagent).
        if with_executor:
            self.engine.execution_provider = TrustedLocalExecutor(
                workspace_root=self.root / "execution", run_log_dir=self.root / "runlogs")
        for idx, names in enumerate(choices):
            payload = {"user_id": "parent", "real_user_id": "alice", "client_mode": "desktop_pet",
                       "message": f"collab-example-{idx}", "source_message_id": f"choice-{idx}"}
            if names:
                payload["_workbench_requested_skills"] = names
            result = self.engine.process_turn(payload)
            self.assertFalse(result.get("_transient_final_failure"), result)
        self.assertEqual(len(self.wire_requests), len(choices))
        tails = []
        for idx, wire in enumerate(self.wire_requests):
            messages = wire["messages"]
            cur = next(i for i, m in enumerate(messages) if f"collab-example-{idx}" in str(m.get("content")))
            self.assertFalse(any(m.get("tool_calls") or m.get("role") == "tool" for m in messages))
            tails.append(str(messages[cur + 1:]))
        return tails

    def test_collaboration_choice_never_claims_missing_execution_capability(self):
        tail, = self.collaboration_tails([["subagent-delegation", "agent-room"]], with_executor=False)
        self.assertIn("本次任务请使用所选技能：agent-room。", tail)
        self.assertIn("declare function agent_room", tail)
        self.assertNotIn("declare function spawn_subagent", tail)

    def test_real_collaboration_skills_mark_only_selected_inputs_on_first_wire(self):
        choices = (["subagent-delegation", "agent-room"], ["agent-room"], ["subagent-delegation"], [])
        tails = self.collaboration_tails(choices, with_executor=True)
        marker = "本次任务请使用所选技能："
        for tail, label in zip(tails, ("subagent-delegation、agent-room", "agent-room", "subagent-delegation", "")):
            self.assertEqual(tail.count(marker), int(bool(label)))
            if label:
                self.assertIn(marker + label + "。", tail)
        for tool in ("agent_message", "manage_subagents", "spawn_subagent", "agent_room"):
            self.assertIn(f"declare function {tool}", tails[0])
            for tail in tails[1:]:
                self.assertNotIn(f"declare function {tool}", tail)
