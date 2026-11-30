"""E: host-scoped route admission and real SDK calls; no production service."""
from dataclasses import replace
import json
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import httpx

from companion_v01.model_runtime.cooldown import (RouteCooldownCoordinator, RouteScope,
    RouteAdmissionDeferred, RouteGenerationChanged, pending_route_failure, valid_cooldown_snapshot)
from companion_v01.model_runtime.contracts import ModelBundle
from companion_v01.model_runtime.failures import ModelFailure, provider_failure_fact
from companion_v01.model_runtime.providers.execution import ProviderExecutionMixin
from companion_v01.model_runtime.retry import RequestBudget, ModelBudgetExceeded, request_budget_scope
from companion_v01.agent.subagents.recovery import eligible_handoff, next_checkpoint
from companion_v01.agent.controls.cancellation import cancellation_scope
from tests.test_model_retry_budget import Clock, runtime, response_payload, summary_stream_response
from tests import test_agent_job_recovery_store as store_fixtures


class RouteCooldownTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.coordinator = RouteCooldownCoordinator(clock=self.clock, wall_clock=self.clock, jitter=lambda: .5)
        self.scopes = []

    def register(self, client=None, *, credential="secret-a", protocol="openai", base="http://fixture.invalid/v1", scope=None):
        client = client or NS()
        scope = scope or RouteScope()
        self.scopes.append(scope)
        return self.coordinator.register(client, scope=scope, base_url=base, protocol=protocol, credential=credential)

    def test_replacement_retains_matching_probe_and_retires_changed_credential(self):
        original = self.register()
        changed = self.register(credential="secret-b", scope=original.scope)
        self.trip(original)
        self.clock.advance(30)
        probe = self.coordinator.acquire(original, "model-a")
        replacement = self.register()
        rotated = self.register(credential="secret-c", scope=replacement.scope)
        self.coordinator.replace_scope(original.scope, replacement.scope,
                                       [(original, replacement), (changed, rotated)])
        self.assertTrue(original.current())
        self.assertFalse(changed.current())
        with self.assertRaises(RouteAdmissionDeferred):
            self.coordinator.acquire(replacement, "model-a")
        probe.settle(success=True)
        self.clock.advance(5)
        self.assertIsNone(self.coordinator.pending(replacement, "model-a"))

    def test_shared_registration_is_retired_if_one_of_its_roles_changes(self):
        original = self.register()
        replacement = self.register()
        changed = self.register(credential="secret-b", scope=replacement.scope)
        self.coordinator.replace_scope(original.scope, replacement.scope,
                                       [(original, replacement), (original, changed)])
        self.assertFalse(original.current())
        self.assertTrue(replacement.current())

    def trip(self, registration, model="model-a"):
        for _ in range(3):
            self.coordinator.acquire(registration, model).settle(ModelFailure("http_status", 503))

    def test_distinct_clients_same_effective_route_share_but_models_credentials_protocols_do_not(self):
        a, b = self.register(), self.register()
        self.assertIsNot(a, b)
        self.assertIs(a.service, b.service)
        self.trip(a)
        with self.assertRaises(RouteAdmissionDeferred) as gate:
            self.coordinator.acquire(b, "model-a")
        snapshot = gate.exception._akane_model_failure.snapshot()
        self.assertTrue(valid_cooldown_snapshot(snapshot))
        self.assertEqual(snapshot["next_attempt_at"], 40)
        self.assertIsNone(snapshot["status_code"])
        for secret in ("secret-a", "fixture.invalid", "credential"):
            self.assertNotIn(secret, json.dumps(snapshot))
        for registration, model in ((b, "model-b"), (self.register(credential="secret-b"), "model-a"),
                                    (self.register(protocol="responses"), "model-a"),
                                    (self.register(base="http://another.invalid/v1"), "model-a")):
            self.coordinator.acquire(registration, model).settle(success=True)

    def test_expiry_never_sends_itself_one_pending_probe_and_exponential_cap(self):
        a, b = self.register(), self.register()
        self.trip(a)
        self.clock.advance(30)
        for expected in (60, 120, 240, 300, 300):
            probe = self.coordinator.acquire(a, "model-a")
            with self.assertRaises(RouteAdmissionDeferred):
                self.coordinator.acquire(b, "model-a")
            probe.settle(ModelFailure("http_status", 503))
            failure = self.coordinator.pending(b, "model-a")
            self.assertAlmostEqual(failure.next_attempt_at - self.clock(), expected)
            self.clock.advance(expected)
        success = self.coordinator.acquire(b, "model-a")
        success.settle(success=True)
        with self.assertRaises(RouteAdmissionDeferred):
            self.coordinator.acquire(a, "model-a")
        self.clock.advance(.5)
        self.coordinator.acquire(a, "model-a").settle(success=True)
        with self.assertRaises(RouteAdmissionDeferred):
            self.coordinator.acquire(b, "model-a")
        self.clock.advance(6)
        self.coordinator.acquire(b, "model-a").settle(success=True)

    def test_only_explicit_transient_failures_count_not_auth_format_unknown_or_budget(self):
        a = self.register()
        for failure in (ModelFailure("http_status", 401), ModelFailure("http_status", 400),
                        ModelFailure("http_status", 500), ModelFailure("unknown"),
                        ModelFailure("json_decode"), ModelFailure("budget_exhausted"),
                        ModelFailure("cancelled")):
            for _ in range(4):
                self.coordinator.acquire(a, "model-a").settle(failure)
        self.assertIsNone(self.coordinator.pending(a, "model-a"))
        self.trip(a)
        self.assertIsNotNone(self.coordinator.pending(a, "model-a"))

    def test_retire_probe_scope_returns_only_its_permit_and_late_settle_cannot_clear_peer(self):
        a, b = self.register(), self.register()
        self.trip(a)
        self.clock.advance(31)
        old_probe = self.coordinator.acquire(a, "model-a")
        self.coordinator.retire(a.scope)
        self.clock.advance(1)
        new_probe = self.coordinator.acquire(b, "model-a")
        old_probe.settle(success=True)
        old_probe.settle(ModelFailure("http_status", 503))
        with self.assertRaises(RouteAdmissionDeferred):
            self.coordinator.acquire(b, "model-a")
        new_probe.settle(success=True)
        self.clock.advance(6)
        self.coordinator.acquire(b, "model-a").settle(success=True)
        with self.assertRaises(RouteGenerationChanged):
            self.coordinator.acquire(a, "model-a")

    def test_late_preopen_success_cannot_clear_a_new_cooldown_generation(self):
        a = self.register()
        old = self.coordinator.acquire(a, "model-a")
        self.trip(a)
        old.settle(success=True)
        with self.assertRaises(RouteAdmissionDeferred):
            self.coordinator.acquire(a, "model-a")

    def test_reload_to_same_configuration_creates_new_epoch_without_poison_from_old(self):
        a = self.register()
        old = self.coordinator.acquire(a, "model-a")
        self.coordinator.retire(a.scope)
        new = self.register()
        self.assertIsNot(a.service, new.service)
        old.settle(ModelFailure("http_status", 503))
        self.assertIsNone(self.coordinator.pending(new, "model-a"))

    def test_budget_or_cancellation_does_not_leak_halfopen_permit(self):
        a = self.register()
        self.trip(a)
        self.clock.advance(31)
        from companion_v01.model_runtime.requests.attempt import ProviderAttempt
        bundle = ModelBundle(NS(_akane_route_registration=a), "model-a")
        attempt = ProviderAttempt(RequestBudget.generation(max_requests=0), bundle=bundle)
        with self.assertRaises(ModelBudgetExceeded):
            attempt.start("request")
        self.clock.advance(.3)
        permit = self.coordinator.acquire(a, "model-a")
        permit.settle(ModelFailure("cancelled"))
        self.clock.advance(.3)
        self.coordinator.acquire(a, "model-a").settle(success=True)

    def test_provider_retry_after_is_not_clipped_to_local_300_second_cap(self):
        a = self.register()
        for _ in range(2):
            self.coordinator.acquire(a, "model-a").settle(ModelFailure("http_status", 503))
        self.coordinator.acquire(a, "model-a").settle(ModelFailure("http_status", 429,
            retry_after_s=3600, received_at=self.clock()))
        self.assertEqual(self.coordinator.pending(a, "model-a").next_attempt_at, self.clock() + 3600)

    def test_actual_normalized_client_endpoint_groups_and_inplace_credential_mutation_is_not_reauthorized(self):
        a = self.register(NS(base_url="http://effective.invalid/v1/", api_key="effective-key", _akane_protocol="openai"))
        b = self.register(NS(base_url="http://effective.invalid/v1", api_key="effective-key", _akane_protocol="openai"),
                          base="http://raw-config.invalid/v1/chat/completions", credential="raw-config")
        self.assertIs(a.service, b.service)
        inflight = self.coordinator.acquire(a, "model-a")
        a.client.api_key = "rotated-key"
        with self.assertRaises(RouteGenerationChanged):
            self.coordinator.acquire(a, "model-a")
        inflight.settle(ModelFailure("http_status", 503))
        self.assertEqual(self.coordinator._state(b, "model-a").failures, 0)

    def test_real_runtime_construction_reload_child_and_capture_keep_one_host_route_authority(self):
        from companion_v01.configuration.runtime import BotSettingsView
        from companion_v01.model_runtime.runtime import LLMRuntime
        from companion_v01.model_runtime.cooldown import registration_for
        from companion_v01.model_runtime.calls.memory_prefix import CapturedCompletionRequest
        from companion_v01.agent.subagents.model_route import resolve_subagent_route, freeze_subagent_llm
        from tests.test_model_retry_budget import sdk
        config = NS(MEMCORE_SUMMARY_API_KEY="fixture", MEMCORE_SUMMARY_BASE_URL="http://127.0.0.1:1/v1",
                    MEMCORE_SUMMARY_MODEL_NAME="summary-model", MEMCORE_SUMMARY_API_PROTOCOL="openai")
        settings = BotSettingsView(aux_api_key="fixture", aux_base_url="http://127.0.0.1:1/v1", aux_model_name="aux-model",
            chat_api_key="fixture", chat_base_url="http://127.0.0.1:1/v1", chat_model_name="chat-model",
            vision_enabled=True, vision_api_key="fixture", vision_base_url="http://127.0.0.1:1/v1", vision_model_name="vision-model",
            subagent=NS(mode="independent", api_key="fixture", base_url="http://127.0.0.1:1/v1",
                        protocol="openai", model="summary-model", timeout_seconds=120))
        def build(**kwargs):
            self.assertEqual(kwargs["max_retries"], 0)
            client = sdk(self, lambda request: httpx.Response(200, json=response_payload()))
            client.api_key = kwargs["api_key"]
            client.base_url = kwargs["base_url"]
            return client
        with patch.object(LLMRuntime, "_build_llm_client", side_effect=build):
            # Separate actual runtime owners (as in two Bots), distinct clients.
            first = LLMRuntime(settings=settings, config_module=config, route_coordinator=self.coordinator)
            peer = LLMRuntime(settings=replace(settings, chat_model_name="summary-model"), config_module=config,
                              route_coordinator=self.coordinator)
            self.assertIsNot(first.memcore_summary.client, peer.chat.client)
            self.assertIs(registration_for(first.memcore_summary).service, registration_for(peer.chat).service)
            route = resolve_subagent_route(NS(llm=first))
            frozen = freeze_subagent_llm(first, route)
            captured = CapturedCompletionRequest.capture(route.target.bundle, {"messages": []})
            self.assertIs(frozen.route_coordinator, self.coordinator)
            self.assertIs(registration_for(captured.bundle), registration_for(route.target.bundle))
            self.trip(registration_for(first.memcore_summary), "summary-model")
            self.assertIsNotNone(pending_route_failure(peer.chat))
            self.assertIsNotNone(pending_route_failure(captured.bundle))
            self.assertIsNone(pending_route_failure(first.vision_bundle()))
            old_scope = first._route_scope
            first.reload_from_config(settings=replace(settings, chat_api_key="new-key"))
            self.assertFalse(old_scope.active)
            self.assertTrue(peer._route_scope.active)
            self.assertIsNone(pending_route_failure(first.chat))
            self.assertIsNotNone(pending_route_failure(peer.chat))
            with self.assertRaises(RouteGenerationChanged):
                self.coordinator.acquire(registration_for(captured.bundle), captured.bundle.model)

            from companion_v01.engine import AkaneMemoryEngine
            closing = LLMRuntime(settings=replace(settings, chat_model_name="summary-model"),
                config_module=config, route_coordinator=self.coordinator)
            old_capture = CapturedCompletionRequest.capture(closing.chat, {"messages": []})
            owner = AkaneMemoryEngine.__new__(AkaneMemoryEngine)
            owner.llm = closing
            self.clock.advance(31)
            old_probe = self.coordinator.acquire(registration_for(closing.chat), closing.chat.model)
            owner.request_shutdown()
            owner.request_shutdown()  # Cooperative close retries are idempotent.
            self.assertFalse(closing._route_scope.active)
            self.assertTrue(peer._route_scope.active)
            self.clock.advance(.21)
            new_probe = self.coordinator.acquire(registration_for(peer.chat), peer.chat.model)
            old_probe.settle(success=True)
            self.assertIs(new_probe.state.probe, new_probe)
            with request_budget_scope(RequestBudget.generation()) as budget:
                with self.assertRaises(RouteGenerationChanged), patch.object(
                        old_capture.bundle.client.chat.completions, "create") as create:
                    closing._create_completion(bundle=old_capture.bundle,
                        payload={"model": old_capture.bundle.model, "messages": [], "stream": False})
                self.assertEqual(budget.actual_requests, 0)
                create.assert_not_called()
            new_probe.settle(success=True)
            self.clock.advance(.51)
            self.assertIsNone(pending_route_failure(peer.chat))

    def test_real_adapters_same_wire_anthropic_and_distinct_gemini_api_versions(self):
        from services.llm_client import build_llm_client
        def adapter(protocol, base):
            client = build_llm_client(api_key="fixture", base_url=base, protocol=protocol, max_retries=0)
            return self.register(client, base=base, protocol=protocol)
        anthropic = adapter("anthropic", "http://fixture.invalid/v1")
        messages = adapter("anthropic", "http://fixture.invalid/v1/messages")
        self.assertIs(anthropic.service, messages.service)
        self.trip(anthropic)
        self.assertIsNotNone(self.coordinator.pending(messages, "model-a"))
        v1 = adapter("gemini", "http://fixture.invalid/v1")
        beta = adapter("gemini", "http://fixture.invalid/v1beta")
        self.assertIsNot(v1.service, beta.service)
        inflight = self.coordinator.acquire(v1, "model-a")
        self.trip(v1)
        self.assertIsNone(self.coordinator.pending(beta, "model-a"))
        self.assertIsNotNone(self.coordinator.pending(v1, "models/model-a"))
        beta.client.api_version = "v1"
        with self.assertRaises(RouteGenerationChanged):
            self.coordinator.acquire(beta, "model-a")
        inflight.settle(success=True)
        self.assertIsNotNone(self.coordinator.pending(v1, "model-a"))

    def test_final_sdk_gate_after_worker_delay_is_zero_admission_and_no_http(self):
        sent = []
        llm = runtime(self, lambda request: sent.append(request) or httpx.Response(200, json=response_payload()))
        registration = self.register(llm.chat.client)
        entered, release = threading.Event(), threading.Event()
        worker_checks = 0
        def cancelled():
            nonlocal worker_checks
            if threading.current_thread().name == "model-request":
                worker_checks += 1
                if worker_checks == 2:
                    entered.set()
                    release.wait(3)
            return False
        def peer():
            if entered.wait(3):
                self.trip(registration, llm.chat.model)
            release.set()
        controller = threading.Thread(target=peer)
        controller.start()
        budget = RequestBudget.generation()
        try:
            with request_budget_scope(budget), cancellation_scope(cancelled), self.assertRaises(RouteAdmissionDeferred) as caught:
                llm._create_completion(bundle=llm.chat, payload={"model": llm.chat.model,
                    "messages": [{"role": "user", "content": "real pending"}]})
            self.assertTrue(valid_cooldown_snapshot(provider_failure_fact(caught.exception).snapshot()))
            self.assertFalse(sent)
            self.assertEqual(budget.snapshot()["actual_requests"], 0)
            self.assertEqual(budget.snapshot()["transport_failures"], 0)
        finally:
            release.set()
            controller.join(4)

    def test_real_sdk_gate_has_zero_admission_and_stream_headers_not_success(self):
        sent = []
        def respond(request):
            sent.append(json.loads(request.content))
            return summary_stream_response('{"summary":"done"}')
        llm = runtime(self, respond)
        a = self.register(llm.chat.client)
        self.trip(a, llm.chat.model)
        budget = RequestBudget.generation()
        with request_budget_scope(budget):
            with self.assertRaises(RouteAdmissionDeferred) as denied:
                llm._create_completion(bundle=llm.chat, payload={"model": llm.chat.model,
                    "messages": [{"role": "user", "content": "real pending"}], "stream": True})
        self.assertEqual(budget.actual_requests, 0)
        self.assertEqual(budget.transport_failures, 0)
        self.assertEqual(sent, [])
        self.assertTrue(valid_cooldown_snapshot(provider_failure_fact(denied.exception).snapshot()))
        self.clock.advance(31)
        with request_budget_scope(RequestBudget.generation()):
            stream = llm._create_completion(bundle=llm.chat, payload={"model": llm.chat.model,
                "messages": [{"role": "user", "content": "real pending"}], "stream": True})
            with self.assertRaises(RouteAdmissionDeferred):
                self.coordinator.acquire(a, llm.chat.model)
            list(stream)
            stream.close()
        self.assertEqual(len(sent), 1)
        self.clock.advance(6)
        self.assertIsNone(pending_route_failure(llm.chat))

    def test_real_sdk_stream_close_returns_probe_without_claiming_success(self):
        llm = runtime(self, lambda request: summary_stream_response('{"summary":"done"}'))
        a = self.register(llm.chat.client)
        self.trip(a, llm.chat.model)
        self.clock.advance(31)
        # No budget watchdog prefetcher here: close the actual SDK stream
        # before *any* iteration/terminal is consumed.
        stream = llm._create_completion(bundle=llm.chat, payload={"model": llm.chat.model,
            "messages": [{"role": "user", "content": "pending"}], "stream": True})
        stream.close()
        self.clock.advance(.3)
        probe = self.coordinator.acquire(a, llm.chat.model)
        self.assertIs(probe.state.probe, probe)
        probe.settle()


class CooldownStoreTests(unittest.TestCase):
    owner = store_fixtures.AgentJobRecoveryStoreTests.owner
    setUp = store_fixtures.AgentJobRecoveryStoreTests.setUp
    create = store_fixtures.AgentJobRecoveryStoreTests.create
    claim = store_fixtures.AgentJobRecoveryStoreTests.claim
    business = store_fixtures.AgentJobRecoveryStoreTests.business
    stage = store_fixtures.AgentJobRecoveryStoreTests.stage
    release = store_fixtures.AgentJobRecoveryStoreTests.release
    get = store_fixtures.AgentJobRecoveryStoreTests.get
    def local_business(self):
        from companion_v01.model_runtime.cooldown import CooldownFailure
        value = self.business()
        value["handoff"].update(version=2, reason="service_cooldown",
            failure=CooldownFailure("service_cooldown", received_at=100.,
                route_ref="a" * 32, route_generation=1, next_attempt_at=200.).snapshot())
        value["handoff"]["budget"].update(actual_requests=0, transport_failures=0)
        value["episode"].update(actual_requests=0, transport_failures=0)
        value["next_attempt_at"] = 200.
        return value

    def test_zero_admission_gate_stages_and_releases_same_original_job(self):
        value = self.local_business()
        self.assertTrue(eligible_handoff(value["handoff"]))
        job = self.claim(self.create())
        stage = self.stage(job, value)
        self.release(job, stage)
        recovered = self.get(job.job_id)
        self.assertEqual(recovered.status, "queued")
        self.assertEqual(recovered.available_at, 200.)
        self.assertEqual(recovered.checkpoint["agent_model_recovery"]["recovery_totals"]["actual_requests"], 0)
        self.assertFalse(self.store.pending_completions())

    def test_cooldown_dto_cannot_admit_fake_http_partial_or_unknown_versions(self):
        for mutate in (lambda x: x["handoff"].update(version=3),
                       lambda x: x["handoff"].update(version=1),
                       lambda x: x["handoff"]["partial"].update(presented=True),
                       lambda x: x["handoff"]["failure"].update(status_code=503),
                       lambda x: x["handoff"]["failure"].update(route_ref="https://secret.invalid"),
                       lambda x: x["handoff"]["failure"].update(route_generation=True)):
            value = self.local_business()
            mutate(value)
            self.assertFalse(eligible_handoff(value["handoff"]))
            job = self.claim(self.create(child=str(self.serial)))
            result = self.store.stage_agent_recovery(job.job_id, claim_token=job.claim_token,
                expected_attempts=job.attempts, checkpoint=value)
            self.assertFalse(result["ok"])

    def test_local_cooldown_still_cannot_cross_30min_episode(self):
        value = self.local_business()
        value["handoff"]["failure"]["next_attempt_at"] = 3000.
        facts, manual = next_checkpoint(NS(checkpoint={}), {"handoff": value["handoff"]}, now=100.)
        self.assertEqual(manual, "retry_after_exceeds_episode")


if __name__ == "__main__":
    unittest.main()
