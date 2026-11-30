"""Provider selection is one decision shared by readiness, display and execution.

An unknown configured provider must be reported as a configuration error. It
must never be reselected because a different provider happens to have a key, and
the client factory must never build a provider that was not selected.
"""
from __future__ import annotations

import tempfile
import threading
import unittest
from dataclasses import replace
from unittest.mock import patch

import config
from companion_v01.search_provider_contract import SearchRestError
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.web_browser import WebSearchToolHandler
from companion_v01.web_search_provider import (
    AnySearchRestClient,
    PROVIDER_UNAVAILABLE_REASON,
    SearchProviderDescriptor,
    WebSearchProviderError,
    build_search_rest_client,
    get_provider_descriptor,
    known_provider_ids,
    register_provider,
    resolve_web_search_provider,
    resolve_web_search_provider_selection,
    unregister_provider,
)


def _context() -> ToolExecutionContext:
    return ToolExecutionContext(
        profile_user_id="p1",
        session_id="s1",
        now_ts=1_700_000_000,
        visual_payload={},
        client_mode="desktop_pet",
    )


class _RecordingRestClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    @property
    def endpoint(self) -> str:
        return "https://fake-search.test"

    def call(self, *, action: str, arguments: dict) -> dict:
        self.calls.append((action, dict(arguments)))
        if action == "search":
            return {"results": [{"title": "ok", "url": "https://example.com/", "snippet": "ok"}]}
        if action == "extract":
            return {"text": "page body"}
        return {"results": []}


class ProviderResolutionTests(unittest.TestCase):
    def test_auto_keeps_its_existing_default_behaviour(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "auto"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", ""
        ):
            self.assertEqual(resolve_web_search_provider(), "anysearch")
        with patch.object(config, "WEB_SEARCH_PROVIDER", "auto"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"
        ):
            self.assertEqual(resolve_web_search_provider(), "deepseek")

    def test_aliases_keep_resolving(self) -> None:
        for value, expected in (
            ("Any-Search", "anysearch"),
            ("AS", "anysearch"),
            ("any_search", "anysearch"),
            ("DeepSeek", "deepseek"),
            ("ds", "deepseek"),
            ("deepseek_search", "deepseek"),
        ):
            with self.subTest(value=value), patch.object(
                config, "WEB_SEARCH_PROVIDER", value
            ):
                self.assertEqual(resolve_web_search_provider(), expected)

    def test_unknown_value_is_a_configuration_error_not_a_reselection(self) -> None:
        for key in ("", "dedicated"):
            with self.subTest(dedicated_key=bool(key)), patch.object(
                config, "WEB_SEARCH_PROVIDER", "duckduckgo"
            ), patch.object(config, "DEEPSEEK_SEARCH_API_KEY", key), patch.object(
                config, "TEXT_API_KEY", "chat-key"
            ), patch.object(
                config, "TEXT_BASE_URL", "https://api.deepseek.com"
            ):
                selection = resolve_web_search_provider_selection()
                self.assertFalse(selection.ok)
                self.assertEqual(selection.reason, "web_search_provider_unknown")
                self.assertEqual(selection.requested, "duckduckgo")
                with self.assertRaises(WebSearchProviderError):
                    resolve_web_search_provider()
                with self.assertRaises(WebSearchProviderError):
                    build_search_rest_client(provider="duckduckgo")

    def test_configured_value_itself_is_never_rewritten_by_config_loading(self) -> None:
        """config.py keeps the value so the diagnostic can name it."""

        from config import Settings

        settings = Settings(WEB_SEARCH_PROVIDER="DuckDuckGo")
        self.assertEqual(settings.WEB_SEARCH_PROVIDER, "DuckDuckGo")

    def test_client_factory_only_builds_the_selected_provider(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "deepseek"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"
        ):
            client = build_search_rest_client(provider="deepseek")
            self.assertNotIsInstance(client, AnySearchRestClient)
        with patch.object(config, "WEB_SEARCH_PROVIDER", "anysearch"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"
        ):
            client = build_search_rest_client(provider="anysearch")
            self.assertIsInstance(client, AnySearchRestClient)


class UnknownProviderConsumerTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        provider = patch.object(config, "WEB_SEARCH_PROVIDER", "duckduckgo")
        provider.start()
        self.addCleanup(provider.stop)

    def handler(self, *, client=None) -> WebSearchToolHandler:
        return WebSearchToolHandler(
            config_base_dir=self.directory,
            search_rest_client=client,
            mcp_tool_caller=object(),
            readiness_probe_in_background=False,
        )

    def test_readiness_reports_invalid_config_without_probing(self) -> None:
        client = _RecordingRestClient()
        handler = self.handler(client=client)
        status = handler.capability_status(profile_user_id="p1")
        self.assertFalse(status["enabled"])
        self.assertEqual(status["status"], "invalid_config")
        self.assertEqual(status["reason"], "web_search_provider_unknown")
        self.assertEqual(status["provider"], "duckduckgo")
        self.assertEqual(client.calls, [])

    def test_execution_fails_without_calling_any_provider(self) -> None:
        client = _RecordingRestClient()
        handler = self.handler(client=client)
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "q"}),
            context=_context(),
        )
        self.assertEqual(client.calls, [])
        self.assertEqual(result.stream_events[0]["status"], "unavailable")
        self.assertEqual(result.stream_events[0]["reason"], "web_search_provider_unknown")
        self.assertEqual(result.state_updates["web_search_provider"], "duckduckgo")
        self.assertIn("duckduckgo", result.followup_context)
        self.assertIn("不会自动改选", result.followup_context)

    def test_error_text_never_contains_credentials(self) -> None:
        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", "sk-should-not-leak"):
            handler = self.handler(client=_RecordingRestClient())
            result = handler.execute(
                call=handler.normalize_call({"type": "web_search", "query": "q"}),
                context=_context(),
            )
        self.assertNotIn("sk-should-not-leak", result.followup_context)
        self.assertNotIn("sk-should-not-leak", str(result.state_updates))

    def test_display_readiness_and_execution_report_the_same_provider(self) -> None:
        handler = self.handler(client=_RecordingRestClient())
        status = handler.capability_status(profile_user_id="p1")
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "q"}),
            context=_context(),
        )
        self.assertEqual(status["provider"], "duckduckgo")
        self.assertEqual(result.state_updates["web_search_provider"], "duckduckgo")
        self.assertEqual(handler._search_provider_display(), "duckduckgo")


class ConfiguredProviderConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def handler(self, *, client=None) -> WebSearchToolHandler:
        return WebSearchToolHandler(
            config_base_dir=self.directory,
            search_rest_client=client,
            mcp_tool_caller=object(),
            readiness_probe_in_background=False,
        )

    def test_deepseek_configuration_is_consistent_across_readiness_and_execution(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "deepseek"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", ""
        ), patch.object(config, "TEXT_API_KEY", ""), patch.object(
            config, "CHAT_API_KEY", ""
        ), patch.object(config, "TEXT_BASE_URL", ""), patch.object(
            config, "CHAT_BASE_URL", ""
        ):
            client = _RecordingRestClient()
            handler = self.handler(client=client)
            self.assertEqual(handler._search_provider_display(), "DeepSeek")
            result = handler.execute(
                call=handler.normalize_call({"type": "web_search", "query": "q"}),
                context=_context(),
            )
        # Missing credentials surface as their own reason, not as another provider.
        self.assertEqual(result.state_updates["web_search_provider"], "deepseek")
        self.assertNotIn("anysearch", result.followup_context.lower())

    def test_anysearch_without_usable_transport_reports_its_own_reason(self) -> None:
        """AnySearch has no key of its own: a missing transport is its own state."""

        with patch.object(config, "WEB_SEARCH_PROVIDER", "anysearch"):
            handler = self.handler()
            result = handler.execute(
                call=handler.normalize_call({"type": "web_search", "query": "q"}),
                context=_context(),
            )
        self.assertEqual(result.state_updates["web_search_provider"], "anysearch")
        self.assertNotEqual(result.state_updates["web_search_provider"], "deepseek")


class AnySearchFallbackPolicyTests(unittest.TestCase):
    """Only the documented MCP→REST fallback may move work to another transport."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def test_mcp_transport_failure_falls_back_to_rest(self) -> None:
        class _FailingMcp:
            def __init__(self) -> None:
                self.calls = 0

            async def __call__(self, **_kwargs):
                self.calls += 1
                raise RuntimeError("transport broke")

        client = _RecordingRestClient()
        with patch.object(config, "WEB_SEARCH_PROVIDER", "anysearch"):
            handler = WebSearchToolHandler(
                config_base_dir=self.directory,
                search_rest_client=client,
                mcp_tool_caller=_FailingMcp(),
                readiness_probe_in_background=False,
            )
            handler.server_id = "anysearch"
            result = handler.execute(
                call=handler.normalize_call({"type": "web_search", "query": "q"}),
                context=_context(),
            )
        self.assertEqual(result.state_updates["web_search_provider"], "anysearch")
        self.assertTrue(client.calls, "documented fallback should reach REST")

    def test_unsupported_action_is_explicitly_unavailable(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "deepseek"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"
        ):
            handler = WebSearchToolHandler(
                config_base_dir=self.directory,
                mcp_tool_caller=object(),
                readiness_probe_in_background=False,
            )
            result = handler.execute(
                call=handler.normalize_call(
                    {"type": "web_search", "action": "get_sub_domains", "domains": ["example.com"]}
                ),
                context=_context(),
            )
        self.assertEqual(result.state_updates["web_search_reason"], "unsupported_action")
        self.assertIn("domain", result.followup_context.lower())


class ProviderSelectionSharedResultTests(unittest.TestCase):
    def test_selection_object_is_named_not_recomputed_per_consumer(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "duckduckgo"):
            first = resolve_web_search_provider_selection()
            second = resolve_web_search_provider_selection()
        self.assertEqual(first, second)
        self.assertEqual(first.reason, "web_search_provider_unknown")


class _ThirdPartyRestClient:
    """Minimal stand-in for a provider that is not AnySearch or DeepSeek."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    @property
    def endpoint(self) -> str:
        return "https://third-party-search.test"

    def call(self, *, action: str, arguments: dict) -> dict:
        self.calls.append((action, dict(arguments)))
        if action == "search":
            return {"results": [{"title": "third", "url": "https://example.org/", "snippet": "ok"}]}
        return {"results": []}


class ThirdPartyProviderExtensionTests(unittest.TestCase):
    """A new provider joins through the registry, not a consumer-side branch.

    The double lives only in this test process: it registers a descriptor
    through the same entry point a real provider would use and is removed in
    cleanup, so nothing is written to a production plugin or market directory.
    """

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.clients: list[_ThirdPartyRestClient] = []

        def _factory(timeout_seconds: float) -> _ThirdPartyRestClient:
            del timeout_seconds
            client = _ThirdPartyRestClient()
            self.clients.append(client)
            return client

        self.descriptor = SearchProviderDescriptor(
            provider_id="fixture_search",
            display_name="Fixture 搜索",
            aliases=frozenset({"fixture_search", "fixture"}),
            supported_actions=frozenset({"search", "batch_search"}),
            uses_mcp=False,
            rest_client_factory=_factory,
            transient_reasons=frozenset({"fixture_rate_limited"}),
        )
        register_provider(self.descriptor)
        self.addCleanup(unregister_provider, "fixture_search")
        provider = patch.object(config, "WEB_SEARCH_PROVIDER", "fixture")
        provider.start()
        self.addCleanup(provider.stop)

    def handler(self) -> WebSearchToolHandler:
        return WebSearchToolHandler(
            config_base_dir=self.directory,
            mcp_tool_caller=object(),
            readiness_probe_in_background=False,
        )

    def test_registry_resolves_the_new_provider_and_its_alias(self) -> None:
        for value in ("fixture_search", "fixture"):
            with self.subTest(value=value), patch.object(config, "WEB_SEARCH_PROVIDER", value):
                self.assertEqual(resolve_web_search_provider(), "fixture_search")

    def test_clients_are_built_through_the_descriptor_factory(self) -> None:
        client = build_search_rest_client(provider="fixture")
        self.assertIsInstance(client, _ThirdPartyRestClient)
        self.assertNotIsInstance(client, AnySearchRestClient)

    def test_display_readiness_and_execution_use_the_descriptor(self) -> None:
        handler = self.handler()
        status = handler.capability_status(profile_user_id="p1")
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "fixture query"}),
            context=_context(),
        )
        self.assertEqual(handler._search_provider_display(), "Fixture 搜索")
        self.assertEqual(status.get("provider", "fixture_search"), "fixture_search")
        self.assertEqual(result.state_updates["web_search_provider"], "fixture_search")
        self.assertEqual(result.stream_events[0]["provider"], "fixture_search")

    def test_declared_actions_are_honoured_without_name_branches(self) -> None:
        handler = self.handler()
        unsupported = handler.execute(
            call=handler.normalize_call(
                {"type": "web_search", "action": "get_sub_domains", "domains": ["example.com"]}
            ),
            context=_context(),
        )
        self.assertEqual(unsupported.state_updates["web_search_reason"], "unsupported_action")
        supported = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "fixture query"}),
            context=_context(),
        )
        self.assertNotEqual(supported.state_updates.get("web_search_reason"), "unsupported_action")

    def test_transient_classification_comes_from_the_descriptor(self) -> None:
        handler = self.handler()
        self.assertTrue(handler._search_provider_descriptor().is_transient("fixture_rate_limited"))
        self.assertFalse(handler._search_provider_descriptor().is_transient("deepseek_timeout"))


class ProviderRegistryLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.client = _ThirdPartyRestClient()
        self.descriptor = SearchProviderDescriptor(
            provider_id="review_search",
            display_name="Original",
            aliases=frozenset({"review"}),
            rest_client_factory=lambda timeout: self.client,
        )
        register_provider(self.descriptor)
        self.addCleanup(unregister_provider, "review_search")

    def test_registration_lookup_and_removal_share_name_normalization(self) -> None:
        descriptor = replace(
            self.descriptor, provider_id="Review-Extra", aliases=frozenset({"Review-Alias"})
        )
        register_provider(descriptor)
        self.addCleanup(unregister_provider, "review_extra")
        for value in ("Review-Extra", "review_extra", "Review-Alias", "review_alias"):
            with self.subTest(value=value):
                selection = resolve_web_search_provider_selection(configured=value)
                self.assertTrue(selection.ok, selection)
                self.assertEqual(selection.provider_id, "review_extra")
                self.assertEqual(get_provider_descriptor(value), selection.descriptor)
                self.assertIs(build_search_rest_client(provider=value), self.client)
        self.assertIn("review_extra", known_provider_ids())
        self.assertNotIn("Review-Extra", known_provider_ids())
        unregister_provider("Review-Alias")
        self.assertIsNone(get_provider_descriptor("review_extra"))
        self.assertIsNone(get_provider_descriptor("review_alias"))

    def test_conflicts_cannot_replace_a_provider_or_partially_publish_aliases(self) -> None:
        original = get_provider_descriptor("review")
        before = known_provider_ids()
        conflicts = (
            replace(self.descriptor, display_name="Replacement", aliases=frozenset({"new_alias"})),
            replace(self.descriptor, provider_id="new_provider"),
            replace(self.descriptor, provider_id="review", aliases=frozenset({"new_alias"})),
        )
        for descriptor in conflicts:
            with self.subTest(provider=descriptor.provider_id):
                with self.assertRaisesRegex(ValueError, "search_provider_registration_conflict"):
                    register_provider(descriptor)
                self.assertEqual(known_provider_ids(), before)
                self.assertIs(get_provider_descriptor("review_search"), original)
                self.assertIs(get_provider_descriptor("review"), original)
                self.assertIsNone(get_provider_descriptor("new_alias"))
                self.assertIsNone(get_provider_descriptor("new_provider"))

    def test_empty_and_auto_aliases_are_rejected_before_registration(self) -> None:
        for alias in ("", "  ", "Auto"):
            with self.subTest(alias=alias):
                descriptor = replace(
                    self.descriptor, provider_id="bad_alias_provider", aliases=frozenset({alias})
                )
                with self.assertRaisesRegex(ValueError, "search_provider_alias_invalid"):
                    register_provider(descriptor)
                self.assertIsNone(get_provider_descriptor("bad_alias_provider"))

    def test_auto_reports_a_missing_default_without_switching_provider(self) -> None:
        for provider, key in (("anysearch", ""), ("deepseek", "dedicated")):
            with self.subTest(provider=provider), patch.object(config, "DEEPSEEK_SEARCH_API_KEY", key):
                descriptor = get_provider_descriptor(provider)
                unregister_provider(provider)
                try:
                    selection = resolve_web_search_provider_selection(configured="auto")
                    self.assertFalse(selection.ok)
                    self.assertEqual(selection.reason, PROVIDER_UNAVAILABLE_REASON)
                    with self.assertRaises(WebSearchProviderError) as raised:
                        build_search_rest_client(provider="auto")
                    self.assertEqual(raised.exception.reason, PROVIDER_UNAVAILABLE_REASON)
                    handler = WebSearchToolHandler(
                        config_base_dir=self.directory, search_provider="auto", mcp_tool_caller=object()
                    )
                    self.assertEqual(
                        handler.capability_status(profile_user_id="p1")["reason"],
                        PROVIDER_UNAVAILABLE_REASON,
                    )
                finally:
                    register_provider(descriptor)

    def test_handler_builds_the_client_from_its_captured_selection(self) -> None:
        selection = resolve_web_search_provider_selection(configured="review")
        replacement_client = _ThirdPartyRestClient()
        replacement = replace(
            self.descriptor, display_name="Replacement", rest_client_factory=lambda timeout: replacement_client
        )

        def resolve_then_replace(**kwargs):
            unregister_provider("review_search")
            register_provider(replacement)
            return selection

        with patch(
            "companion_v01.tools.handlers.web_browser.resolve_web_search_provider_selection",
            side_effect=resolve_then_replace,
        ):
            handler = WebSearchToolHandler(
                config_base_dir=self.directory, search_provider="review", mcp_tool_caller=object(),
                readiness_probe_in_background=False,
            )
        self.assertEqual(handler._search_provider_display(), "Original")
        self.assertIs(handler.search_rest_client, self.client)
        self.assertIs(build_search_rest_client(provider="review_search"), replacement_client)
        result = handler.execute(
            call=handler.normalize_call({"type": "web_search", "query": "q"}), context=_context()
        )
        self.assertEqual(result.state_updates["web_search_provider"], "review_search")
        self.assertTrue(self.client.calls)
        self.assertEqual(replacement_client.calls, [])


class DefaultBackgroundReadinessTests(unittest.TestCase):
    def test_default_probe_returns_checking_then_caches_success_or_failure(self) -> None:
        thread_type = threading.Thread
        for provider in ("anysearch", "deepseek"):
            for failed in (False, True):
                with self.subTest(provider=provider, failed=failed), tempfile.TemporaryDirectory() as directory:
                    entered = threading.Event()
                    release = threading.Event()
                    workers = []

                    class BlockingClient(_RecordingRestClient):
                        def call(self, **kwargs):
                            entered.set()
                            if not release.wait(2):
                                raise RuntimeError("test_probe_not_released")
                            if failed:
                                raise SearchRestError(f"{provider}_rate_limited", retryable=True)
                            return super().call(**kwargs)

                    def start_thread(*args, **kwargs):
                        worker = thread_type(*args, **kwargs)
                        workers.append(worker)
                        return worker

                    handler = WebSearchToolHandler(
                        config_base_dir=directory, search_provider=provider,
                        search_rest_client=BlockingClient(), mcp_tool_caller=object(),
                    )
                    try:
                        with patch(
                            "companion_v01.tools.handlers.web_browser_runtime.search_readiness.threading.Thread",
                            side_effect=start_thread,
                        ):
                            status = handler.capability_status(profile_user_id="p1")
                            self.assertEqual(status["status"], "checking")
                            self.assertEqual(status["reason"], f"{provider}_rest_probe_pending")
                            self.assertTrue(entered.wait(1))
                            self.assertEqual(handler.capability_status(profile_user_id="p1"), status)
                            self.assertEqual(len(workers), 1)
                    finally:
                        release.set()
                        for worker in workers:
                            worker.join(2)
                            self.assertFalse(worker.is_alive())
                    terminal = handler.capability_status(profile_user_id="p1")
                    self.assertEqual(terminal["status"], "unavailable" if failed else "ready")
                    self.assertEqual(terminal["healthy"], not failed)
                    self.assertEqual(terminal["reason"], f"{provider}_rate_limited" if failed else "")
                    self.assertEqual(len(workers), 1)


if __name__ == "__main__":
    unittest.main()
