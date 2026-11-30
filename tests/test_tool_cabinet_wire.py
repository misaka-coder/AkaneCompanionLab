"""Tool-cabinet acceptance at the actual, local provider request boundary.

The real MemcoreManager, LLMRuntime, native parser, dispatch and HostToolJobRuntime
are used. Only provider responses and unrelated retrieval/persona inputs are fixed
by the existing wire fixture. No socket connection or paid model is permitted.
Run with a temporary DATA_DIR and an existing empty AKANE_ENV_FILE. Optional
AKANE_CABINET_WIRE_REPORT_DIR writes safe wire hashes/counts, not prompt contents.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

import config
from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.background_tasks import BackgroundTaskRunner
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.tools.runtime import HostToolJobRuntime
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.tools.exposure.preferences import read_initial_preferences
from companion_v01.tools.exposure.session_preferences import read_session_preferences, update_session_preferences
from companion_v01.tools.protocol.invocation import TOOL_CAPABILITY_SELECTION_FIELD
from tests import test_tool_exposure_wire as wire
from tests.test_capability_exposure import CountingTool
from tests.support.memcore import _FakeEmbeddingProvider


class ToolCabinetWireTests(unittest.TestCase):
    # Reuse the controlled SDK transports and production request/recording path,
    # without inheriting/discovering the old scenario test methods a second time.
    provider = wire.ToolExposureWireTests.provider
    begin = wire.ToolExposureWireTests.begin
    request = wire.ToolExposureWireTests.request
    measure_request = wire.ToolExposureWireTests.measure_request
    partitions = staticmethod(wire.ToolExposureWireTests.partitions)

    def setUp(self):
        wire.ToolExposureWireTests.setUp(self)
        empty_env = self.root / "empty.env"
        empty_env.write_text("", encoding="utf-8")
        self.stack.enter_context(patch.dict(os.environ, {
            "AKANE_ENV_FILE": str(empty_env), "DATA_DIR": str(self.root)}))
        self.stack.enter_context(patch.object(socket.socket, "connect",
            side_effect=AssertionError("wire_fixture_network_forbidden")))
        self.engine.job_store = HostJobStore(self.root / "jobs.db")
        self.runner = BackgroundTaskRunner({"host-jobs": 1})
        self.stack.callback(self.runner.close)
        self.engine.host_tool_jobs = HostToolJobRuntime(engine=self.engine,
            store=self.engine.job_store, background_tasks=self.runner,
            conversation_ref_issuer=lambda _context: "controlled-wire-conversation",
            terminal_callback=lambda _job: True)
        self.observed = []
        self.completed_turns = []
        saved = update_session_preferences(base_dir=self.root, profile_user_id=self.scope["profile_user_id"],
            memory_coordinates=self.scope, action="set", capability_ids=["demo.alpha"], mode="catalog_only")
        self.assertTrue(saved["ok"], saved)
        self.profile_revision = 0
        self.storage_profile_user_id = self.scope["profile_user_id"]

    def audit(self, phase, prepared, payload):
        def digest(value):
            return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                separators=(",", ":")).encode()).hexdigest()
        tools = payload.get("tools", [])
        text = json.dumps(payload, ensure_ascii=False)
        record = {"phase": phase, "protocol": self.protocol,
            "request_number": next(index + 1 for index in range(len(self.requests) - 1, -1, -1)
                if self.requests[index] == payload),
            "generation": prepared["tool_exposure_lifecycle"]["compaction_generation"],
            "mode": prepared[TOOL_CAPABILITY_SELECTION_FIELD].exposure_modes.get("demo.alpha"),
            "native_names": [item.get("function", item)["name"] for item in tools],
            "directory_count": text.count("【可按需使用的工具】"),
            "update_count": text.count("【能力目录更新】"),
            "tools_sha256": digest(tools), "messages_sha256": digest(payload["messages"])}
        self.observed.append(record)
        report_dir = os.environ.get("AKANE_CABINET_WIRE_REPORT_DIR")
        if report_dir:
            directory = Path(report_dir)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / (self.id().rsplit(".", 1)[-1] + ".json")).write_text(
                json.dumps({"test": self.id(), "actual_requests": len(self.requests),
                    "observations": self.observed}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return record

    def assert_presentation(self, phase, prepared, payload, mode):
        selected = prepared[TOOL_CAPABILITY_SELECTION_FIELD]
        self.assertEqual(selected.exposure_modes["demo.alpha"], mode)
        aliases = selected.native_tool_aliases
        alpha_name = next((name for name, target in aliases.items() if target == "demo.alpha"), "demo.alpha")
        native_names = [item.get("function", item)["name"] for item in payload.get("tools", [])]
        self.assertEqual(alpha_name in native_names, mode == "resident")
        text = json.dumps(payload, ensure_ascii=False)
        self.assertEqual("- demo.alpha：" in text, mode == "on_demand")
        self.assertEqual(text.count("【可按需使用的工具】"), 1)
        self.assertIn("manage_tool_exposure", native_names)
        return self.audit(phase, prepared, payload)

    def execute_response(self):
        from companion_v01.tools.execution.dispatch import execute_tool_invocation
        from companion_v01.tools.protocol.parsing import normalize_tool_invocation
        agent_config = self.state.get("_agent_config")
        agent = agent_config.scope if agent_config is not None else None
        execution = agent.parent_coordinates if agent else self.scope
        output = {**self.last_result.parsed,
            TOOL_CAPABILITY_SELECTION_FIELD: self.last_prepared[TOOL_CAPABILITY_SELECTION_FIELD]}
        _final, calls, rejected = self.engine._prepare_tool_round_decisions(final_output=output,
            user_message=self.text, client_context=self.client_context,
            profile_user_id=execution["profile_user_id"], session_id=execution["session_id"])
        self.assertFalse(rejected, rejected)
        self.assertEqual(len(calls), 1)
        invocation = normalize_tool_invocation(self.engine, calls[0],
            capability_selection=calls[0].get(TOOL_CAPABILITY_SELECTION_FIELD),
            profile_user_id=execution["profile_user_id"], session_id=execution["session_id"])
        request_context = {"actor_stable_id": "desktop:master", "_host_origin_turn_id": self.turn}
        if agent:
            request_context["_agent_session_scope"] = agent
        result, envelope = execute_tool_invocation(self.engine, invocation=invocation,
            **execution, visual_payload={}, now_ts=100, current_user_source_id=self.source,
            client_context=self.client_context, request_context=request_context)
        sources, failure = self.engine._record_memcore_tool_batch(
            items=[(calls[0], result, result.followup_context)], **self.scope, now_ts=100,
            current_user_source_id=self.source, memcore_turn_id=self.turn, recorded_tool_call_ids=set())
        self.assertIsNone(failure, failure)
        self.assertTrue(sources)
        return result, envelope

    def finish(self):
        # Tool-use is not a final response. Project all real operation sources
        # via the controlled actor's next response before terminal settlement.
        self.request()
        wire.ToolExposureWireTests.finish(self)

    def model_call(self, name, arguments, *, stream=False, expect_job=True):
        with self.engine.job_store._connect() as connection:
            before_jobs = connection.execute("SELECT COUNT(*) FROM host_jobs").fetchone()[0]
        self.request(action=(name, arguments), stream=stream)
        result, envelope = self.execute_response()
        # Managed execution must leave an actual durable terminal job, not just
        # a successful-looking helper return or a fabricated provider result.
        with self.engine.job_store._connect() as connection:
            after_jobs = connection.execute("SELECT COUNT(*) FROM host_jobs").fetchone()[0]
            row = connection.execute("SELECT job_id FROM host_jobs ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        self.assertEqual(after_jobs, before_jobs + int(expect_job))
        if not expect_job:
            return result
        self.assertIsNotNone(row)
        agent_config = self.state.get("_agent_config")
        execution = agent_config.scope.parent_coordinates if agent_config else self.scope
        job = self.engine.job_store.get(row["job_id"], owner=HostJobOwner(
            execution["profile_user_id"], execution["session_id"]))
        self.assertIsNotNone(job)
        self.assertEqual(job.status, "succeeded", job.last_error)
        self.assertEqual(job.payload["request_context"]["actor_stable_id"], "desktop:master")
        if agent_config:
            self.assertEqual(job.payload["agent_session"]["agent_id"], agent_config.scope.agent_id)
        return result

    def manage(self, action="get", mode=None, ids=None, *, stream=False):
        arguments = {"action": action}
        if ids is not None:
            arguments["capability_ids"] = ids
        if mode is not None:
            arguments["mode"] = mode
        result = self.model_call("manage_tool_exposure", arguments, stream=stream)
        payload = json.loads(result.followup_context)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(read_initial_preferences(base_dir=self.root,
            profile_user_id=self.storage_profile_user_id)["revision"], self.profile_revision)
        return payload

    def next_generation(self, index, previous_generation):
        self.completed_turns.append(self.turn)
        agent_config = self.state.get("_agent_config")
        self.finish()
        # The history stage protects the recent two closed turns; test a real
        # three-turn prefix rather than forcing stored generations forward.
        for offset in (1, 2):
            self.begin(index * 10 + offset, f"Recent verbatim context {index}.{offset}.")
            if agent_config is not None:
                self.state["_agent_config"] = agent_config
            self.finish()
        self.begin(index, "Controlled terminal material for the next cabinet era. " * 1300)
        if agent_config is not None:
            self.state["_agent_config"] = agent_config
        self.measure_request()
        expected_summary_calls = self.summary.calls + 1
        compacted = self.manager.compact_due_sync(provider_profile=self.protocol, **self.scope)
        self.assertTrue(compacted["ok"], compacted)
        if compacted["stats"]["compaction_stage"] == "tool_cards":
            self.assertEqual(compacted["stats"]["status"], "compacted", compacted)
            self.assertEqual(compacted["stats"]["compaction_generation"], previous_generation)
            stale = self.manager.compact_due_sync(provider_profile=self.protocol, **self.scope)
            self.assertEqual(stale["stats"]["reason"], "awaiting_current_projection_usage", stale)
            self.assertEqual(self.summary.calls, expected_summary_calls, stale)
            _, refreshed = self.measure_request()
            self.assertIn("[compact_reloadable]", str(refreshed["messages"]))
            expected_summary_calls += 1
            compacted = self.manager.compact_due_sync(provider_profile=self.protocol, **self.scope)
        self.assertEqual(compacted["stats"]["compaction_stage"], "history", compacted)
        self.assertEqual(compacted["stats"]["status"], "compacted", compacted)
        self.assertEqual(self.summary.calls, expected_summary_calls, compacted)
        prepared, payload = self.request()
        self.assertGreater(prepared["tool_exposure_lifecycle"]["compaction_generation"], previous_generation, compacted)
        self.assertFalse(prepared["tool_exposure_lifecycle"]["pending"])
        self.assertNotIn("[工具调用说明快照｜当前压缩代次]", json.dumps(payload, ensure_ascii=False))
        return prepared, payload

    def lifecycle(self, protocol, stream):
        self.provider(protocol)
        self.begin(1, "Controlled terminal material for cabinet publication. " * 1300)
        initial, first = self.request()
        self.assert_presentation("catalog_only_baseline", initial, first, "catalog_only")
        listed = self.model_call("capability_list", {"limit": 32}, stream=stream)
        ids = [item["capability_id"] for item in json.loads(listed.followup_context.split("\n", 1)[1])["items"]]
        self.assertIn("demo.alpha", ids)
        loaded = self.model_call("capability_load", {"capability_ids": ["demo.alpha"]}, stream=stream)
        self.assertEqual(json.loads(loaded.followup_context.split("\n", 1)[1])["accepted_ids"], ["demo.alpha"])
        bundle = loaded.tool_instruction_documents[0]
        self.assertEqual(bundle["kind"], "capability_bundle")
        self.assertEqual(bundle["members"][0]["id"], "demo.alpha")
        self.assertIn("text: string", bundle["members"][0]["content"])
        invoked = self.model_call("capability_invoke", {"capability_id": "demo.alpha",
            "arguments": {"text": "catalog-only invoke"}}, stream=stream)
        self.assertEqual(invoked.followup_context, "catalog-only invoke")

        changed = self.manage("set", "on_demand", ["demo.alpha"], stream=stream)
        self.assertTrue(changed["changed"])
        self.assertEqual(changed["selections"][0]["published_mode"], "catalog_only")
        repeated = self.manage("set", "on_demand", ["demo.alpha"], stream=stream)
        self.assertEqual(repeated["status"], "unchanged")
        pending, same_era = self.request()
        self.assertTrue(pending["tool_exposure_lifecycle"]["pending"])
        self.assertEqual(first["tools"], same_era["tools"])
        self.assertEqual(self.partitions(first)[1], self.partitions(same_era)[1])
        self.assertNotIn("【能力目录更新】", str(same_era))
        self.assert_presentation("take_pending_no_duplicate", pending, same_era, "catalog_only")

        deferred, deferred_wire = self.next_generation(2, initial["tool_exposure_lifecycle"]["compaction_generation"])
        self.assert_presentation("on_demand_published_once", deferred, deferred_wire, "on_demand")
        self.manage("set", "resident", ["demo.alpha"], stream=stream)
        pending, still_deferred = self.request()
        self.assertEqual(deferred_wire["tools"], still_deferred["tools"])
        self.assert_presentation("resident_pending_frozen", pending, still_deferred, "on_demand")
        self.assertNotIn("【能力目录更新】", str(still_deferred))

        resident, native_wire = self.next_generation(3, deferred["tool_exposure_lifecycle"]["compaction_generation"])
        self.assert_presentation("resident_published_no_short_copy", resident, native_wire, "resident")
        direct = self.model_call("demo.alpha", {"text": "native invocation"}, stream=stream)
        self.assertEqual(direct.followup_context, "native invocation")
        self.manage("set", "catalog_only", ["demo.alpha"], stream=stream)
        repeated = self.manage("set", "catalog_only", ["demo.alpha"], stream=stream)
        self.assertFalse(repeated["changed"])
        pending, still_native = self.request()
        self.assertEqual(native_wire["tools"], still_native["tools"])
        self.assert_presentation("put_pending_preserves_native_snapshot", pending, still_native, "resident")
        self.assertNotIn("【能力目录更新】", str(still_native))

        hidden, hidden_wire = self.next_generation(4, resident["tool_exposure_lifecycle"]["compaction_generation"])
        self.assert_presentation("put_published_single_latest_directory", hidden, hidden_wire, "catalog_only")
        self.assertNotIn("- demo.alpha：", str(hidden_wire))
        self.assertNotIn("【能力目录更新】", str(hidden_wire))
        invoked = self.model_call("capability_invoke", {"capability_id": "demo.alpha",
            "arguments": {"text": "still callable after put"}}, stream=stream)
        self.assertEqual(invoked.followup_context, "still callable after put")
        final, after = self.request()
        self.assert_presentation("hidden_tool_still_invoked", final, after, "catalog_only")
        self.assertEqual(len(self.engine.tool_handlers["demo.alpha"].calls), 3)
        self.assertEqual(len(self.completed_turns), 3)
        # The captured request's native declaration list was never mutated in place.
        self.assertEqual(first, self.requests[0])

    def test_openai_native_jobs_take_use_put_three_real_compactions(self):
        self.lifecycle("openai", False)

    def test_anthropic_stream_native_jobs_take_use_put_three_real_compactions(self):
        self.lifecycle("anthropic", True)

    def test_restart_restores_pending_own_selection_and_reset_net_zero_keeps_era(self):
        self.provider("openai")
        self.begin(1, "Controlled restart boundary.")
        initial, before = self.request()
        self.manage("set", "on_demand", ["demo.alpha"])
        self.finish()
        self.manager.close()
        self.manager = MemcoreManager(backend="memcore", storage_path=self.root / "memory.db",
            visible_scope="conversation", enable_flavor=True, shadow_compare=False,
            llm=self.summary, embedding_provider=_FakeEmbeddingProvider())
        self.stack.callback(self.manager.close)
        self.engine.memcore_manager = self.manager
        self.begin(2)
        restored, after = self.request()
        self.assert_presentation("restart_keeps_original_era", restored, after, "catalog_only")
        self.assertEqual(before["tools"], after["tools"])
        own = self.manage("get")
        self.assertEqual(own["selections"][0]["override_mode"], "on_demand")
        reset = self.manage("reset")
        self.assertTrue(reset["changed"])
        self.assertIsNone(reset["selections"][0]["override_mode"])
        self.assertEqual(self.manage("get")["selections"], [])
        # Reset returns to the shared on-demand initial rule, not a removed
        # profile default. Restore the original explicit mode for net-zero.
        self.manage("set", "catalog_only", ["demo.alpha"])
        final, final_wire = self.request()
        self.assertFalse(final["tool_exposure_lifecycle"]["pending"])
        self.assert_presentation("reset_net_zero_keeps_current_directory", final, final_wire, "catalog_only")
        self.assertEqual(initial["tool_exposure_lifecycle"]["compaction_generation"],
            final["tool_exposure_lifecycle"]["compaction_generation"])

    def test_work_agent_own_scope_does_not_change_parent_or_sibling(self):
        self.provider("openai")
        self.engine.tool_handlers["write_file"] = CountingTool("write_file")
        parent = dict(self.scope)
        # write_file is resident in the one shared initial rule; no profile
        # configuration or second worker-specific baseline is required.
        worker = AgentSessionScope("worker-wire-a", "Worker A", parent["profile_user_id"],
            parent["session_id"], parent["character_pack_id"], conversation_ref="worker-a")
        self.scope = worker.memory_coordinates
        self.begin(1, "Controlled worker material for a real publication boundary. " * 1300)
        # The declared worker model is the actual controlled SDK runtime used
        # by request(), so observer capability follows the real adapter.
        self.state["_agent_config"] = AgentSessionConfig(worker, self.engine.llm, None, "Controlled worker prompt.")
        first, first_wire = self.request()
        self.assertIn("write_file", first[TOOL_CAPABILITY_SELECTION_FIELD].schema_tool_names)
        self.manage("set", "catalog_only", ["write_file"])
        overrides = read_session_preferences(base_dir=self.root, profile_user_id=parent["profile_user_id"],
            memory_coordinates=worker.memory_coordinates)
        self.assertEqual(overrides, {"write_file": "catalog_only"})
        self.assertEqual(read_session_preferences(base_dir=self.root, profile_user_id=parent["profile_user_id"],
            memory_coordinates=parent), {"demo.alpha":"catalog_only"})
        self.next_generation(2, first["tool_exposure_lifecycle"]["compaction_generation"])
        self.finish()
        sibling = AgentSessionScope("worker-wire-b", "Worker B", parent["profile_user_id"],
            parent["session_id"], parent["character_pack_id"], conversation_ref="worker-b")
        self.scope = sibling.memory_coordinates
        self.begin(1)
        self.state["_agent_config"] = AgentSessionConfig(sibling, self.engine.llm, None, "Controlled worker prompt.")
        other, other_wire = self.request()
        self.assertIn("write_file", other[TOOL_CAPABILITY_SELECTION_FIELD].schema_tool_names)
        self.assertEqual(self.manage("get")["selections"], [])
        self.audit("sibling_keeps_independent_work_default", other, other_wire)
        self.finish()
        self.scope = parent
        self.begin(1)
        parent_context, parent_wire = self.request()
        self.assertIn("write_file", parent_context[TOOL_CAPABILITY_SELECTION_FIELD].schema_tool_names)
        self.assertEqual([item["capability_id"] for item in self.manage("get")["selections"]], ["demo.alpha"])
        self.audit("parent_own_scope_unchanged", parent_context, parent_wire)
        self.finish()
        self.scope = worker.memory_coordinates
        self.begin(3)
        self.state["_agent_config"] = AgentSessionConfig(worker, self.engine.llm, None, "Controlled worker prompt.")
        restored, restored_wire = self.request()
        self.assertGreater(restored["tool_exposure_lifecycle"]["compaction_generation"],
            first["tool_exposure_lifecycle"]["compaction_generation"])
        self.assertNotIn("write_file", restored[TOOL_CAPABILITY_SELECTION_FIELD].schema_tool_names)
        self.assertNotIn("- write_file：", str(restored_wire))
        self.assertEqual(self.manage("get")["selections"][0]["override_mode"], "catalog_only")
        self.audit("worker_explicit_put_survives_work_default", restored, restored_wire)

    def test_removed_tool_is_not_reauthorized_by_residency(self):
        self.provider("openai")
        self.begin(1)
        self.request()
        self.manage("set", "resident", ["demo.alpha"])
        original = self.engine.tool_handlers.pop("demo.alpha")
        rejected = self.model_call("capability_invoke", {"capability_id": "demo.alpha",
            "arguments": {"text": "must not execute"}}, expect_job=False)
        self.assertIn('"executed":false', rejected.followup_context)
        self.assertIn('"requested_tool":"demo.alpha"', rejected.followup_context)
        self.assertIn("capability_list", rejected.followup_context)
        self.assertEqual(original.calls, [])
        prepared, payload = self.request()
        self.audit("removed_tool_rejects_despite_resident_override", prepared, payload)
