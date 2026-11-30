from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import config
from companion_v01.host.security.deployment import AdminWriteAuth, QQChannelRuntimeConfig
from companion_v01.channels.qq.onebot.transport import OneBotActionTransport
from companion_v01.channels.qq.preferences import QQSessionPreferences
from companion_v01.routes.control_center import build_control_center_router
from companion_v01.routes.memory_settings import build_memory_settings_router
from companion_v01.routes.backend_restart import build_backend_restart_router
from companion_v01.configuration.overrides import RuntimeConfigView, SettingsOverrideStore, load_saved_overrides, set_override
from companion_v01.configuration.memcore_profiles import MemcoreProfilesStore, baseline_memcore_profiles
from companion_v01.store import MemoryStore
from companion_v01.agent.controls.coordinator import TurnCoordinator

SHARED = "OWNER_PRIVATE_SESSION_SHARED"
MIRROR = "OWNER_PRIVATE_GROUP_MEMORY_MIRROR"


class MemorySettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.config = RuntimeConfigView(config, {SHARED: False, MIRROR: False, "QQ_CHARACTER_PACK_ID": "cecilia"})
        self.overrides = SettingsOverrideStore(root / "overrides.json")
        self.profiles_store = MemcoreProfilesStore(root / "memory_profiles.json")
        self.current_profiles = baseline_memcore_profiles(self.config)
        self.preferences = QQSessionPreferences(state_path=root / "qq.json",
            default_character_pack_id=lambda: "cecilia", default_reply_mode=lambda: "text")
        self.transport = Mock()
        self.transport.call.return_value = SimpleNamespace(ok=True, data={"items": [
            {"group_id": 8700, "group_name": "伙伴们"}, {"group_id": 4200, "group_name": "另一个群"}]})
        self.store = MemoryStore(root / "host")
        self.store.add_message(profile_user_id="qq_group_shared_8700", session_id="qq_group_shared_8700",
            character_pack_id="cecilia", role="user", content="PRIVATE-BODY-MUST-NOT-BE-READ",
            memory_metadata={"client_mode": "qq_text"})
        self.runtime = SimpleNamespace(bot_id="first", qq_gateway=SimpleNamespace(
            _preferences=self.preferences, _onebot_transport=self.transport), config_module=self.config,
            settings_override_store=self.overrides, admin_write_auth=AdminWriteAuth(
                token="fixture-owner", require_token=True, allow_loopback_without_token=False),
            memcore_profiles_store=self.profiles_store,
            memcore_context_profiles=self.current_profiles,
            engine=SimpleNamespace(store=self.store, owner_private_policy=SimpleNamespace(enabled=False, master_qq="12345"),
                                   owner_private_group_memory=SimpleNamespace(enabled=False)))
        app = FastAPI()
        app.include_router(build_memory_settings_router(runtime=self.runtime), prefix="/api/bots/first")
        app.include_router(build_control_center_router(config_module=self.config, settings_override_store=self.overrides,
                                                      admin_auth=self.runtime.admin_write_auth), prefix="/api/bots/first")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer fixture-owner"}
        self.url = "/api/bots/first/control-center/memory-settings"

    def read(self):
        return self.client.get(self.url, headers=self.headers).json()

    def save_group(self, enabled, group="8700"):
        return self.client.post(self.url + "/groups/" + group, headers=self.headers, json={"enabled": enabled})

    def test_reads_and_writes_require_owner_auth(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.post(self.url + "/groups/8700", json={"enabled": True}).status_code, 401)
        self.assertEqual(
            self.client.post(self.url + "/context-profiles", json={"character": {"inheritWork": False, "toolCardInputTokenTrigger": 80000}}).status_code,
            401,
        )
        self.transport.call.assert_not_called()

    def test_restart_setting_persists_without_hot_apply_and_replays_at_startup(self):
        response = self.client.post("/api/bots/first/control-center/settings-catalog/" + MIRROR,
                                    headers=self.headers, json={"value": True}).json()
        self.assertEqual(response["status"], "saved")
        self.assertTrue(response["pendingRestart"])
        self.assertFalse(self.config.OWNER_PRIVATE_GROUP_MEMORY_MIRROR)
        row = next(row for row in self.read()["settings"] if row["key"] == MIRROR)
        self.assertEqual(row, {"key": MIRROR, "current": False, "desired": True, "pendingRestart": True})
        restarted = RuntimeConfigView(config, load_saved_overrides(self.overrides))
        self.assertTrue(restarted.OWNER_PRIVATE_GROUP_MEMORY_MIRROR)
        other = RuntimeConfigView(config, {MIRROR: False})
        self.assertFalse(other.OWNER_PRIVATE_GROUP_MEMORY_MIRROR)
        set_override(self.config, self.overrides, key=MIRROR, raw_value=False)
        self.assertFalse(next(row for row in self.read()["settings"] if row["key"] == MIRROR)["pendingRestart"])

    def test_catalog_uses_bot_config_and_saved_desired(self):
        set_override(self.config, self.overrides, key=SHARED, raw_value=True)
        body = self.client.get("/api/bots/first/control-center/settings-catalog").json()
        rows = {row["key"]: row for cat in body["categories"] for row in cat["settings"]}
        self.assertFalse(rows[SHARED]["current"])
        self.assertTrue(rows[SHARED]["desired"])
        self.assertTrue(rows[SHARED]["pendingRestart"])
        self.assertNotIn("fixture-owner", str(body))
        self.assertFalse(rows["TEXT_API_KEY"]["editable"])

    def test_group_names_and_consent_use_gateway_state_with_no_dialogue_or_delivery(self):
        state = self.read()
        self.assertNotIn("PRIVATE-BODY", str(state))
        self.assertFalse(state["groupMemoryRunning"])
        group = next(row for row in state["groups"] if row["groupId"] == "8700")
        self.assertEqual(group["name"], "伙伴们")
        self.assertTrue(group["hasCharacterMemory"])
        self.assertTrue(self.save_group(True).json()["enabled"])
        self.assertTrue(self.preferences.private_memory_policy(8700)[0])
        generation = self.preferences.private_memory_policy(8700)[1]
        self.assertEqual(self.save_group(True).json()["generation"], generation)
        self.assertFalse(self.save_group(False).json()["enabled"])
        self.assertGreater(self.preferences.private_memory_policy(8700)[1], generation)
        self.assertTrue(all(call.args[0] == "get_group_list" for call in self.transport.call.call_args_list))

    def test_offline_lists_trusted_history_and_allows_revocation(self):
        self.preferences.set_private_memory_enabled(8700, True)
        self.transport.call.side_effect = OSError("offline")
        state = self.read()
        self.assertFalse(state["groupNamesAvailable"])
        self.assertEqual([row["groupId"] for row in state["groups"]], ["8700"])
        self.assertFalse(self.save_group(False).json()["enabled"])
        self.transport.call.assert_called_once()

    def test_real_transport_array_projection_reaches_group_selector(self):
        transport = OneBotActionTransport(QQChannelRuntimeConfig(enabled=True, profile_ref="fixture", bot_id="bot",
            onebot_http_url="http://127.0.0.1:9", webhook_secret="", onebot_access_token="",
            require_webhook_auth=False, require_self_id=False))
        self.runtime.qq_gateway._onebot_transport = transport
        with patch.object(transport, "_request_json", return_value=({"status": "ok", "retcode": 0,
            "data": [{"group_id": 8700, "group_name": "实际协议群名"}]}, 200)):
            result = self.read()
        self.assertTrue(result["groupNamesAvailable"])
        self.assertEqual(result["groups"][0]["name"], "实际协议群名")

    def test_failed_persistence_and_invalid_group_do_not_change_consent(self):
        with patch.object(self.preferences, "_persist_gateway_state", return_value=False):
            result = self.save_group(True)
        self.assertEqual(result.status_code, 500)
        self.assertFalse(self.preferences.private_memory_policy(8700)[0])
        self.assertEqual(self.save_group(True, "9999").status_code, 404)
        self.assertEqual(self.save_group("yes").status_code, 400)

    def test_known_group_can_be_selected_before_this_character_has_history(self):
        self.assertTrue(self.save_group(True, "4200").json()["ok"])
        group = next(row for row in self.read()["groups"] if row["groupId"] == "4200")
        self.assertTrue(group["enabled"])
        self.assertFalse(group["hasCharacterMemory"])

    def test_group_scan_is_cached_and_fresh_query_rescans(self):
        # 4200 and 8700 come from the gateway list; 9500 exists only in history.
        self.assertEqual([row["groupId"] for row in self.read()["groups"]], ["4200", "8700"])
        self.store.add_message(profile_user_id="qq_group_shared_9500", session_id="qq_group_shared_9500",
            character_pack_id="cecilia", role="user", content="LATER-GROUP",
            memory_metadata={"client_mode": "qq_text"})
        cached = self.client.get(self.url, headers=self.headers)
        self.assertEqual([row["groupId"] for row in cached.json()["groups"]], ["4200", "8700"],
                         msg="an unchanged cache must not rescan on every page visit")
        self.assertEqual([row["groupId"] for row in
                          self.client.get(self.url + "?fresh=1", headers=self.headers).json()["groups"]],
                         ["4200", "8700", "9500"])
        self.assertEqual(self.transport.call.call_count, 1,
                         msg="the gateway group list keeps its own 60s window")

    def test_dead_gateway_is_not_retried_on_every_page_visit(self):
        self.transport.call.return_value = SimpleNamespace(ok=False, data={})
        first = self.read()
        self.assertEqual(self.transport.call.call_count, 1)
        for _ in range(3):
            self.read()
        self.assertEqual(self.transport.call.call_count, 1,
                         msg="a failing gateway must back off instead of costing each visit its timeout")
        self.assertEqual([row["groupId"] for row in first["groups"]], ["8700"],
                         msg="trusted history still lists the group with its name unknown")

    def test_corrupt_settings_and_failed_save_are_truthful(self):
        with patch.object(self.overrides, "update", side_effect=OSError("disk full")):
            result = self.client.post("/api/bots/first/control-center/settings-catalog/" + MIRROR,
                                     headers=self.headers, json={"value": True})
        self.assertEqual(result.status_code, 500)
        self.assertFalse(self.config.OWNER_PRIVATE_GROUP_MEMORY_MIRROR)
        self.overrides.path.write_text("{broken", encoding="utf-8")
        self.assertFalse(self.read()["ok"])

    def test_first_read_trusts_the_session_table_but_still_checks_messages(self):
        # The prefilter lists candidate group sessions; a group whose candidate has no
        # message in this character's domain must not be reported as having memory.
        original = self.store.list_trusted_qq_group_sessions
        self.store.list_trusted_qq_group_sessions = lambda **kwargs: (
            [] if kwargs.get("exact_session_id") == "qq_group_shared_4200" else original(**kwargs))
        with patch.object(self.store, "list_qq_group_session_candidates",
                          return_value=["qq_group_shared_4200", "qq_group_shared_8700"]):
            rows = self.read()["groups"]
        by_group = {row["groupId"]: row for row in rows}
        self.assertTrue(by_group["8700"]["hasCharacterMemory"],
                        msg="a candidate with messages in this domain keeps its history flag")
        self.assertFalse(by_group["4200"]["hasCharacterMemory"],
                         msg="a candidate without messages in this domain must not claim memory")

    def test_missing_session_rows_fall_back_to_the_message_table(self):
        # An older database can hold messages whose session row is gone; an empty
        # prefilter must not be read as "no group ever spoke".
        with patch.object(self.store, "list_qq_group_session_candidates", return_value=[]):
            rows = self.read()["groups"]
        by_group = {row["groupId"]: row for row in rows}
        self.assertTrue(by_group["8700"]["hasCharacterMemory"])

    def test_parallel_saves_keep_both_restart_values(self):
        original_load = self.overrides.load
        def slow_load():
            values = original_load()
            time.sleep(0.02)
            return values
        with patch.object(self.overrides, "load", side_effect=slow_load), ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(set_override, self.config, self.overrides, key=key, raw_value=True)
                       for key in (SHARED, MIRROR)]
            for future in futures:
                future.result(timeout=5)
        self.assertTrue(self.overrides.load()[SHARED])
        self.assertTrue(self.overrides.load()[MIRROR])

    def test_context_profiles_read_save_validate_and_reset(self):
        initial = self.read()
        cp = initial["contextProfiles"]
        self.assertFalse(cp["pendingRestart"])
        self.assertTrue(cp["current"]["character"]["inheritWork"])
        self.assertEqual(cp["current"]["work"]["toolCardInputTokenTrigger"], cp["current"]["character"]["toolCardInputTokenTrigger"])

        saved = self.client.post(
            self.url + "/context-profiles",
            headers=self.headers,
            json={
                "work": {
                    "toolCardInputTokenTrigger": 200000,
                    "historyCompactionRatio": 0.9,
                    "episodicVisibleMax": 12,
                    "episodicCompactTriggerCount": 12,
                    "episodicCompactBatchSize": 6,
                    "semanticVisibleLimit": 4,
                },
                "character": {
                    "inheritWork": False,
                    "toolCardInputTokenTrigger": 80000,
                    "historyCompactionRatio": 0.85,
                    "episodicVisibleMax": 8,
                    "episodicCompactTriggerCount": 8,
                    "episodicCompactBatchSize": 4,
                    "semanticVisibleLimit": 3,
                },
            },
        )
        self.assertEqual(saved.status_code, 200)
        body = saved.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["pendingRestart"])
        self.assertFalse(body["contextProfiles"]["desired"]["character"]["inheritWork"])
        self.assertEqual(body["contextProfiles"]["desired"]["character"]["toolCardInputTokenTrigger"], 80000)
        self.assertEqual(body["contextProfiles"]["desired"]["character"]["historyCompactionTokenTrigger"], 68000)
        # Live startup snapshot stays frozen until restart.
        self.assertTrue(body["contextProfiles"]["current"]["character"]["inheritWork"])

        invalid = self.client.post(
            self.url + "/context-profiles",
            headers=self.headers,
            json={
                "character": {
                    "inheritWork": False,
                    "episodicCompactTriggerCount": 4,
                    "episodicCompactBatchSize": 6,
                }
            },
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()["reason"], "batch_size_exceeds_trigger_count")
        # Failed validation leaves saved file intact.
        self.assertEqual(self.read()["contextProfiles"]["desired"]["character"]["toolCardInputTokenTrigger"], 80000)

        reset_res = self.client.post(
            self.url + "/context-profiles",
            headers=self.headers,
            json={"reset": True},
        )
        self.assertEqual(reset_res.status_code, 200)
        self.assertFalse(reset_res.json()["pendingRestart"])
        self.assertTrue(reset_res.json()["contextProfiles"]["desired"]["character"]["inheritWork"])


class RestartPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_inbox_worker_before_or_after_model_hold_blocks_restart(self):
        coordinator = TurnCoordinator()
        registry = SimpleNamespace(values=lambda: [SimpleNamespace(engine=SimpleNamespace(turn_coordinator=coordinator),
            session_work_queue=SimpleNamespace(is_idle_for_restart=lambda: False))],
            stop_all=AsyncMock(return_value={"status": "stopped"}))
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertEqual(response["status"], "busy")
            registry.stop_all.assert_not_called()
            async with coordinator.hold("master", "master"):
                pass

    async def test_busy_sibling_prevents_shutdown_and_releases_partial_fences(self):
        first, second = TurnCoordinator(), TurnCoordinator()
        registry = SimpleNamespace(values=lambda: [SimpleNamespace(engine=SimpleNamespace(turn_coordinator=coordinator))
                                                   for coordinator in (first, second)], stop_all=AsyncMock(return_value={"status": "stopped"}))
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            async with second.hold("master", "master"):
                response = (await client.post("/control-center/backend-restart/prepare")).json()
                self.assertEqual(response["status"], "busy")
                registry.stop_all.assert_not_called()
                async with first.hold("master", "other"):
                    pass
            response = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertEqual(response["status"], "ready")
            self.assertTrue(response["ok"])
            registry.stop_all.assert_awaited_once()
            self.assertTrue((await client.post("/control-center/backend-restart/prepare")).json()["ok"])
            registry.stop_all.assert_awaited_once()
            with self.assertRaisesRegex(RuntimeError, "backend_restart_pending"):
                async with first.hold("master", "later"):
                    pass

    async def test_shutdown_failure_never_reports_restart_ready(self):
        registry = SimpleNamespace(values=lambda: [SimpleNamespace(engine=SimpleNamespace(turn_coordinator=TurnCoordinator()))],
                                   stop_all=AsyncMock(return_value={"status": "degraded"}))
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertFalse(response["ok"])
            self.assertEqual(response["reason"], "backend_restart_drain_failed")

    async def test_failed_drain_reports_the_writers_that_did_not_stop(self):
        engine = SimpleNamespace(
            turn_coordinator=TurnCoordinator(),
            close_status=lambda: {
                "status": "degraded",
                "reason": "writer_shutdown_incomplete",
                "failures": ["background_tasks_timeout"],
            },
        )
        registry = SimpleNamespace(
            values=lambda: [SimpleNamespace(bot_id="local", engine=engine)],
            stop_all=AsyncMock(return_value={"status": "degraded"}),
        )
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertFalse(response["ok"])
            self.assertEqual(response["detail"][0]["botId"], "local")
            self.assertEqual(response["detail"][0]["failures"], ["background_tasks_timeout"])
            repeated = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertEqual(repeated["detail"], response["detail"])

    async def test_retryable_writer_finishes_within_the_same_preparation_request(self):
        pending = {"status": "degraded", "failures": ["background_tasks_timeout"], "retryable": True}
        engine = SimpleNamespace(turn_coordinator=TurnCoordinator(), close_status=lambda: pending)
        registry = SimpleNamespace(values=lambda: [SimpleNamespace(bot_id="local", engine=engine)],
            stop_all=AsyncMock(side_effect=[{"status": "degraded"}, {"status": "stopped"}]))
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            response = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertTrue(response["ok"])
            self.assertEqual(response["status"], "ready")
            self.assertEqual(registry.stop_all.await_count, 2)

    async def test_timed_out_drain_can_be_checked_again_without_reopening_admission(self):
        pending = {"status": "degraded", "failures": ["background_tasks_timeout"], "retryable": True}
        coordinator = TurnCoordinator()
        engine = SimpleNamespace(turn_coordinator=coordinator, close_status=lambda: pending)
        registry = SimpleNamespace(values=lambda: [SimpleNamespace(bot_id="local", engine=engine)],
            stop_all=AsyncMock(return_value={"status": "degraded"}))
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            with patch("companion_v01.routes.backend_restart.RESTART_DRAIN_TIMEOUT_SECONDS", 0.0):
                first = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertEqual(first["status"], "preparing")
            self.assertFalse(first['ok'])
            self.assertEqual(first['reason'], 'writer_shutdown_in_progress')
            self.assertTrue(first['detail'][0]['retryable'])
            with self.assertRaisesRegex(RuntimeError, "backend_restart_pending"):
                async with coordinator.hold("master", "later"):
                    pass
            registry.stop_all.return_value = {"status": "stopped"}
            second = (await client.post("/control-center/backend-restart/prepare")).json()
            self.assertTrue(second["ok"])
            self.assertEqual(registry.stop_all.await_count, 2)

    async def test_cancelled_preparation_can_resume_without_reopening_admission(self):
        coordinator = TurnCoordinator()
        entered = asyncio.Event()

        async def slow_stop(**_):
            entered.set()
            await asyncio.Event().wait()

        registry = SimpleNamespace(values=lambda: [SimpleNamespace(engine=SimpleNamespace(turn_coordinator=coordinator))],
            stop_all=AsyncMock(side_effect=slow_stop))
        app = FastAPI()
        app.include_router(build_backend_restart_router(registry=registry, admin_auth=AdminWriteAuth.local_compatibility()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1') as client:
            first = asyncio.create_task(client.post('/control-center/backend-restart/prepare'))
            await entered.wait()
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            with self.assertRaisesRegex(RuntimeError, 'backend_restart_pending'):
                async with coordinator.hold('master', 'later'):
                    pass
            registry.stop_all.side_effect = None
            registry.stop_all.return_value = {'status': 'stopped'}
            resumed = (await client.post('/control-center/backend-restart/prepare')).json()
            self.assertTrue(resumed['ok'])
            self.assertEqual(resumed['status'], 'ready')
            self.assertEqual(registry.stop_all.await_count, 2)


if __name__ == "__main__":
    unittest.main()
