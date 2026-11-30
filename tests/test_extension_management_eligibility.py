"""The three management entry points share eligibility, independently of approvals."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from companion_v01.skills.contracts import SkillPublishResult
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.extensions import ManageExtensionToolHandler
from companion_v01.tools.handlers.mcp_management import McpManageToolHandler
from companion_v01.tools.handlers.skills import ManageSkillToolHandler


class ExtensionManagementEligibilityTests(unittest.TestCase):
    def test_all_management_entries_use_current_actor_and_preserve_desktop_eligibility(self):
        cases = (
            ("private_owner", "12345", "qq", {"user_id": "12345"}, "member", True),
            ("group_owner", "12345", "qq", {"user_id": "12345", "group_id": "87"}, "group", True),
            ("shared_master_is_not_actor", "12345", "qq", {"user_id": "99999"}, "master", False),
            ("missing_sender", "12345", "qq", {}, "master", False),
            ("missing_delivery", "12345", "qq", None, "master", False),
            ("unknown_channel", "12345", "unknown", None, "master", False),
            ("desktop", "12345", "desktop_pet", None, "master", True),
            ("desktop_with_foreign_delivery", "12345", "desktop_pet", {"user_id": "99999"}, "master", False),
            ("empty_owner", "", "qq", {"user_id": "12345"}, "master", False),
            ("invalid_owner", "owner", "qq", {"user_id": "owner"}, "master", False),
        )
        for name, owner, channel, delivery, profile, allowed in cases:
            for kind in ("extension", "mcp", "skill"):
                with self.subTest(case=name, kind=kind), patch("config.MASTER_QQ", owner):
                    service = Mock()
                    if kind == "extension":
                        service.execute_sync.return_value = {"ok": True, "status": "ready"}
                        handler = ManageExtensionToolHandler(service=service)
                        call = {"type": "manage_extension", "action": "list"}
                        operation = service.execute_sync
                    elif kind == "mcp":
                        service.list.return_value = {"ok": True, "status": "ready"}
                        handler = McpManageToolHandler(service=service)
                        call = {"type": "mcp_manage", "action": "list"}
                        operation = service.list
                    else:
                        service.validate_draft.return_value = SkillPublishResult(status="valid", name="example")
                        handler = ManageSkillToolHandler(registry=service)
                        call = {"type": "manage_skill", "action": "validate", "draft_path": "skill_drafts/example"}
                        operation = service.validate_draft
                    context = ToolExecutionContext(
                        profile_user_id=profile, session_id="master", now_ts=1, visual_payload={},
                        client_mode=channel,
                        request_context={"qq_delivery_context": delivery,
                            "actor_stable_id": f"qq:{delivery['user_id']}" if delivery.get("user_id") else ""}
                            if delivery is not None else {},
                    )
                    result = handler.execute(call=call, context=context)
                    self.assertEqual(operation.call_count, int(allowed))
                    self.assertEqual(result.stream_events[0]["status"] == "permission_denied", not allowed)
