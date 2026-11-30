"""Host-captured goal relations on actual ordinary tool and process Jobs."""
from pathlib import Path
import unittest

from companion_v01.goals import GoalService
from companion_v01.jobs.agent_sessions import session_payload
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import ToolExecutionContext
from tests import test_goal_managed_invocation as goal_fixture
from tests import test_host_execution_jobs as process_fixture
from companion_v01.execution.runs.output import new_run_id


class GoalToolJobCorrelationTests(unittest.TestCase):
    setUp = goal_fixture.GoalManagedInvocationTests.setUp
    invoke = goal_fixture.GoalManagedInvocationTests.invoke
    successful = goal_fixture.GoalManagedInvocationTests.successful

    def test_real_managed_job_captures_own_goal_and_retains_original_revision_on_retry(self):
        self.engine.goal_service = self.service
        goal = self.service.create("原目标", **self.parent_coordinates)["goal"]
        self.successful({"action": "get"}, "captured-job")
        owner = HostJobOwner("owner", "private")
        def read():
            return self.engine.host_tool_jobs.store.get_by_key(owner=owner,
                capability_source="tool", capability_id="manage_goal", idempotency_key="captured-job")
        job = read()
        self.assertEqual(job.payload["goal_ref"], {"relation": "current_goal_at_admission", "state": "captured",
            "goal_id": goal["goal_id"], "revision": 1, "status": "active"})
        self.service.update(goal["goal_id"], 1, {"progress": "后来进展"}, **self.parent_coordinates)
        self.successful({"action": "get"}, "captured-job")
        self.assertEqual(read().payload["goal_ref"]["revision"], 1)
        self.assertFalse(self.engine.host_tool_jobs.store.get(job.job_id, owner=HostJobOwner("other", "private")))

    def test_child_relation_uses_memory_coordinates_not_parent_or_model_claim(self):
        self.engine.goal_service = self.service
        parent = self.service.create("父目标", **self.parent_coordinates)["goal"]
        child = self.service.create("工作目标", **self.child.memory_coordinates)["goal"]
        self.successful({"action": "get"}, "child-job", request_context={"_agent_session_scope": self.child,
            "goal_ref": {"goal_id": parent["goal_id"], "revision": 999}})
        job = self.engine.host_tool_jobs.store.get_by_key(owner=HostJobOwner("owner", "private"),
            capability_source="tool", capability_id="manage_goal", idempotency_key=self.child.agent_id + ":child-job")
        self.assertEqual(job.payload["goal_ref"]["goal_id"], child["goal_id"])
        self.assertEqual(job.payload["goal_ref"]["revision"], 1)
        self.assertNotIn("goal_ref", job.payload["request_context"])
        self.assertNotIn("objective", job.payload["goal_ref"])

    def test_no_goal_or_terminal_does_not_create_relation_and_unavailable_is_not_active(self):
        context = ToolExecutionContext(**self.parent_coordinates, now_ts=1, visual_payload={},
                                       request_context={"goal_ref": {"goal_id": "forged"}})
        self.assertNotIn("goal_ref", session_payload(context, goal_service=self.service))
        goal = self.service.create("已完目标", **self.parent_coordinates)["goal"]
        self.service.update(goal["goal_id"], 1, {"status": "complete"}, **self.parent_coordinates)
        self.assertNotIn("goal_ref", session_payload(context, goal_service=self.service))
        class Broken:
            def get_current(self, **coords):
                raise RuntimeError("private body must never leak")
        failed = session_payload(context, goal_service=Broken())["goal_ref"]
        self.assertEqual(failed, {"relation": "current_goal_at_admission", "state": "unavailable"})


class GoalProcessJobCorrelationTests(unittest.TestCase):
    setUp = process_fixture.HostExecutionJobRuntimeTests.setUp
    _begin = process_fixture.HostExecutionJobRuntimeTests._begin
    _terminal = process_fixture.HostExecutionJobRuntimeTests._terminal

    def test_real_process_admission_persists_same_goal_relation_without_controlling_it(self):
        service = GoalService(store=MemoryStore(Path(self.temp.name) / "goals"))
        self.runtime.goal_service = service
        coords = process_fixture._context().memory_coordinates
        goal = service.create("命令所属上下文目标", **coords)["goal"]
        run_id = new_run_id()
        receipt = self._begin(run_id)
        self.assertTrue(receipt["ok"], receipt)
        job = self.store.get(receipt["job_id"], owner=self.job_owner)
        self.assertEqual(job.payload["goal_ref"]["goal_id"], goal["goal_id"])
        self.assertEqual(job.payload["goal_ref"]["revision"], 1)
        self.runtime.observe_terminal(self._terminal(run_id))
        self.runtime.observe_start(run_id, status="completed", exit_code=0, reason="")
        self.assertEqual(service.get_current(**coords)["status"], "active")


if __name__ == "__main__":
    unittest.main()
