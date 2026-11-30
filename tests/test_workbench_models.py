"""Isolated real store/HTTP scope, CAS and provider selection tests; no external requests."""
from dataclasses import replace
import json
from concurrent.futures import ThreadPoolExecutor
import unittest

from companion_v01.configuration.runtime import BotSettingsView
from companion_v01.configuration.models.contracts import SubagentModelSettings
from companion_v01.jobs.store.service import HostJobStore
from tests import test_workbench_sessions as fixtures


class WorkbenchModelTests(unittest.IsolatedAsyncioTestCase):
    asyncTearDown = fixtures.WorkbenchSessionTests.asyncTearDown
    post = fixtures.WorkbenchSessionTests.post
    get = fixtures.WorkbenchSessionTests.get

    async def asyncSetUp(self):
        await fixtures.WorkbenchSessionTests.asyncSetUp(self)
        self.settings = BotSettingsView(chat_api_key="fixture-only-key", chat_base_url="https://fixture.invalid/v1",
            chat_api_protocol="openai", chat_model_name="default-model", subagent=SubagentModelSettings())
        self.engine.llm._settings_view = lambda: self.settings
        self.probes = []
        def probe(settings):
            self.probes.append(settings)
            return ["other-model", "default-model"]
        self.workbench.models.probe = probe
        self.now = 100
        self.workbench.models.clock = lambda: self.now
        self.agent = (await self.post("/sessions", name="one", request_id="one")).json()["agent_id"]
        self.other = (await self.post("/sessions", name="two", request_id="two")).json()["agent_id"]

    async def options(self, agent=None):
        return (await self.post("/model/options", agent_id=agent or self.agent)).json()

    async def save(self, model="other-model", revision=0, candidate_ref="", **extra):
        return await self.post("/model", agent_id=self.agent, model=model,
            expected_revision=revision, candidate_ref=candidate_ref, **extra)

    async def test_choice_clear_dynamic_default_and_restart(self):
        snapshot = (await self.get("/model", agent_id=self.agent)).json()
        self.assertEqual((snapshot["override_model"], snapshot["effective_model"], snapshot["revision"]),
            ("", "default-model", 0))
        ticket = await self.options()
        selected = (await self.save(candidate_ref=ticket["candidate_ref"])).json()
        self.assertEqual((selected["override_model"], selected["revision"]), ("other-model", 1))
        self.settings = replace(self.settings, chat_model_name="new-default")
        self.assertEqual((await self.get("/model", agent_id=self.agent)).json()["effective_model"], "other-model")
        restarted = HostJobStore(self.root / "jobs.db")
        self.assertEqual(restarted.get_agent_model_preference(**self.scope.view_coordinates(self.agent))["model_override"], "other-model")
        cleared = (await self.save(model="", revision=1)).json()
        self.assertEqual((cleared["effective_model"], cleared["revision"]), ("new-default", 2))
        self.settings = replace(self.settings, chat_model_name="later-default")
        self.assertEqual((await self.get("/model", agent_id=self.agent)).json()["effective_model"], "later-default")
        self.assertEqual((await self.get("/model", agent_id=self.other)).json()["revision"], 0)

    async def test_cas_conflict_and_simultaneous_store_writes(self):
        ticket = await self.options()
        self.assertTrue((await self.save(candidate_ref=ticket["candidate_ref"])).json()["ok"])
        self.assertEqual((await self.save(model="", revision=0)).json()["reason"], "workbench_model_revision_conflict")
        def write(model):
            return self.store.set_agent_model_preference(**self.scope.view_coordinates(self.agent),
                model_override=model, expected_revision=1)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(write, ["a", "b"]))
        self.assertEqual(sum(r["ok"] for r in results), 1)

    async def test_provider_routes_and_secrets_stay_internal(self):
        for mode in ("inherit", "shared_service", "independent"):
            self.settings = replace(self.settings, subagent=SubagentModelSettings(mode=mode, model="child-default",
                api_key="child-key", base_url="https://child.invalid/v1", protocol="anthropic"))
            ticket = await self.options()
            candidate = self.probes[-1]
            self.assertEqual(candidate.base_url, "https://child.invalid/v1" if mode == "independent" else "https://fixture.invalid/v1")
            self.assertEqual(candidate.api_key, "child-key" if mode == "independent" else "fixture-only-key")
            snapshot = (await self.get("/model", agent_id=self.agent)).json()
            text = json.dumps([ticket, snapshot])
            for secret in ("child-key", "fixture-only-key", "fixture.invalid", "child.invalid"):
                self.assertNotIn(secret, text)

    async def test_empty_list_error_redaction_refresh_invalidates_old_ticket(self):
        ticket = await self.options()
        def fail(_):
            raise RuntimeError("fixture-only-key https://fixture.invalid/v1")
        self.workbench.models.probe = fail
        failed = await self.post("/model/options", agent_id=self.agent)
        self.assertEqual(failed.json()["detail"], "workbench_models_fetch_failed")
        self.assertNotIn("fixture-only-key", failed.text)
        self.assertEqual((await self.save(candidate_ref=ticket["candidate_ref"])).json()["detail"], "workbench_model_candidates_expired")
        self.workbench.models.probe = lambda _: []
        self.assertEqual((await self.options())["models"], [])
        self.assertTrue((await self.save(model="")).json()["ok"])

    async def test_expiry_cross_scope_membership_and_service_change(self):
        other_ticket = await self.options(self.other)
        self.assertEqual((await self.save(candidate_ref=other_ticket["candidate_ref"])).status_code, 400)
        ticket = await self.options()
        self.assertEqual((await self.save(model="unlisted", candidate_ref=ticket["candidate_ref"])).json()["detail"], "workbench_model_not_in_candidates")
        self.now += 601
        self.assertEqual((await self.save(candidate_ref=ticket["candidate_ref"])).json()["detail"], "workbench_model_candidates_expired")
        ticket = await self.options()
        self.settings = replace(self.settings, chat_api_key="rotated-key")
        self.assertEqual((await self.save(candidate_ref=ticket["candidate_ref"])).json()["detail"], "workbench_model_service_changed")
        self.assertEqual((await self.get("/model", agent_id=self.agent)).json()["override_model"], "")

    async def test_auth_scope_invalid_arguments_and_no_shared_config_access(self):
        path = "/api/bots/one/workbench/model"
        self.assertEqual((await self.client.get(path, params={**self.identity, "agent_id": self.agent})).status_code, 401)
        for identity in ({"real_user_id": "else"}, {"user_id": "else"}, {"character_pack_id": "else"}):
            self.assertEqual((await self.get("/model", agent_id=self.agent, **identity)).status_code, 400)
        self.assertEqual((await self.get("/model")).status_code, 400)
        for bad in (True, -1, "0", None):
            self.assertEqual((await self.save(model="", revision=bad)).status_code, 400)
        for bad in (None, [], " model ", "a\x00b"):
            self.assertEqual((await self.save(model=bad)).status_code, 400)
        for bad in ("中文", [], 1, "x" * 129):
            self.assertEqual((await self.save(candidate_ref=bad)).status_code, 400)
        request = type("Request", (), {"url": type("URL", (), {"path": "/api/bots/one/control-center/model-service/models"})(),
            "method": "POST", "scope": {}, "headers": self.headers})()
        self.assertFalse(self.auth.authorize(request).ok)

    async def test_config_change_during_probe_rejects_ticket(self):
        def change(_):
            self.settings = replace(self.settings, chat_base_url="https://changed.invalid/v1")
            return ["other-model"]
        self.workbench.models.probe = change
        self.assertEqual((await self.post("/model/options", agent_id=self.agent)).json()["detail"], "workbench_model_service_changed")

    async def test_failed_config_refresh_invalidates_ticket_even_if_settings_restored(self):
        ticket = await self.options()
        previous = self.settings
        self.settings = replace(self.settings, chat_api_key="")
        self.assertEqual((await self.post("/model/options", agent_id=self.agent)).status_code, 400)
        self.settings = previous
        self.assertEqual((await self.save(candidate_ref=ticket["candidate_ref"])).json()["detail"], "workbench_model_candidates_expired")


if __name__ == "__main__":
    unittest.main()
