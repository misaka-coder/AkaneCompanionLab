"""Program-consumer contracts for the MCP / skill / extension management tools.

Before this slice those handlers only serialized their payload into
``followup_context``, so a script saw nothing but ``{"text": ...}``.  These
checks pin two facts per branch: the published ``output_schema`` accepts the
payload that really exists, and the handler result exposes it as the program
value only when the operation actually succeeded.
"""

import unittest

from capcore import validate_tool_spec_result

from companion_v01.tools.definitions.extensions import MANAGE_EXTENSION_TOOL_SPEC
from companion_v01.tools.definitions.mcp import (
    INVOKE_MCP_TOOL_SPEC,
    LOAD_MCP_TOOL_SPEC,
    MCP_MANAGE_TOOL_SPEC,
)
from companion_v01.tools.definitions.skills import LOAD_SKILL_TOOL_SPEC, MANAGE_SKILL_TOOL_SPEC
from companion_v01.tools.handlers.extensions import _result as extension_result
from companion_v01.tools.handlers.mcp_management import _result as mcp_result
from companion_v01.tools.handlers.skills import _result as skill_result

# (spec, payload) pairs taken from real return branches of the services behind
# these handlers.  A branch that exists must validate.
REAL_BRANCHES = (
    (
        LOAD_MCP_TOOL_SPEC,
        {
            "status": "ok",
            "documents": [{"id": "tool:x", "content": "usage"}],
            "accepted_ids": ["tool:x"],
            "accepted_members": [{"kind": "tool", "id": "tool:x", "revision": "rev1"}],
            "bundle_bytes": 42,
            "missing_capability_ids": [],
            "reason": "",
            "recovery_hint": "",
        },
    ),
    (
        LOAD_MCP_TOOL_SPEC,
        {
            "status": "capability_not_available",
            "reason": "capability_not_available",
            "accepted_ids": [],
            "accepted_members": [],
            "bundle_bytes": 0,
            "documents": [],
            "missing_capability_ids": ["tool:missing"],
            "recovery_hint": "重新发现可用工具。",
        },
    ),
    (
        INVOKE_MCP_TOOL_SPEC,
        {
            "ok": False,
            "status": "unavailable",
            "reason": "invoke_mcp_target_not_resolved",
            "recommendedAction": "Use capability_list then capability_invoke.",
        },
    ),
    # ``list`` returns the registry snapshot without ``ok``.
    (
        MCP_MANAGE_TOOL_SPEC,
        {
            "mcpServers": [],
            "runtimeStatus": "ok",
            "registryMigration": {"applied": False},
            "status": "ok",
        },
    ),
    (MCP_MANAGE_TOOL_SPEC, {"ok": True, "status": "enabled", "serverId": "demo", "tools": []}),
    (
        MCP_MANAGE_TOOL_SPEC,
        {
            "ok": False,
            "status": "migration_failed",
            "reason": "mcp_tools_list_failed",
            "serverId": "demo",
            "diagnostic": {"stage": "list_tools"},
            "lastGoodPreserved": True,
        },
    ),
    (
        LOAD_SKILL_TOOL_SPEC,
        {
            "status": "loaded",
            "name": "demo",
            "revision": "rev3",
            "resource": "SKILL.md",
            "source": "alias:skills",
            "execution_cwd": "F:/skills/demo",
            "execution_path": "SKILL.md",
            "files": ["references/format.md"],
            "content": "# Skill: demo",
        },
    ),
    (
        LOAD_SKILL_TOOL_SPEC,
        {"status": "not_found", "name": "demo", "reason": "not_found", "available": ["other"]},
    ),
    # Atomic bundle load: rejection keeps the reason and no documents.
    (
        LOAD_SKILL_TOOL_SPEC,
        {
            "status": "capability_load_budget_exceeded",
            "name": "demo",
            "reason": "capability_load_budget_exceeded",
            "documents": [],
            "accepted_ids": [],
            "recovery_hint": "整包超预算。",
        },
    ),
    (
        MANAGE_SKILL_TOOL_SPEC,
        {
            "status": "published",
            "name": "demo",
            "revision": "rev4",
            "replaced": False,
            "catalog_revision": "c9",
            "reason": "",
            "action": "publish",
            "draft_path": "skill_drafts/demo",
        },
    ),
    (
        MANAGE_SKILL_TOOL_SPEC,
        {"status": "permission_denied", "reason": "skill_management_requires_owner", "action": "validate"},
    ),
    (
        MANAGE_EXTENSION_TOOL_SPEC,
        {"ok": True, "status": "enabled", "action": "enable", "plugin_id": "demo"},
    ),
    # Unchanged enable keeps the snapshot next to the lifecycle fields.
    (
        MANAGE_EXTENSION_TOOL_SPEC,
        {
            "ok": True,
            "status": "waiting_dependency",
            "action": "enable",
            "plugin_id": "demo",
            "unchanged": True,
            "runtime_status": "waiting_dependency",
            "plugins": [{"plugin_id": "demo", "status": "waiting_dependency"}],
        },
    ),
    (
        MANAGE_EXTENSION_TOOL_SPEC,
        {"ok": False, "status": "not_found", "reason": "plugin_not_configured", "plugin_id": "demo"},
    ),
)


class DeclaredOutputSchemaTests(unittest.TestCase):
    def test_real_branches_validate(self) -> None:
        for spec, payload in REAL_BRANCHES:
            with self.subTest(tool=spec.capability_id, status=str(payload.get("status"))):
                result = validate_tool_spec_result(spec, payload)
                self.assertTrue(result.ok, msg=[f"{e.argument}: {e.detail}" for e in result.errors])

    def test_impossible_shapes_are_rejected(self) -> None:
        cases = (
            (INVOKE_MCP_TOOL_SPEC, {"ok": False, "status": "unavailable"}),
            (MCP_MANAGE_TOOL_SPEC, {"status": 7}),
            (LOAD_SKILL_TOOL_SPEC, {"name": "demo"}),
            (MANAGE_SKILL_TOOL_SPEC, {"status": ["published"]}),
            (MANAGE_EXTENSION_TOOL_SPEC, {"plugins": "not-a-list"}),
        )
        for spec, payload in cases:
            with self.subTest(tool=spec.capability_id):
                self.assertFalse(validate_tool_spec_result(spec, payload).ok)


class HandlerProgramValueTests(unittest.TestCase):
    def test_mcp_success_publishes_value(self) -> None:
        result = mcp_result({"ok": True, "status": "enabled", "serverId": "demo", "tools": []})
        capability = result.capability_result
        self.assertFalse(capability.is_error)
        self.assertTrue(capability.has_value)
        self.assertEqual(capability.value["serverId"], "demo")
        self.assertEqual(capability.status, "enabled")
        # The model-facing text is unchanged by the structured projection.
        self.assertIn('"serverId":"demo"', result.followup_context)

    def test_mcp_list_without_ok_is_not_a_failure(self) -> None:
        result = mcp_result({"mcpServers": [], "runtimeStatus": "ok", "status": "ok"})
        self.assertFalse(result.capability_result.is_error)
        self.assertTrue(result.capability_result.has_value)

    def test_mcp_failure_keeps_reason_and_no_value(self) -> None:
        result = mcp_result({"ok": False, "status": "not_found", "reason": "mcp_server_config_missing"})
        capability = result.capability_result
        self.assertTrue(capability.is_error)
        self.assertFalse(capability.has_value)
        self.assertEqual(capability.reason, "mcp_server_config_missing")

    def test_extension_branches(self) -> None:
        ok = extension_result({"ok": True, "status": "enabled", "plugin_id": "demo", "plugins": []})
        self.assertFalse(ok.capability_result.is_error)
        self.assertEqual(ok.capability_result.value["plugin_id"], "demo")
        failed = extension_result(
            {"ok": False, "status": "not_found", "reason": "plugin_not_configured", "plugin_id": "demo"}
        )
        self.assertTrue(failed.capability_result.is_error)
        self.assertFalse(failed.capability_result.has_value)
        self.assertEqual(failed.capability_result.reason, "plugin_not_configured")

    def test_skill_loaded_value_carries_instructions(self) -> None:
        result = skill_result(
            "load_skill",
            content="<skill_content/>",
            status="loaded",
            name="demo",
            payload={
                "status": "loaded",
                "name": "demo",
                "revision": "rev3",
                "execution_cwd": "F:/skills/demo",
                "execution_path": "SKILL.md",
                "files": [],
                "content": "# Skill: demo",
            },
        )
        capability = result.capability_result
        self.assertFalse(capability.is_error)
        self.assertEqual(capability.value["content"], "# Skill: demo")
        self.assertEqual(capability.value["execution_path"], "SKILL.md")

    def test_skill_failure_states_are_errors(self) -> None:
        for status, reason in (("error", "not_found"), ("permission_denied", "skill_management_requires_owner")):
            with self.subTest(status=status):
                result = skill_result(
                    "manage_skill",
                    content="failed",
                    status=status,
                    name="demo",
                    reason=reason,
                    payload={"status": status, "reason": reason},
                )
                self.assertTrue(result.capability_result.is_error)
                self.assertFalse(result.capability_result.has_value)
                self.assertEqual(result.capability_result.reason, reason)


if __name__ == "__main__":
    unittest.main()
