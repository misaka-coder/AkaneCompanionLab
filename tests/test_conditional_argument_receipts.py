"""Real tool handlers: conditional refusals are actionable before effects are dispatched."""
import json
import unittest
from unittest.mock import Mock

from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.execution.preparation import validate_tool_invocation
from companion_v01.tools.handlers.agent_messages import AgentMessageToolHandler
from companion_v01.tools.handlers.generated_media import SendFileToolHandler
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler
from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, ToolInvocation
from tests.test_tool_invocation import FakeEngine, RecordingHandler


class ConditionalReceiptTests(unittest.TestCase):
    def test_rejection_and_minimal_repair_through_admission(self):
        for handler, bad, field, hint, good in (
            (SendFileToolHandler(generated_file_service=None),
             {"path": "private-value", "target": "gen_001"}, "path", "target", {"target": "gen_001"}),
            (SendFileToolHandler(generated_file_service=None),
             {"path": "private-value", "targets": ["gen_001"]}, "path", "targets", {"path": "private-value"}),
            (SendFileToolHandler(generated_file_service=None),
             {"cwd": "private-value", "target": "gen_001"}, "cwd", "删掉 cwd", {"target": "gen_001"}),
            (BrowserPageToolHandler(browser_runner=object()), {"action": "navigate"}, "url", "url",
             {"action": "navigate", "url": "https://example.com/"}),
            (BrowserPageToolHandler(browser_runner=object()), {"action": "navigate", "url": "ftp://private-value"},
             "url", "HTTP(S)", {"action": "navigate", "url": "https://example.com/"}),
            (AgentMessageToolHandler(service=None), {"action": "read", "message_id": "msg_001", "body": "private-value"},
             "body", "删掉 body", {"action": "read", "message_id": "msg_001"}),
            (AgentMessageToolHandler(service=None), {"action": "send", "recipient": "subagent", "body": "private-value"},
             "agent_id", "稳定 ID", {"action": "send", "recipient": "subagent", "agent_id": "worker", "body": "private-value"}),
        ):
            with self.subTest(tool=handler.tool_type, field=field, hint=hint):
                engine = FakeEngine(RecordingHandler())
                engine._resolve_tool_handlers = lambda **_: {handler.tool_type: handler}
                handler.execute = Mock(side_effect=AssertionError("invalid call dispatched"))
                def invocation(args):
                    return ToolInvocation(name=handler.tool_type, arguments=args, source=NATIVE_OPENAI, id="case")
                result, envelope = execute_tool_invocation(
                    engine, invocation=invocation(bad), profile_user_id="alice", session_id="s1",
                    character_pack_id="reimu", visual_payload={}, now_ts=123)
                handler.execute.assert_not_called()
                self.assertEqual(envelope.status, "error")
                self.assertEqual(envelope.data["code"], "bad_args")
                self.assertNotIn("private-value", result.followup_context)
                self.assertNotIn("input_schema", result.followup_context)
                message = validate_tool_invocation(engine, invocation(bad)).message
                self.assertLess(len(message), 300)
                receipt = json.loads(message)
                self.assertFalse(receipt["executed"])
                self.assertEqual(receipt["field"], field)
                self.assertIn(hint, receipt["hint"])
                self.assertTrue(validate_tool_invocation(engine, invocation(good)).ok)
