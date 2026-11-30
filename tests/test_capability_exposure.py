from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from companion_v01.tools.exposure.projection import (
    apply_published_contracts,
    directory_text,
    published_contracts,
    route_invocation,
)
from companion_v01.tools.exposure.projection import apply_exposure_modes
from companion_v01.tools.exposure.session_preferences import read_session_preferences, update_session_preferences
from companion_v01.tools.exposure.resolution import resolve_capability_selection, resolve_tool_handlers
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.capabilities.configuration.storage import load_capability_config, tool_exposure_config, write_capability_config
from companion_v01.tools.protocol.schema import build_openai_native_tool_specs
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.protocol.parsing import normalize_tool_invocation
from companion_v01.tools.protocol.invocation import ToolInvocation
from tests.test_capability_discovery import _DemoHandler


class CountingTool(_DemoHandler):
    policy_accepted_native_tool = True

    def __init__(self, name, *, revision="1"):
        super().__init__(name, name)
        self.contract_revision = revision
        self.calls = []

    def execute(self, *, call, context):
        self.calls.append(dict(call))
        return super().execute(call=call, context=context)


class CapabilityExposureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.alpha, self.beta = CountingTool("demo.alpha"), CountingTool("demo.beta")
        self.engine = SimpleNamespace(tool_handlers={"demo.alpha": self.alpha, "demo.beta": self.beta},
                                      capability_config_base_dir=self.root)
        self.engine._resolve_tool_handlers = lambda capability_selection=None, **_: dict(capability_selection.resolved_handlers)
        # Native execution cases choose their fixture residency explicitly;
        # newly encountered demo IDs now default to on_demand in production.
        self.choose({"demo.alpha": "resident", "demo.beta": "resident"})

    def select(self, session="s", character="a"):
        selection = resolve_capability_selection(self.engine, profile_user_id="alice", session_id=session,
                                                character_pack_id=character)
        modes = read_session_preferences(base_dir=self.root, profile_user_id="alice", memory_coordinates={
            "profile_user_id": "alice", "session_id": session, "character_pack_id": character})
        return apply_exposure_modes(selection, modes)

    def choose(self, modes):
        for name, mode in modes.items():
            result = update_session_preferences(base_dir=self.root, profile_user_id="alice", memory_coordinates={
                "profile_user_id": "alice", "session_id": "s", "character_pack_id": "a"},
                action="set", capability_ids=[name], mode=mode)
            self.assertTrue(result["ok"], result)

    def set_search_enabled(self, enabled):
        result = tool_exposure_config(base_dir=self.root, profile_user_id="alice",
            update=lambda section: (section.update({"searchEnabled": enabled}) or {"ok": True}))
        self.assertTrue(result["ok"], result)
        return result

    def execute(self, selection, call):
        if call["type"] == "capability_invoke":
            call, selection = route_invocation(call, selection)
        invocation = ToolInvocation(name=call["type"], arguments={key: value for key, value in call.items() if key != "type"},
                                    capability_selection=selection)
        invocation = normalize_tool_invocation(self.engine, invocation, profile_user_id="alice", session_id="s", capability_selection=selection)
        return execute_tool_invocation(self.engine, invocation=invocation, profile_user_id="alice", session_id="s",
                                        character_pack_id="a", visual_payload={}, now_ts=1)[0]

    def test_resident_direct_and_deferred_load_invoke_share_real_execution(self):
        self.choose({"demo.beta": "on_demand"})
        self.set_search_enabled(False)
        selection = self.select()
        self.assertIn("demo.alpha", selection.schema_tool_names)
        self.assertNotIn("demo.beta", selection.schema_tool_names)
        self.assertNotIn("capability_search", selection.schema_tool_names)
        undeclared = self.execute(selection, {"type": "demo.beta", "text": "guessed"})
        self.assertFalse(json.loads(undeclared.followup_context)["executed"])
        self.assertEqual(self.beta.calls, [])
        page = json.loads(self.execute(selection, {"type": "capability_list", "limit": 1}).followup_context.split("\n", 1)[1])
        self.assertEqual(len(page["items"]), 1)
        self.assertTrue(page["next_cursor"])
        self.assertIn("demo.beta", directory_text(selection))
        before = build_openai_native_tool_specs(selection.resolved_handlers, allowed_tool_names=selection.schema_tool_names)
        self.assertEqual(self.execute(selection, {"type": "demo.alpha", "text": "direct"}).followup_context, "direct")
        loaded_result = self.execute(selection, {"type": "capability_load", "capability_ids": ["demo.beta"]})
        loaded = loaded_result.tool_instruction_documents[0]
        self.assertNotIn("input_schema", loaded_result.followup_context)
        self.assertEqual(loaded_result.state_updates, {})
        self.assertNotIn("contract_ref", loaded)
        self.assertNotIn("native_schema", loaded)
        call = {"type": "capability_invoke", "capability_id": "demo.beta", "arguments": {"text": "deferred"}}
        self.assertEqual(self.execute(selection, call).followup_context, "deferred")
        after_selection = self.select()
        self.assertEqual(before, build_openai_native_tool_specs(after_selection.resolved_handlers, allowed_tool_names=after_selection.schema_tool_names))
        self.assertEqual(len(self.alpha.calls), 1)
        self.assertEqual(len(self.beta.calls), 1)
        self.assertEqual(self.execute(after_selection, call).followup_context, "deferred")

    def test_handler_lookup_uses_one_admitted_provider_snapshot(self):
        from companion_v01.store import MemoryStore

        self.engine.store = MemoryStore(self.root / "store")
        context = ClientProtocolContext(requested_mode=ClientMode.DESKTOP_PET, effective_mode=ClientMode.DESKTOP_PET)
        dynamic = CountingTool("demo.dynamic")
        dynamic.capability_status = lambda: {"enabled": True, "status": "ready"}
        unavailable = CountingTool("demo.unavailable")
        unavailable.capability_status = lambda: {"enabled": True, "status": "unavailable"}
        builder = Mock(return_value={dynamic.tool_type: dynamic, unavailable.tool_type: unavailable})
        self.engine.plugin_capability_source = SimpleNamespace(build_tool_handlers=builder)
        for client, profile, session, calls in ((context, "alice", "s", 1), (None, "alice", "s", 1),
                                                (None, "", "", 1), (context, "", "s", 0)):
            with self.subTest(client=client, profile=profile, session=session):
                builder.reset_mock()
                handlers = resolve_tool_handlers(self.engine, client_context=client,
                                                 profile_user_id=profile, session_id=session)
                self.assertEqual(builder.call_count, calls)
                self.assertNotIn(unavailable.tool_type, handlers)
                if calls:
                    result = handlers[dynamic.tool_type].execute(
                        call={"type": dynamic.tool_type, "text": "snapshot"},
                        context=ToolExecutionContext("alice", "s", 1, {}))
                    if client is None and profile:
                        self.assertEqual(json.loads(result.followup_context)["reason"], "tool_not_declared")
                        self.assertIs(handlers[dynamic.tool_type]._handler, dynamic)
                    else:
                        self.assertEqual(result.followup_context, "snapshot")
                else:
                    self.assertNotIn(dynamic.tool_type, handlers)

    def test_handler_lookup_reuses_a_supplied_selection_without_discovery(self):
        selection = self.select()
        self.engine.plugin_capability_source = SimpleNamespace(build_tool_handlers=Mock(side_effect=AssertionError("rediscovered")))
        handlers = resolve_tool_handlers(self.engine, capability_selection=selection)
        self.assertEqual(tuple(handlers), selection.tool_names)
        for name, handler in handlers.items():
            self.assertIs(handler, selection.resolved_handlers[name])
        self.engine.plugin_capability_source.build_tool_handlers.assert_not_called()

    def test_compatible_upgrade_uses_current_handler_and_keeps_published_schema(self):
        initial = self.select()
        published = published_contracts(initial)
        updated = CountingTool("demo.alpha", revision="2")
        self.assertEqual(self.alpha.tool_spec(), updated.tool_spec())
        self.engine.tool_handlers["demo.alpha"] = updated
        current = apply_published_contracts(self.select(), published)
        result = self.execute(current, {"type": "demo.alpha", "text": "10"})
        self.assertEqual(result.followup_context, "10")
        self.assertEqual(len(updated.calls), 1)
        self.assertEqual(published_contracts(current), published)
        self.execute(current, {"type": "capability_invoke", "capability_id": "demo.alpha", "arguments": {"text": "10"}})
        self.assertEqual(len(updated.calls), 2)

    def test_published_contracts_skip_unused_discovery_reconstruction(self):
        selection = self.select()
        published = published_contracts(selection)
        with patch("companion_v01.tools.exposure.projection.build_capability_discovery_handlers",
                   side_effect=AssertionError("unused discovery rebuild")):
            frozen = apply_published_contracts(selection, published)
        self.assertEqual(published_contracts(frozen), published)
        for name in ("capability_list", "capability_load", "capability_invoke"):
            self.assertIs(frozen.resolved_handlers[name], selection.resolved_handlers[name])

    def test_published_contracts_reconstruct_missing_discovery_handler(self):
        from companion_v01.tools.exposure.discovery import build_capability_discovery_handlers

        selection = self.select()
        published = published_contracts(selection)
        handlers = dict(selection.resolved_handlers)
        del handlers["capability_list"]
        selection = replace(selection, resolved_handlers=handlers)
        with patch("companion_v01.tools.exposure.projection.build_capability_discovery_handlers",
                   wraps=build_capability_discovery_handlers) as build:
            frozen = apply_published_contracts(selection, published)
        build.assert_called_once()
        self.assertIn("capability_list", frozen.resolved_handlers)
        self.assertEqual(published_contracts(frozen), published)

    def test_identical_contract_rebinds_to_fresh_handler_without_reloading(self):
        initial = self.select()
        published = published_contracts(initial)
        updated = CountingTool("demo.alpha", revision="1")
        self.engine.tool_handlers["demo.alpha"] = updated
        # Even a selection constructed before replacement must resolve the new executor.
        frozen = apply_published_contracts(initial, published)
        self.assertEqual(self.execute(frozen, {"type": "demo.alpha", "text": "new runtime"}).followup_context,
                         "new runtime")
        self.assertEqual(len(updated.calls), 1)
        self.assertEqual(self.alpha.calls, [])
        self.assertEqual(published_contracts(self.select()), published)

    def test_dispatch_resolves_binding_once_and_rechecks_current_authority_once(self):
        for deferred in (False, True):
            with self.subTest(deferred=deferred):
                call = ({"type": "capability_invoke", "capability_id": "demo.alpha",
                         "arguments": {"text": "retained"}} if deferred else
                        {"type": "demo.alpha", "text": "retained"})
                self.alpha.retain_invocation = Mock(return_value=self.alpha)
                self.alpha.release_invocation = Mock()
                with patch("companion_v01.tools.exposure.resolution.resolve_capability_selection",
                           wraps=resolve_capability_selection) as resolver:
                    selection = self.select()
                    resolver.reset_mock()
                    result = self.execute(selection, call)
                self.assertEqual(result.followup_context, "retained")
                self.assertEqual(resolver.call_count, 2)
                self.alpha.retain_invocation.assert_called_once_with()
                self.alpha.release_invocation.assert_called_once_with()

    def test_retained_binding_rechecks_removal_replacement_and_revocation_before_dispatch(self):
        from companion_v01.execution.broker.service import ExecutorBroker

        for change in ("remove", "replace", "revoke", "resolver_failure"):
            with self.subTest(change=change):
                original = CountingTool("demo.alpha")
                replacement = CountingTool("demo.alpha", revision="2")
                self.engine.tool_handlers["demo.alpha"] = original
                selection = self.select()
                original.retain_invocation = Mock(return_value=original)
                original.release_invocation = Mock()
                original.invocation_grant_active = Mock(return_value=True)
                broker = ExecutorBroker(None)
                self.engine.executor_broker = broker
                execute = broker.execute_server_local

                def after_retention(**kwargs):
                    original.retain_invocation.assert_called_once_with()
                    if change == "remove":
                        self.engine.tool_handlers.pop("demo.alpha")
                    elif change == "replace":
                        self.engine.tool_handlers["demo.alpha"] = replacement
                    elif change == "revoke":
                        original.invocation_grant_active.return_value = False
                    else:
                        with patch.object(selection.capability_catalog, "_resolve_handler",
                                   side_effect=RuntimeError("resolver stopped")):
                            return execute(**kwargs)
                    return execute(**kwargs)

                with patch.object(broker, "execute_server_local", side_effect=after_retention):
                    result = self.execute(selection, {"type": "demo.alpha", "text": "pinned"})
                if change == "replace":
                    self.assertEqual(result.followup_context, "pinned")
                    self.assertEqual(len(original.calls), 1)
                else:
                    reason = ("capability_resolution_failed" if change == "resolver_failure"
                              else "capability_not_available")
                    self.assertEqual(result.capability_result.reason, reason)
                    self.assertEqual(original.calls, [])
                self.assertEqual(replacement.calls, [])
                original.release_invocation.assert_called_once_with()

    def test_retained_binding_releases_after_business_exception(self):
        selection = self.select()
        self.alpha.retain_invocation = Mock(return_value=self.alpha)
        self.alpha.release_invocation = Mock()
        self.alpha.execute = Mock(side_effect=RuntimeError("business failure"))
        result = self.execute(selection, {"type": "demo.alpha", "text": "failure"})
        self.assertEqual(result.state_updates["capability_execution"]["status"], "execution_unknown")
        self.alpha.execute.assert_called_once()
        self.alpha.retain_invocation.assert_called_once_with()
        self.alpha.release_invocation.assert_called_once_with()

    def test_legacy_carrier_reference_is_ignored_but_live_removal_blocks_execution(self):
        selection = self.select()
        call = {"type": "capability_invoke", "capability_id": "demo.alpha", "contract_ref": "old-public-reference", "arguments": {"text": "x"}}
        self.alpha.contract_revision = "2"
        result = self.execute(selection, call)
        self.assertEqual(result.followup_context, "x")
        self.assertEqual(len(self.alpha.calls), 1)
        self.engine.tool_handlers.pop("demo.alpha")
        result = self.execute(selection, {"type": "demo.alpha", "text": "x"})
        self.assertIn("capability_not_available", result.followup_context)
        self.assertEqual(len(self.alpha.calls), 1)

    def test_reference_is_not_authority_or_a_cross_scope_requirement(self):
        selection = self.select()
        for other in (self.select(session="other"), self.select(character="other")):
            result = self.execute(other, {"type": "capability_invoke", "capability_id": "demo.alpha", "arguments": {"text": "x"}})
            self.assertEqual(result.followup_context, "x")
        self.assertEqual(len(self.alpha.calls), 2)

    def test_admitted_call_pins_implementation_but_still_obeys_removal(self):
        selection = self.select()
        bound = selection.resolved_handlers["demo.alpha"].bind_for_execution()
        ctx = ToolExecutionContext(profile_user_id="alice", session_id="s", now_ts=1, visual_payload={})
        admission = bound.admit_execution(call={"type": "demo.alpha", "text": "x"}, context=ctx)
        updated = CountingTool("demo.alpha", revision="2")
        self.engine.tool_handlers["demo.alpha"] = updated
        result = bound.execute_admitted(call=admission.call, context=ctx)
        self.assertEqual(result.followup_context, "x")
        self.assertEqual(len(self.alpha.calls), 1)
        self.assertEqual(updated.calls, [])
        self.engine.tool_handlers.pop("demo.alpha")
        self.assertIn("capability_not_available", bound.execute_admitted(call=admission.call, context=ctx).followup_context)
        self.assertEqual(len(self.alpha.calls), 1)

    def test_stale_general_settings_cannot_undo_session_choices(self):
        stale_settings = load_capability_config(base_dir=self.root, profile_user_id="alice")
        self.choose({"demo.alpha":"on_demand"})
        write_capability_config(base_dir=self.root,profile_user_id="alice",config=stale_settings)
        self.assertEqual(read_session_preferences(base_dir=self.root,profile_user_id="alice",
            memory_coordinates={"profile_user_id":"alice","session_id":"s","character_pack_id":"a"})["demo.alpha"],"on_demand")

    def test_changing_residency_does_not_revoke_valid_calls(self):
        old = self.select()
        self.choose({"demo.alpha": "on_demand"})
        self.assertEqual(self.execute(old, {"type": "demo.alpha", "text": "still valid"}).followup_context, "still valid")
        self.assertNotIn("demo.alpha", self.select().schema_tool_names)

    def test_concurrent_session_preferences_have_one_winner_without_lost_update(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from companion_v01.tools.exposure.session_preferences import session_revision
        before=read_session_preferences(base_dir=self.root,profile_user_id="alice",memory_coordinates={"profile_user_id":"alice","session_id":"s","character_pack_id":"a"})
        revision=session_revision(before)
        barrier=Barrier(2)
        def save(name):
            barrier.wait(timeout=3)
            return update_session_preferences(base_dir=self.root,profile_user_id="alice",
                memory_coordinates={"profile_user_id":"alice","session_id":"s","character_pack_id":"a"},action="set",capability_ids=[name],mode="on_demand",expected_revision=revision)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(save,("demo.alpha","demo.beta")))
        self.assertEqual(sum(result["ok"] for result in results),1)
        self.assertEqual(next(result for result in results if not result["ok"])["status"],"conflict")

    def test_child_ceiling_restricts_directory_load_and_invoke_together(self):
        from companion_v01.tools.exposure.resolution import restrict_capability_selection
        parent = self.select()
        child = restrict_capability_selection(parent,allowed_tool_names=("demo.alpha","capability_list","capability_load","capability_invoke"))
        result = self.execute(child,{"type":"capability_list"})
        self.assertNotIn("demo.beta",result.followup_context)
        result = self.execute(child,{"type":"capability_load","capability_ids":["demo.beta"]})
        self.assertIn("capability_not_available",result.followup_context)
        result = self.execute(child,{"type":"capability_invoke","capability_id":"demo.beta",
                                     "arguments":{"text":"forbidden"}})
        self.assertEqual(self.beta.calls,[])
        self.assertNotEqual(result.followup_context,"forbidden")

    def test_execution_does_not_hash_catalog_for_admission_or_dispatch(self):
        from unittest.mock import patch
        selection = self.select()
        with patch('companion_v01.tools.exposure.discovery.contract_snapshot', side_effect=AssertionError("no execution snapshots")):
            result = self.execute(selection, {"type":"demo.alpha", "text":"one"})
            invoked = self.execute(selection, {"type":"capability_invoke", "capability_id":"demo.alpha", "arguments":{"text":"two"}})
        self.assertEqual(result.followup_context, "one")
        self.assertEqual(invoked.followup_context, "two")

    def test_removed_target_returns_a_paired_unavailable_envelope(self):
        selection = self.select()
        self.engine.tool_handlers.pop("demo.alpha")
        invocation = normalize_tool_invocation(self.engine, ToolInvocation(name="demo.alpha", arguments={"text":"gone"},
            id="removed-call", capability_selection=selection), profile_user_id="alice", session_id="s", capability_selection=selection)
        result, envelope = execute_tool_invocation(self.engine, invocation=invocation,
            profile_user_id="alice", session_id="s", character_pack_id="a", visual_payload={}, now_ts=1)
        self.assertEqual(envelope.invocation_id, "removed-call")
        self.assertEqual(envelope.status, "unavailable")
        self.assertFalse(envelope.data["executed"])
        self.assertTrue(result.capability_result.is_error)
        self.assertEqual(self.alpha.calls, [])

    def test_current_schema_and_risk_apply_while_display_is_frozen(self):
        from unittest.mock import patch
        from capcore import validate_tool_spec_args
        from companion_v01.execution.broker.service import ExecutorBroker
        original = self.select()
        published = published_contracts(original)

        class CurrentTool(CountingTool):
            def tool_spec(self):
                return replace(super().tool_spec(), risk="high", confirm="always", schema_hash="",
                    input_schema={"type":"object", "additionalProperties":False,
                        "properties":{"text":{"type":"string"}, "count":{"type":"integer"}},
                        "required":["text","count"]})

            def normalize_call(self, value):
                args = self.call_arguments(value)
                return dict(value) if validate_tool_spec_args(self.tool_spec(), args).ok else None

        current = CurrentTool("demo.alpha", revision="2")
        self.engine.tool_handlers["demo.alpha"] = current
        frozen = apply_published_contracts(original, published)
        rejected = self.execute(frozen, {"type":"demo.alpha", "text":"missing count"})
        self.assertIn("count", rejected.followup_context)
        self.assertEqual(current.calls, [])
        broker = ExecutorBroker(None)
        self.engine.executor_broker = broker
        with patch.object(broker, "execute_server_local", wraps=broker.execute_server_local) as dispatch:
            result = self.execute(frozen, {"type":"demo.alpha", "text":"valid", "count":1})
        self.assertEqual(result.followup_context, "valid")
        spec = dispatch.call_args.kwargs["policy_spec"]
        self.assertEqual((spec.risk, spec.confirm), ("high", "always"))
        self.assertEqual(published_contracts(frozen), published)

    def test_public_reference_removal_preserves_same_named_business_argument(self):
        class BusinessTool(CountingTool):
            def tool_spec(self):
                spec = super().tool_spec()
                schema = {**spec.input_schema, "properties":{**spec.input_schema["properties"],
                    "contract_ref":{"type":"string"}}}
                return replace(spec, input_schema=schema, schema_hash="")

            def normalize_call(self, value):
                normalized = super().normalize_call(value)
                if normalized is not None:
                    normalized["contract_ref"] = value["contract_ref"]
                return normalized

        handler = BusinessTool("demo.alpha")
        self.engine.tool_handlers["demo.alpha"] = handler
        result = self.execute(self.select(), {"type":"capability_invoke", "capability_id":"demo.alpha",
            "contract_ref":"obsolete-public-reference", "arguments":{"text":"ok", "contract_ref":"business-17"}})
        self.assertEqual(result.followup_context, "ok")
        self.assertEqual(handler.calls[0]["contract_ref"], "business-17")

    def test_scheduling_uses_current_schema_and_preserves_new_business_background(self):
        original = self.select()

        class BusinessBackground(CountingTool):
            def tool_spec(self):
                spec = super().tool_spec()
                return replace(spec, schema_hash="", input_schema={**spec.input_schema,
                    "properties":{**spec.input_schema["properties"], "background":{"type":"string"}},
                    "required":["text", "background"]})

            def normalize_call(self, value):
                return dict(value)

        current = BusinessBackground("demo.alpha", revision="2")
        self.engine.tool_handlers["demo.alpha"] = current
        result = self.execute(original, {"type":"demo.alpha", "text":"ok",
            "background":"business value", "host_background":False})
        self.assertEqual(result.followup_context, "ok")
        self.assertEqual(current.calls[0]["background"], "business value")
        self.assertNotIn("host_background", current.calls[0])
