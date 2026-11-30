"""Current QQ authority survives real message admission, Jobs and the shared loop."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_v01.agent.assembly import build_subagent_runtime
from companion_v01.agent.subagents.inputs import session_payload
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.execution.permissions import _satellite_channel_rejection
from companion_v01.tools.handlers.extensions import ManageExtensionToolHandler
from companion_v01.tools.handlers.management_permissions import can_manage_extensions
from companion_v01.tools.protocol.invocation import ToolInvocation
from tests import test_subagent_engine as fixtures


class AgentMessageAuthorityTests(unittest.TestCase):
    setUp = fixtures.SubagentEngineTests.setUp

    def wire_jobs(self):
        owner = patch("config.MASTER_QQ", "10001")
        owner.start()
        self.addCleanup(owner.stop)
        self.engine.owner_private_policy = SimpleNamespace(master_qq="10001")
        self.owner = HostJobOwner("qq_group_shared_87", "qq_group_shared_87")
        self.background = BackgroundTaskRunner({"subagents": 2})
        self.addCleanup(self.background.close)
        self.jobs = HostJobStore(self.root / "authority-jobs.db")
        self.runtime = build_subagent_runtime(
            engine=self.engine,
            store=self.jobs,
            background_tasks=self.background,
            completion_publisher=None,
            completion_work=None,
            conversation_ref_issuer=lambda context: "parent-ref",
        )
        self.service = Mock()
        self.service.execute_sync.return_value = {"ok": True, "status": "active", "plugins": []}
        self.engine.tool_handlers["manage_extension"] = ManageExtensionToolHandler(service=self.service)
        self.delivery = {
            "channel": "qq",
            "context": {
                "user_id": 10001,
                "is_group": True,
                "target_id": 87,
                "group_id": 87,
                "profile_user_id": self.owner.profile_user_id,
                "session_id": self.owner.session_id,
            },
        }

    def scope(self, actor):
        return AgentMessageScope(
            profile_user_id=self.owner.profile_user_id,
            session_id=self.owner.session_id,
            channel="qq_text",
            actor_stable_id=f"qq:{actor}" if actor else "",
            actor_profile_user_id="master" if actor == 10001 else f"qq_{actor}" if actor else "",
            authorization_profile_user_id="master" if actor == 10001 else f"qq_{actor}" if actor else "",
            conversation_ref="parent-ref",
        )

    def register(self, key):
        registered = self.runtime.register(
            owner=self.owner,
            label=key,
            character_pack_id="",
            channel="qq_text",
            actor_id="qq:10001",
            idempotency_key=key,
            conversation_ref="parent-ref",
            working_directory=str(self.root),
        )
        self.assertTrue(registered["ok"], registered)
        return registered["agent_id"]

    def send(self, target, actor, key, *, sender="human", sender_id="", delivery=None):
        self.engine.llm.responses = [
            fixtures.response(
                {
                    fixtures.NATIVE_TOOL_CALL_FIELD: {
                        "type": "manage_extension",
                        "action": "list",
                        fixtures.TOOL_SOURCE_FIELD: fixtures.NATIVE_OPENAI,
                        fixtures.TOOL_INVOCATION_ID_FIELD: key,
                    }
                }
            ),
            fixtures.response({"text": "Management request checked."}),
        ]
        receipt = self.engine.agent_messages.send(
            AgentMessageRequest(
                message_id=key,
                sender=sender,
                sender_id=sender_id or f"qq:{actor}",
                recipient="subagent",
                recipient_agent_id=target,
                body="List plugins.",
                scope=self.scope(actor),
                reply_delivery=delivery or {},
            )
        )
        self.assertTrue(receipt["ok"], receipt)
        self.assertTrue(self.background.wait_idle(lane="subagents", timeout=5))
        job = self.jobs.get(receipt["job_id"], owner=self.owner)
        self.assertEqual(job.status, "succeeded", job.last_error)
        return job

    def test_non_owner_parent_model_cannot_inherit_old_owner_delivery_in_shared_loop(self):
        self.wire_jobs()
        target = self.register("target")
        self.send(target, 10001, "owner-initial", delivery=self.delivery)
        self.service.execute_sync.assert_called_once()
        self.service.reset_mock()
        job = self.send(target, 20002, "foreign-parent", sender="parent_model", sender_id="parent_model")
        self.assertEqual(job.payload["reply_delivery"], self.delivery)
        self.assertEqual(job.payload["execution_context"]["actor_stable_id"], "qq:20002")
        self.service.execute_sync.assert_not_called()
        feedback = str(self.engine.llm.requests[-1]["post_user_turns"])
        self.assertIn("extension_management_requires_owner", feedback)

    def test_sibling_and_host_messages_cannot_launder_owner_delivery(self):
        self.wire_jobs()
        target, sibling = self.register("target"), self.register("sibling")
        self.send(target, 10001, "owner-initial", delivery=self.delivery)
        self.service.reset_mock()
        for actor, kind, source in ((20002, "subagent", sibling), (20002, "host", "host.jobs")):
            with self.subTest(sender=kind):
                job = self.send(target, actor, f"from-{kind}", sender=kind, sender_id=source)
                self.assertEqual(job.payload["reply_delivery"], self.delivery)
                self.service.execute_sync.assert_not_called()
                self.assertIn(
                    "extension_management_requires_owner", str(self.engine.llm.requests[-1]["post_user_turns"])
                )

    def test_current_owner_not_old_delivery_sender_controls_management(self):
        self.wire_jobs()
        target = self.register("target")
        foreign_delivery = {**self.delivery, "context": {**self.delivery["context"], "user_id": 20002}}
        self.send(target, 20002, "foreign-initial", delivery=foreign_delivery)
        self.service.execute_sync.assert_not_called()
        job = self.send(target, 10001, "current-owner", sender="host", sender_id="host.jobs")
        self.service.execute_sync.assert_called_once()
        self.assertEqual(job.payload["reply_delivery"], foreign_delivery)
        self.assertEqual(job.payload["execution_context"]["actor_profile_user_id"], "master")

    def test_frozen_qq_identity_cannot_be_filled_from_historical_input_record(self):
        forged = {
            "actor_stable_id": "qq:10001",
            "actor_profile_user_id": "master",
            "authorization_profile_user_id": "master",
            "client_mode": "desktop_pet",
        }
        for metadata in ({"client_mode": "qq_text"}, {**dict.fromkeys(forged, ""), "client_mode": "qq_text"}):
            for record in (forged, {"memory_metadata": forged}):
                with self.subTest(metadata=metadata, nested="memory_metadata" in record):
                    request = replace(
                        self.request,
                        execution_context=metadata,
                        reply_delivery={"channel": "qq", "context": {"user_id": 10001}},
                        input_record=record,
                    )
                    payload = session_payload(
                        request, SimpleNamespace(scope=SimpleNamespace(agent_id=request.child_session_id))
                    )
                    self.assertEqual(payload["client_mode"], "qq_text")
                    for key in ("actor_stable_id", "actor_profile_user_id", "authorization_profile_user_id"):
                        self.assertEqual(payload[key], "")

    def test_management_and_device_gates_use_current_actor_even_without_a_reply_sender(self):
        with patch("config.MASTER_QQ", "10001"):
            for actor, delivery, allowed in (
                ("qq:20002", {"user_id": 10001}, False),
                ("", {"user_id": 10001}, False),
                ("qq:10001", {"user_id": 20002}, True),
                ("qq:10001", {"user_id": 0, "is_group": True}, True),
                ("qq:10001", None, True),
                ("", None, False),
                ("qq:0", {"user_id": 10001}, False),
                ("desktop:master", {"user_id": 10001}, False),
                ("qq:not-an-account", {"user_id": 10001}, False),
            ):
                with self.subTest(actor=actor, delivery=delivery):
                    request = {"client_mode": "qq_text", "actor_stable_id": actor, "actor_profile_user_id": "master"}
                    if delivery is not None:
                        request["qq_delivery_context"] = delivery
                    context = ToolExecutionContext(
                        "master", "shared", 0, {}, client_mode="qq_text", request_context=request
                    )
                    self.assertEqual(can_manage_extensions(context), allowed)
                    rejected = _satellite_channel_rejection(
                        SimpleNamespace(capability_id="desktop_context_snapshot"),
                        ToolInvocation("desktop_context_snapshot"),
                        request,
                    )
                    self.assertEqual(rejected is None, allowed)


if __name__ == "__main__":
    unittest.main()
