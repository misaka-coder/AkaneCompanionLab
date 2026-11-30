"""Persistent owner login, isolated task evidence and native profile ownership."""
from __future__ import annotations

import importlib.util
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion_v01.browser.managed.models import BrowserPageResult
from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.browser.managed.runner import ManagedBrowserPageRunner
from companion_v01.browser.managed.sessions import ManagedBrowserSessionManager
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler


def context(session="a", *, actor="master", mode="desktop_pet", profile="master", agent_id=""):
    return ToolExecutionContext(profile_user_id=profile, session_id=session, now_ts=1700000000,
        client_mode=mode, visual_payload={}, request_context={"actor_profile_user_id": actor},
        agent_session=AgentSessionScope(agent_id, agent_id, profile, session, "cecilia") if agent_id else None)


class ProfileUnitTests(unittest.TestCase):
    def test_owner_shared_visitor_isolated_and_qq_actor_authoritative(self):
        with tempfile.TemporaryDirectory() as root:
            manager = ManagedBrowserSessionManager(shared_profile_dir=Path(root) / "managed")
            self.addCleanup(manager.shutdown)
            handler = BrowserPageToolHandler(browser_runner=manager, config_base_dir=root)
            with patch("config.WEB_OWNER_PROFILE_USER_ID", "master"):
                a = handler._runner_for_context(context("a"))
                self.assertIs(a, handler._runner_for_context(context("b")))
                self.assertIs(a, handler._runner_for_context(context("group", mode="qq", profile="qq_group_shared_1")))
                visitor = handler._runner_for_context(context("c", actor="visitor", profile="visitor"))
                forged = handler._runner_for_context(context("d", actor="visitor", mode="qq", profile="master"))
                self.assertIsNot(a, visitor)
                self.assertIsNot(a, forged)
                self.assertIsNone(visitor.user_data_dir)
                self.assertIsNone(forged.user_data_dir)
                self.assertEqual(a.user_data_dir, (Path(root) / "managed").resolve())

    def test_default_handler_wires_instance_data_and_probe_stays_ephemeral(self):
        paths = []
        def probe(runner):
            paths.append(runner.user_data_dir)
            return {"enabled": True, "status": "ready", "reason": ""}
        with tempfile.TemporaryDirectory() as root, patch.object(ManagedBrowserPageRunner, "capability_status", probe):
            handler = BrowserPageToolHandler(config_base_dir=root)
            self.addCleanup(handler.close)
            handler.browser_runner._probe_future.result(timeout=3)
            owner = handler._runner_for_context(context())
            self.assertEqual(owner.user_data_dir, (Path(root) / "browser_profiles" / "managed").resolve())
            self.assertEqual(paths, [None])
            self.assertFalse(owner.user_data_dir.exists(), "lazy profile creation")

    def test_persistent_launch_no_fallback_and_all_errors_safe(self):
        with tempfile.TemporaryDirectory() as root:
            for message, expected in [("SECRET path /private/profile launch command", "browser_profile_launch_failed"),
                                      ("ProcessSingleton SECRET", "browser_profile_in_use")]:
                with self.subTest(expected=expected):
                    runner = ManagedBrowserPageRunner(user_data_dir=root, browser_channel="msedge")
                    chromium = Mock()
                    chromium.launch_persistent_context.side_effect = RuntimeError(message)
                    runner._playwright = SimpleNamespace(chromium=chromium)
                    with self.assertRaisesRegex(RuntimeError, "^" + expected + "$") as error:
                        runner._launch_persistent_context()
                    self.assertTrue(error.exception.__suppress_context__)
                    self.assertEqual(chromium.launch_persistent_context.call_count, 1)
                    chromium.launch.assert_not_called()
                    chromium.launch_persistent_context.assert_called_with(str(Path(root).resolve()),
                        headless=False, accept_downloads=True, timeout=15000, channel="msedge")

    def test_directory_failure_is_safe(self):
        with tempfile.TemporaryDirectory() as root:
            occupied = Path(root) / "not-a-directory"
            occupied.write_text("fixture", encoding="utf-8")
            runner = ManagedBrowserPageRunner(user_data_dir=occupied)
            with self.assertRaisesRegex(RuntimeError, "^browser_profile_directory_unavailable$"):
                runner._launch_persistent_context()

    def test_context_flush_precedes_browser_close_without_page_close(self):
        runner = ManagedBrowserPageRunner()
        calls = []
        runner._context = SimpleNamespace(close=lambda: calls.append("context"))
        runner._browser = SimpleNamespace(close=lambda: calls.append("browser"))
        runner._page = SimpleNamespace(close=lambda: calls.append("page"))
        runner._playwright = SimpleNamespace(stop=lambda: calls.append("playwright"))
        runner._close_objects()
        self.assertEqual(calls, ["context", "browser", "playwright"])

    def test_switch_invalidates_evidence_and_restores_task_page(self):
        runner = ManagedBrowserPageRunner()
        runner._bind_request_identity(("master", "a"))
        page_a = Mock()
        runner._page = page_a
        record = runner.store_snapshot(kind="page", text="private task a")
        runner._bind_request_identity(("master", "b"))
        self.assertIsNone(runner._page)
        self.assertIsNone(runner.read_snapshot(record["snapshot_id"]))
        page_b = Mock()
        runner._page = page_b
        runner._bind_request_identity(("master", "a"))
        self.assertIs(runner._page, page_a)
        self.assertIs(runner._session_pages[("master", "b", "")], page_b)

    def test_working_agents_keep_separate_pages_and_parent_resource_ownership(self):
        runner = ManagedBrowserPageRunner()
        self.addCleanup(runner.shutdown)
        owner = ("master", "same-parent")
        runner._bind_request_identity(owner, agent_id="agent-a")
        page_a = Mock()
        runner._page = page_a
        runner._bind_request_identity(owner, agent_id="agent-b")
        self.assertIsNone(runner._page)
        page_b = Mock()
        runner._page = page_b
        runner._bind_request_identity(owner, agent_id="agent-a")
        self.assertIs(runner._page, page_a)
        self.assertEqual((runner._profile_user_id, runner._session_id), owner)
        runner._bind_request_identity(owner)
        self.assertIsNone(runner._page, "the parent role has its own task page too")
        self.assertIs(runner._session_pages[(*owner, "agent-b")], page_b)

    def test_handler_passes_working_identity_without_changing_authorization_owner(self):
        seen = []
        with tempfile.TemporaryDirectory() as root, patch("config.WEB_OWNER_PROFILE_USER_ID", "master"):
            manager = ManagedBrowserSessionManager(shared_profile_dir=root)
            handler = BrowserPageToolHandler(browser_runner=manager, config_base_dir=root)
            self.addCleanup(handler.close)
            runner = manager.shared_runner()
            def capture(**kwargs):
                seen.append((kwargs["session_identity"], kwargs["agent_id"]))
                return BrowserPageResult(ok=True, status="available", action="current")
            with patch.object(runner, "run", side_effect=capture):
                for agent_id in ("agent-a", "agent-b", ""):
                    result = handler._run_browser_action(run_kwargs={"action": "current"},
                        context=context("same-parent", agent_id=agent_id))
                    self.assertTrue(result.ok)
            self.assertEqual(seen, [(("master", "same-parent"), agent_id)
                for agent_id in ("agent-a", "agent-b", "")])

    def test_late_download_uses_original_page_owner_and_scope_filters(self):
        runner = ManagedBrowserPageRunner()
        callbacks = {}
        page = Mock()
        page.on.side_effect = lambda event, cb: callbacks.setdefault(event, cb)
        runner.set_session_identity("master", "a")
        runner._setup_page_listeners(page)
        runner.set_session_identity("master", "b")
        tracker = Mock()
        runner._download_tracker = tracker
        download = object()
        callbacks["download"](download)
        tracker.handle_playwright_download.assert_called_once_with(download, profile_user_id="master", session_id="a")
        record_a = SimpleNamespace(profile_user_id="master", session_id="a")
        tracker.get.return_value = record_a
        tracker.list_all.return_value = [record_a]
        self.assertIsNone(runner.get_download("dl_a"))
        self.assertIsNone(runner.latest_download())
        runner.set_session_identity("master", "a")
        self.assertIs(runner.get_download("dl_a"), record_a)
        self.assertIs(runner.latest_download(), record_a)

    def test_parallel_sessions_bind_on_single_owner_thread(self):
        seen = []
        class Runner(ManagedBrowserPageRunner):
            def is_available(self):
                return True
            def _run_in_browser(self, **kwargs):
                identity = self._session_id
                time.sleep(.02)
                seen.append((identity, self._session_id, threading.get_ident()))
                return BrowserPageResult(ok=True, status="available", action=kwargs["action"])
        with tempfile.TemporaryDirectory() as root:
            manager = ManagedBrowserSessionManager(runner_factory=Runner, shared_profile_dir=root)
            handler = BrowserPageToolHandler(browser_runner=manager, config_base_dir=root)
            self.addCleanup(handler.close)
            with ThreadPoolExecutor(max_workers=3) as pool, patch("config.WEB_OWNER_PROFILE_USER_ID", "master"):
                futures = [pool.submit(handler._run_browser_action, run_kwargs={"action": "current"}, context=context(s))
                           for s in ("a", "b", "c")]
                self.assertTrue(all(f.result(timeout=3).ok for f in futures))
            self.assertEqual({row[0] for row in seen}, {"a", "b", "c"})
            self.assertTrue(all(a == b for a, b, _ in seen))
            self.assertEqual(len({row[2] for row in seen}), 1)
            self.assertNotEqual(seen[0][2], threading.get_ident())

    def test_inactive_page_dialog_cannot_consume_current_accept_policy(self):
        runner = ManagedBrowserPageRunner()
        runner.set_session_identity("master", "b")
        runner._dialog_policy = {"action": "accept"}
        dialog = Mock(type="confirm", message="synthetic dialog")
        runner._handle_dialog(dialog, owner=("master", "a"))
        dialog.dismiss.assert_called_once()
        dialog.accept.assert_not_called()
        self.assertEqual(runner._dialog_policy, {"action": "accept"})
        self.assertEqual(runner._dialog_events, [])

    def test_shared_runner_survives_isolated_session_eviction(self):
        with tempfile.TemporaryDirectory() as root:
            manager = ManagedBrowserSessionManager(shared_profile_dir=root, max_sessions=1)
            self.addCleanup(manager.shutdown)
            shared = manager.shared_runner()
            manager.runner_for_session("visitor", "a")
            manager.runner_for_session("visitor", "b")
            self.assertIs(manager.shared_runner(), shared)
            self.assertFalse(shared._shutdown_started.is_set())

    def test_eviction_does_not_retain_listeners_for_closed_task_pages(self):
        runner = ManagedBrowserPageRunner()
        pages = []
        for index in range(16):
            runner._bind_request_identity(("master", str(index)))
            page = Mock()
            pages.append(page)
            runner._page = page
            runner._setup_page_listeners(page)
        self.assertEqual(len(runner._session_pages), 8)
        self.assertEqual(len(runner._listened_pages), 9)
        self.assertTrue(all(page.close.call_count == 1 for page in pages[:7]))


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        if self.path == "/login":
            self.send_header("Set-Cookie", "synthetic_login=yes; Max-Age=86400; Path=/; SameSite=Lax")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        logged = "synthetic_login=yes" in (self.headers.get("Cookie") or "")
        self.wfile.write(("<title>Profile fixture</title><p>" + ("signed in" if logged else "signed out") + "</p>").encode())
    def log_message(self, *args):
        pass


@unittest.skipUnless(importlib.util.find_spec("playwright"), "Playwright unavailable")
class ProfileLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=3)

    def make_runner(self, profile):
        runner = ManagedBrowserPageRunner(user_data_dir=profile, timeout_ms=8000,
            headless=os.environ.get("AKANE_BROWSER_TEST_HEADED") != "1", allow_private_network_urls=True)
        self.addCleanup(runner.shutdown)
        return runner

    def navigate(self, runner, path="/", session="a"):
        result = runner.run(action="navigate", url=self.url + path, observation_mode="text", session_identity=("master", session))
        self.assertTrue(result.ok, result.reason)
        return result

    def test_storage_persists_across_restart_but_not_other_profile(self):
        with tempfile.TemporaryDirectory() as root:
            a = self.make_runner(Path(root) / "shared")
            try:
                self.navigate(a, "/login")
                a._submit(lambda: a._page.evaluate("localStorage.setItem('synthetic', 'yes')"))
            finally:
                a.shutdown()
            b = self.make_runner(Path(root) / "shared")
            try:
                self.assertIn("signed in", self.navigate(b).text)
                self.assertEqual(b._submit(lambda: b._page.evaluate("localStorage.getItem('synthetic')")), "yes")
            finally:
                b.shutdown()
            c = self.make_runner(Path(root) / "isolated")
            try:
                self.assertIn("signed out", self.navigate(c).text)
                self.assertIsNone(c._submit(lambda: c._page.evaluate("localStorage.getItem('synthetic')")))
            finally:
                c.shutdown()

    def test_sessions_share_login_not_pages_and_old_refs_invalidated(self):
        with tempfile.TemporaryDirectory() as root:
            runner = self.make_runner(root)
            try:
                old = self.navigate(runner, "/login", session="a")
                page_a = runner._page
                self.assertIn("signed in", self.navigate(runner, session="b").text)
                self.assertIsNot(runner._page, page_a)
                self.assertIsNone(runner.get_observation(old.observation_id))
                self.navigate(runner, session="a")
                self.assertIs(runner._page, page_a)
                self.assertEqual(len(runner._context.pages), 2)
            finally:
                runner.shutdown()

    def test_profile_busy_fails_safely_and_retry_after_close_succeeds(self):
        with tempfile.TemporaryDirectory() as root:
            a = self.make_runner(root)
            b = self.make_runner(root)
            try:
                self.navigate(a, "/login")
                result = b.run(action="navigate", url=self.url, observation_mode="text")
                self.assertFalse(result.ok)
                self.assertIn(result.reason, {"browser_profile_in_use", "browser_profile_launch_failed"})
                self.assertEqual(result.action_state, "not_started")
                self.assertIn("signed in", self.navigate(a).text)
                a.shutdown()
                self.assertIn("signed in", self.navigate(b).text)
            finally:
                a.shutdown()
                b.shutdown()

    def test_handler_restart_reuses_owner_login_across_sessions(self):
        with tempfile.TemporaryDirectory() as root, patch("config.WEB_OWNER_PROFILE_USER_ID", "master"), patch.object(
                ManagedBrowserPageRunner, "capability_status", return_value={"enabled": True, "status": "ready", "reason": ""}):
            def handler():
                manager = ManagedBrowserSessionManager(shared_profile_dir=Path(root) / "managed", runner_factory=lambda:
                    ManagedBrowserPageRunner(headless=os.environ.get("AKANE_BROWSER_TEST_HEADED") != "1",
                                             allow_private_network_urls=True))
                return BrowserPageToolHandler(browser_runner=manager, config_base_dir=root, allow_private_network_urls=True)
            def navigate(h, path, session):
                call = h.normalize_call({"type": "browser_page", "action": "navigate", "url": self.url + path,
                                         "observation_mode": "text"})
                return h.execute(call=call, context=context(session)).followup_context
            first = handler()
            try:
                navigate(first, "/login", "a")
                self.assertIn("signed in", navigate(first, "/", "b"))
                self.assertEqual(first.browser_runner.shared_runner()._session_id, "b")
            finally:
                first.close()
            second = handler()
            try:
                self.assertIn("signed in", navigate(second, "/", "new-session"))
            finally:
                second.close()

    def test_working_agents_share_login_but_keep_their_original_pages(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("config.WEB_OWNER_PROFILE_USER_ID", "master"))
        manager = ManagedBrowserSessionManager(shared_profile_dir=Path(root) / "managed", runner_factory=lambda:
            ManagedBrowserPageRunner(headless=True, allow_private_network_urls=True))
        handler = BrowserPageToolHandler(browser_runner=manager, config_base_dir=root, allow_private_network_urls=True)
        self.addCleanup(handler.close)
        first = context("shared-parent", agent_id="agent-a")
        second = context("shared-parent", agent_id="agent-b")
        a = handler._run_browser_action(run_kwargs={"action": "navigate", "url": self.url + "/login",
            "observation_mode": "text"}, context=first)
        self.assertTrue(a.ok, a)
        b = handler._run_browser_action(run_kwargs={"action": "navigate", "url": self.url + "/task-b",
            "observation_mode": "text"}, context=second)
        self.assertTrue(b.ok, b)
        self.assertIn("signed in", b.text, "both Agents use the owner's persistent login")
        resumed = handler._run_browser_action(run_kwargs={"action": "current", "observation_mode": "text"}, context=first)
        self.assertTrue(resumed.ok, resumed)
        self.assertEqual(resumed.url, self.url + "/login", "Agent B must not replace Agent A's task page")
        self.assertNotEqual(resumed.observation_id, a.observation_id, "returning to a task requires fresh evidence")

    def test_user_window_close_can_reopen_same_profile(self):
        with tempfile.TemporaryDirectory() as root:
            runner = self.make_runner(root)
            try:
                self.navigate(runner, "/login")
                runner._submit(lambda: runner._context.close())
                self.assertIn("signed in", self.navigate(runner).text)
            finally:
                runner.shutdown()


if __name__ == "__main__":
    unittest.main()
