"""Retired names cross one migration boundary without changing wire history."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest

from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.capabilities.configuration.approval_policy import normalize_approval_policy_config
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.tools.exposure.contracts import contract_snapshot
from companion_v01.tools.exposure.preferences import read_initial_preferences
from companion_v01.tools.exposure.projection import apply_exposure_modes, apply_published_contracts, published_contracts, route_invocation
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.protocol.invocation import NATIVE_OPENAI, ToolInvocation
from companion_v01.tools.protocol.names import LEGACY_TOOL_NAMES
from companion_v01.tools.protocol.parsing import normalize_tool_invocation
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs
from tests.test_capability_exposure import CountingTool
from tests.test_host_tool_jobs import _Engine, _Handler


class ToolNameMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.handlers = {name: CountingTool(name) for name in LEGACY_TOOL_NAMES.values()}
        self.engine = SimpleNamespace(tool_handlers=self.handlers, capability_config_base_dir=Path(self.temp.name))
        from companion_v01.tools.exposure.session_preferences import update_session_preferences
        update_session_preferences(base_dir=self.temp.name,profile_user_id="p",memory_coordinates={"profile_user_id":"p","session_id":"s","character_pack_id":"c"},action="set",capability_ids=list(self.handlers),mode="resident")
        self.engine._resolve_tool_handlers = lambda capability_selection=None, **_: dict(
            capability_selection.resolved_handlers if capability_selection else self.handlers)

    @staticmethod
    def wire_call(name, arguments, call_id="legacy-42"):
        from companion_v01.model_runtime.runtime import LLMRuntime
        runtime = LLMRuntime.__new__(LLMRuntime)
        return runtime._extract_native_tool_calls({"choices":[{"message":{"tool_calls":[{"id":call_id,"type":"function","function":{"name":name,"arguments":json.dumps(arguments)}}]}}]})[0]

    def select(self):
        return resolve_capability_selection(self.engine, profile_user_id="p", session_id="s", character_pack_id="c")

    def test_native_and_legacy_calls_keep_original_wire_identity(self):
        for old, new in LEGACY_TOOL_NAMES.items():
            with self.subTest(old=old):
                direct = ToolInvocation(name=old, arguments={"text": "original"}, source=NATIVE_OPENAI, id="provider-42")
                self.assertEqual((direct.name, direct.model_name, direct.id), (new, old, "provider-42"))
                self.assertEqual(direct.model_arguments, {"text": "original"})
                call = self.wire_call(old, {"text":"original"})
                before = copy.deepcopy(call)
                invocation = normalize_tool_invocation(self.engine, call, capability_selection=self.select())
                self.assertEqual((invocation.name, invocation.model_name, invocation.id), (new, old, "legacy-42"))
                self.assertEqual(invocation.model_arguments, {"text": "original"})
                self.assertEqual(call, before)

    def test_new_schemas_and_directory_only_publish_current_names(self):
        selection = self.select()
        names = {item["function"]["name"] for item in build_openai_native_tool_specs(
            selection.resolved_handlers, allowed_tool_names=selection.schema_tool_names)}
        self.assertFalse(names.intersection(LEGACY_TOOL_NAMES))
        self.assertTrue(set(LEGACY_TOOL_NAMES.values()).issubset(names))
        loaded = selection.capability_catalog.load(["exec_run", "run_command"])
        self.assertEqual([item["capability_id"] for item in loaded["capabilities"]], ["run_command"])

    def test_generic_carrier_resolves_old_target_but_retains_outer_arguments(self):
        outer = {"capability_id": "workspace_write", "arguments": {"text": "payload"}}
        call = self.wire_call("capability_invoke", outer, "provider-42")
        routed, selection = route_invocation(call, self.select())
        invocation = normalize_tool_invocation(self.engine, routed, capability_selection=selection)
        self.assertEqual(invocation.name, "write_file")
        self.assertEqual(invocation.model_name, "capability_invoke")
        self.assertEqual(invocation.model_arguments, outer)
        self.assertEqual(invocation.id, "provider-42")

    def test_frozen_old_declaration_survives_without_rewriting_snapshot(self):
        selection = self.select()
        old_snapshot = contract_snapshot(CountingTool("exec_run"), scope=selection.capability_catalog.scope)
        saved = {"exec_run": old_snapshot}
        before = copy.deepcopy(saved)
        frozen = apply_published_contracts(selection, saved)
        self.assertEqual(published_contracts(frozen), before)
        invocation = normalize_tool_invocation(self.engine, self.wire_call("exec_run", {"text":"payload"}), capability_selection=frozen)
        self.assertEqual(invocation.name, "run_command")
        self.assertIsNotNone(frozen.capability_catalog.current_handler("exec_run"))
        self.assertEqual(saved, before)

    def test_saved_modes_keep_permissions_and_explicit_new_key_wins(self):
        for entries in (
            {"exec_run": "disabled", "run_command": "trusted_auto_allow"},
            {"run_command": "trusted_auto_allow", "tool.exec_run": "disabled"},
        ):
            policy = normalize_approval_policy_config({"capabilityModes": entries})["capabilityModes"]
            self.assertEqual(policy["run_command"], "trusted_auto_allow")
            self.assertNotIn("exec_run", policy)
        old_only = normalize_approval_policy_config({"capabilityModes": {"exec_run": "disabled"}})
        self.assertEqual(old_only["capabilityModes"]["run_command"], "disabled")
        from companion_v01.capabilities.configuration.storage import tool_exposure_config
        tool_exposure_config(base_dir=self.temp.name, profile_user_id="p", update=lambda section: (
            section.update({"toolModes": {"exec_run": "on_demand", "run_command": "catalog_only"}}) or {"ok": True}))
        exposure = read_initial_preferences(base_dir=self.temp.name, profile_user_id="p")
        self.assertNotIn("exec_run", exposure["toolModes"])
        self.assertEqual(exposure["toolModes"]["run_command"], "resident")

    def test_frozen_old_native_declaration_executes_current_deferred_handler(self):
        from companion_v01.tools.execution.dispatch import execute_tool_invocation
        selection = apply_exposure_modes(self.select(), {"run_command":"on_demand"})
        saved = {"exec_run": contract_snapshot(CountingTool("exec_run"), scope=selection.capability_catalog.scope)}
        frozen = apply_published_contracts(selection, saved)
        before = copy.deepcopy(published_contracts(frozen))
        invocation = normalize_tool_invocation(self.engine, self.wire_call("exec_run", {"text":"payload"}, "old-provider-id"), capability_selection=frozen)
        result, envelope = execute_tool_invocation(self.engine, invocation=invocation, profile_user_id="p", session_id="s", character_pack_id="c", visual_payload={}, now_ts=1)
        self.assertEqual(result.followup_context, "payload")
        self.assertEqual(self.handlers["run_command"].calls[0]["type"], "run_command")
        self.assertEqual(envelope.invocation_id, "old-provider-id")
        self.assertEqual(published_contracts(frozen), before)

    def test_queued_legacy_job_restores_current_handler_and_keeps_stored_identity(self):
        class WriteHandler(_Handler):
            tool_type = "write_file"

        handler = WriteHandler(started=threading.Event(), release=threading.Event())
        handler.release.set()
        store = HostJobStore(Path(self.temp.name) / "jobs.db")
        runner = BackgroundTaskRunner({"host-jobs": 1})
        self.addCleanup(runner.close)
        runtime = HostToolJobRuntime(engine=_Engine(handler), store=store, background_tasks=runner,
            conversation_ref_issuer=lambda _: "isolated", terminal_callback=lambda _: True)
        created = store.create(owner=HostJobOwner("p", "s"), capability_source="tool", capability_id="workspace_write",
            payload={"call": {"type": "workspace_write", "path": "a.txt", "content": "data"}},
            idempotency_key="legacy-job", argument_fingerprint="historical", tool_call_id="provider-42")
        job = store.get(created["job_id"], owner=HostJobOwner("p", "s"))
        runtime._execute_in_scope(job, {})
        self.assertEqual(handler.calls[0]["call"]["type"], "write_file")
        self.assertEqual(store.get(job.job_id, owner=job.owner).capability_id, "workspace_write")
        self.assertEqual(job.tool_call_id, "provider-42")
