from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from dataclasses import replace

from jsonschema import validate

from capcore import CapabilityToolSpec

import config
from companion_v01.tools.exposure.discovery import CapabilityDiscoveryCatalog
from companion_v01.tools.definitions.discovery import CAPABILITY_LOAD_TOOL_SPEC, CAPABILITY_SEARCH_TOOL_SPEC
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext, default_capabilities_for_mode
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs
from companion_v01.tools.contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult
from companion_v01.tools.protocol.native import build_native_tool_decision_plan
from companion_v01.tools.execution.preparation import validate_tool_call
from companion_v01.tools.protocol.invocation import TOOL_CAPABILITY_SELECTION_FIELD


class _DemoHandler(BaseToolHandler):
    def __init__(self, capability_id: str, display_name: str) -> None:
        self.tool_type = capability_id
        self._spec = CapabilityToolSpec(
            capability_id=capability_id,
            display_name=display_name,
            description=f"Deterministic {display_name} capability",
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
            output_schema={"type": "object"},
            risk="low",
            confirm="never",
            effects=(),
            visible_in=("desktop",),
        )

    def tool_spec(self):
        return self._spec

    def normalize_call(self, value):
        if not isinstance(value, dict) or str(value.get("type") or "") != self.tool_type:
            return None
        text = value.get("text")
        if not isinstance(text, str):
            return None
        return {"type": self.tool_type, "text": text}

    def execute(self, *, call, context) -> ToolExecutionResult:
        return ToolExecutionResult(tool_type=self.tool_type, followup_context=str(call.get("text") or ""))


def _engine() -> SimpleNamespace:
    handlers = {
        f"demo.{name}": _DemoHandler(f"demo.{name}", name.title())
        for name in ("alpha", "beta", "gamma")
    }
    engine = SimpleNamespace(tool_handlers=handlers)
    engine._resolve_tool_handlers = lambda capability_selection=None, **_: {
        name: handler
        for name, handler in dict(getattr(capability_selection, "resolved_handlers", {}) or {}).items()
    }
    return engine


class CapabilityDiscoveryTests(unittest.TestCase):
    def test_search_is_short_paginated_and_cursor_is_scope_bound(self) -> None:
        engine = _engine()
        catalog = CapabilityDiscoveryCatalog(
            engine.tool_handlers,
            profile_user_id="alice",
            session_id="session-1",
            client_mode="desktop_pet",
            cursor_secret=b"test-discovery-secret",
        )
        first = catalog.search(limit=1)
        self.assertEqual(first["status"], "ok")
        self.assertEqual(len(first["items"]), 1)
        self.assertEqual(set(first["items"][0]), {"capability_id", "display_name", "description", "kind"})
        self.assertEqual(first["items"][0]["kind"], "tool")
        self.assertNotIn("input_schema", first["items"][0])
        self.assertEqual(first["items"][0]["description"], "Alpha")
        self.assertNotIn("catalog_revision", first)
        validate(first, CAPABILITY_SEARCH_TOOL_SPEC.output_schema)
        self.assertTrue(first["next_cursor"])

        second = catalog.search(cursor=first["next_cursor"], limit=1)
        self.assertEqual(second["status"], "ok")
        self.assertNotEqual(first["items"][0]["capability_id"], second["items"][0]["capability_id"])

        tampered = catalog.search(cursor=first["next_cursor"] + "x", limit=1)
        self.assertEqual(tampered["reason"], "cursor_invalid")
        changed_query = catalog.search(query="alpha", cursor=first["next_cursor"], limit=1)
        self.assertEqual(changed_query["reason"], "cursor_invalid")

        other_scope = CapabilityDiscoveryCatalog(
            engine.tool_handlers,
            profile_user_id="bob",
            session_id="session-1",
            client_mode="desktop_pet",
            cursor_secret=b"test-discovery-secret",
        )
        self.assertEqual(
            other_scope.search(cursor=first["next_cursor"], limit=1)["reason"],
            "cursor_invalid",
        )

    def test_load_requires_exact_available_ids_and_returns_full_schema(self) -> None:
        engine = _engine()
        catalog = CapabilityDiscoveryCatalog(
            engine.tool_handlers,
            profile_user_id="alice",
            session_id="session-1",
        )
        loaded = catalog.load(["demo.alpha"])
        self.assertEqual(loaded["status"], "ok")
        self.assertEqual(loaded["accepted_ids"], ["demo.alpha"])
        bundle = loaded["documents"][0]
        self.assertEqual(bundle["kind"], "capability_bundle")
        self.assertEqual(len(bundle["members"]), 1)
        member = bundle["members"][0]
        self.assertEqual(member["kind"], "tool")
        self.assertEqual(member["id"], "demo.alpha")
        self.assertNotIn("contract_ref", json.dumps(loaded))
        self.assertNotIn("native_schema", json.dumps(loaded))
        self.assertNotIn("loaded_capability_ids", loaded)
        self.assertIn("text: string", member["content"])
        self.assertIn("Deterministic Alpha capability", member["content"])
        self.assertNotIn("catalog_revision", loaded)
        self.assertEqual(catalog.search(query="Deterministic")["match_count"], 3)

        alias = catalog.load(["demo_alpha"])
        self.assertEqual(alias["reason"], "capability_not_available")
        duplicate = catalog.load(["demo.alpha", "demo.alpha"])
        self.assertEqual(duplicate["status"], "ok")
        self.assertEqual(len(duplicate["documents"][0]["members"]), 1)

    def test_short_purpose_does_not_truncate_full_conditions_or_search(self) -> None:
        handler = _DemoHandler("demo.long", "Read a controlled resource")
        description = ("先读取实际来源，再核验权限。" * 200) + "Only use for an explicit owner request."
        handler._spec = replace(handler.tool_spec(), description=description)
        catalog = CapabilityDiscoveryCatalog({handler.tool_type: handler}, profile_user_id="alice", session_id="s")
        short = catalog.search(query="explicit owner request")["items"][0]
        self.assertEqual(short["description"], handler.tool_spec().display_name)
        self.assertLess(len(json.dumps(short)), len(description))
        loaded = catalog.load([handler.tool_type])
        self.assertIn(description, loaded["documents"][0]["members"][0]["content"])

    def test_migrated_g1_uses_fixed_tools_and_loading_never_adds_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            engine = _engine()
            engine.capability_config_base_dir = Path(temp)
            with patch.object(config, "ENABLE_PROGRESSIVE_CAPABILITY_DISCOVERY", True):
                first = resolve_capability_selection(engine, profile_user_id="alice", session_id="s")
                fixed = {"capability_list", "capability_load", "capability_invoke", "capability_search", "manage_tool_exposure"}
                self.assertEqual(set(first.schema_tool_names), fixed)
                self.assertIn("demo.alpha", first.resolved_handlers)
                result = first.resolved_handlers["capability_load"].execute(
                    call={"type": "capability_load", "capability_ids": ["demo.alpha"]},
                    context=ToolExecutionContext(profile_user_id="alice", session_id="s", now_ts=1, visual_payload={}))
                self.assertFalse(result.state_updates)
                receipt = json.loads(result.followup_context.split("\n", 1)[1])
                self.assertEqual(receipt["accepted_ids"], ["demo.alpha"])
                self.assertNotIn("snapshot_status", receipt)
                self.assertNotIn("catalog_revision", receipt)
                self.assertIn("capability_invoke", receipt["invocation"])
                validate(receipt, CAPABILITY_LOAD_TOOL_SPEC.output_schema)
                bundle = result.tool_instruction_documents[0]
                self.assertEqual(bundle["kind"], "capability_bundle")
                self.assertIn("Deterministic Alpha capability", bundle["members"][0]["content"])
                second = resolve_capability_selection(engine, profile_user_id="alice", session_id="s")
                self.assertEqual(first.schema_tool_names, second.schema_tool_names)
                selected = resolve_capability_selection(engine, profile_user_id="alice", session_id="s")
                self.assertNotIn("demo.alpha", selected.schema_tool_names)
                self.assertNotIn("demo.beta", selected.schema_tool_names)

    def test_query_miss_is_distinct_from_empty_catalog_and_changed_cursor(self):
        catalog = CapabilityDiscoveryCatalog(_engine().tool_handlers, profile_user_id="alice", session_id="s")
        for query in ("天气", "Alpha Beta", "absent"):
            result = catalog.search(query=query)
            self.assertEqual(result["items"], [])
            self.assertEqual(result["status"], "ok")
        self.assertEqual(catalog.load(["demo.alpha"])["status"], "ok")
        cursor = catalog.search(limit=1)["next_cursor"]
        changed = CapabilityDiscoveryCatalog({"demo.alpha": _engine().tool_handlers["demo.alpha"]},
                                            profile_user_id="alice", session_id="s")
        self.assertEqual(changed.search(cursor=cursor)["reason"], "cursor_stale")
        empty = CapabilityDiscoveryCatalog({}, profile_user_id="alice", session_id="s")
        self.assertEqual(empty.search()["items"], [])
        self.assertEqual(empty.load(["demo.alpha"])["reason"], "capability_not_available")

    def test_discovery_tool_error_does_not_claim_schema_loaded(self) -> None:
        engine = _engine()
        selection = resolve_capability_selection(
            engine,
            client_context=None,
            profile_user_id="alice",
            session_id="session-1",
        )
        result = selection.resolved_handlers["capability_load"].execute(
            call={"type": "capability_load", "capability_ids": ["missing.capability"]},
            context=SimpleNamespace(),
        )
        self.assertEqual(json.loads(result.followup_context)["reason"], "capability_not_available")
        validate(json.loads(result.followup_context), CAPABILITY_LOAD_TOOL_SPEC.output_schema)
        self.assertNotIn("capability_discovery", result.state_updates)

    def test_capability_list_and_search_mix_tools_and_skills_with_kind_filter_and_allowlist_ceiling(self) -> None:
        from companion_v01.skills.registry import SkillRegistry
        from companion_v01.tools.exposure.discovery import build_capability_discovery_handlers
        from companion_v01.tools.exposure.models import CapabilitySelection

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bundled = root / "bundled"
            managed = root / "managed"
            workspace = root / "workspace"
            bundled.mkdir()
            managed.mkdir()
            workspace.mkdir()
            (managed / "alpha-skill").mkdir()
            (managed / "alpha-skill" / "SKILL.md").write_text(
                "---\nname: alpha-skill\ndescription: Alpha workflow guide\nmetadata:\n  required_tools:\n    - demo.alpha\n---\n\nAlpha skill instructions.\n",
                encoding="utf-8",
            )
            (managed / "blocked-skill").mkdir()
            (managed / "blocked-skill" / "SKILL.md").write_text(
                "---\nname: blocked-skill\ndescription: Blocked workflow\nmetadata:\n  required_tools:\n    - missing.tool\n---\n\nBlocked.\n",
                encoding="utf-8",
            )
            registry = SkillRegistry(
                bundled_root=bundled,
                managed_root=managed,
                execution_workspace_root=workspace,
            )
            handlers = _engine().tool_handlers
            discovery, catalog = build_capability_discovery_handlers(
                handlers,
                profile_user_id="alice",
                session_id="session-1",
                skill_registry=registry,
            )
            all_handlers = {**handlers, **discovery}
            selection = CapabilitySelection(
                light_hints=(),
                tool_names=tuple(sorted(all_handlers)),
                module_names=(),
                schema_tool_names=tuple(sorted(discovery)),
                resolved_handlers=all_handlers,
                capability_catalog=catalog,
            )
            ctx = ToolExecutionContext(
                profile_user_id="alice",
                session_id="session-1",
                now_ts=1,
                visual_payload={},
                capability_selection=selection,
            )

            # kind="all" (default) mixes tools and eligible skills, excluding blocked-skill
            all_res = json.loads(
                discovery["capability_list"]
                .execute(call={"type": "capability_list"}, context=ctx)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual(all_res["status"], "ok")
            ids_all = {item["capability_id"]: item["kind"] for item in all_res["items"]}
            self.assertEqual(ids_all["demo.alpha"], "tool")
            self.assertEqual(ids_all["skill:alpha-skill"], "skill")
            self.assertNotIn("skill:blocked-skill", ids_all)

            # kind="skill" returns only skills
            skill_res = json.loads(
                discovery["capability_list"]
                .execute(call={"type": "capability_list", "kind": "skill"}, context=ctx)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual([item["capability_id"] for item in skill_res["items"]], ["skill:alpha-skill"])
            self.assertEqual(skill_res["items"][0]["kind"], "skill")

            # kind="tool" returns only tools
            tool_res = json.loads(
                discovery["capability_list"]
                .execute(call={"type": "capability_list", "kind": "tool"}, context=ctx)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual([item["kind"] for item in tool_res["items"]], ["tool", "tool", "tool"])

            # capability_search supports kind filter too
            search_skill = json.loads(
                discovery["capability_search"]
                .execute(call={"type": "capability_search", "query": "alpha", "kind": "skill"}, context=ctx)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual([item["capability_id"] for item in search_skill["items"]], ["skill:alpha-skill"])
            search_tool = json.loads(
                discovery["capability_search"]
                .execute(call={"type": "capability_search", "query": "alpha", "kind": "tool"}, context=ctx)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual([item["capability_id"] for item in search_tool["items"]], ["demo.alpha"])

            # Cursor binds kind; changing kind rejects cursor_invalid; changing skill catalog invalidates cursor_stale
            page1 = catalog.list(limit=2, kind="all")
            self.assertTrue(page1["next_cursor"])
            self.assertEqual(catalog.list(cursor=page1["next_cursor"], limit=2, kind="tool")["reason"], "cursor_invalid")
            (managed / "zeta-skill").mkdir()
            (managed / "zeta-skill" / "SKILL.md").write_text(
                "---\nname: zeta-skill\ndescription: Zeta workflow\n---\n\nZeta.\n",
                encoding="utf-8",
            )
            _, updated_catalog = build_capability_discovery_handlers(
                handlers,
                profile_user_id="alice",
                session_id="session-1",
                skill_registry=registry,
            )
            self.assertEqual(updated_catalog.list(cursor=page1["next_cursor"], limit=2, kind="all")["reason"], "cursor_stale")

            # restricted(None) keeps skills; explicit allowlist without load_skill hides skills
            self.assertIs(catalog.restricted(None), catalog)
            self.assertEqual(
                [item["capability_id"] for item in catalog.restricted(None).list(kind="skill")["items"]],
                ["skill:alpha-skill", "skill:zeta-skill"],
            )
            allowlist_ctx = ToolExecutionContext(
                profile_user_id="alice",
                session_id="session-1",
                now_ts=1,
                visual_payload={},
                capability_selection=CapabilitySelection(
                    light_hints=(),
                    tool_names=tuple(sorted(all_handlers)),
                    module_names=(),
                    schema_tool_names=tuple(sorted(discovery)),
                    resolved_handlers=all_handlers,
                    capability_catalog=catalog,
                    execution_allowlist=("capability_list", "demo.alpha"),
                ),
            )
            blocked_skill_list = json.loads(
                discovery["capability_list"]
                .execute(call={"type": "capability_list", "kind": "skill"}, context=allowlist_ctx)
                .followup_context.split("\n", 1)[1]
            )
            self.assertEqual(blocked_skill_list["items"], [])
            self.assertEqual(blocked_skill_list["reason"], "catalog_empty")


if __name__ == "__main__":
    unittest.main()
