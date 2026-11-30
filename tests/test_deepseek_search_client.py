from __future__ import annotations

import json
import unittest
import urllib.error
from unittest.mock import patch

import config
from companion_v01.deepseek_search_client import DeepSeekSearchClient
from companion_v01.search_provider_contract import SearchRestError
from companion_v01.web_search_provider import (
    AnySearchRestClient,
    WebSearchProviderError,
    build_search_rest_client,
    deepseek_search_api_key,
    resolve_web_search_provider,
    resolve_web_search_provider_selection,
)


class _Response:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None

    def read(self, limit: int) -> bytes:
        return self._raw[:limit]


class DeepSeekSearchClientTests(unittest.TestCase):
    def _client(self, requests, payload=None, key="test-key"):
        def open_request(request, *, timeout):
            requests.append((request, timeout))
            return _Response(payload if payload is not None else {"results": []})

        return DeepSeekSearchClient(api_key_provider=lambda: key, urlopen=open_request)

    def test_search_maps_count_domain_and_projects_results(self) -> None:
        requests = []
        client = self._client(
            requests,
            {
                "results": [
                    {
                        "title": "DeepSeek V4",
                        "url": "https://example.com/v4",
                        "snippet": "短摘要",
                        "summary": "长摘要",
                        "site_name": "Example News",
                        "date": "2026-06-01T00:00:00+00:00",
                        "authority": 3,
                    },
                    {"title": "no url"},
                ]
            },
        )

        result = client.call(
            action="search", arguments={"query": "DeepSeek V4", "max_results": 3, "domain": "example.com"}
        )

        request, timeout = requests[0]
        body = json.loads(request.data.decode("utf-8"))
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(request.full_url, "https://api.deepseek.com/v1/tools/search")
        self.assertEqual(headers["authorization"], "Bearer test-key")
        self.assertEqual(body["query"], "DeepSeek V4 site:example.com")
        self.assertEqual(body["count"], 3)
        self.assertNotIn("need_content", body)
        self.assertGreater(timeout, 0)
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["source"], "Example News")
        self.assertEqual(result["results"][0]["date"], "2026-06-01T00:00:00+00:00")

    def test_query_and_site_clause_fit_the_api_limit(self) -> None:
        requests = []
        client = self._client(requests)
        client.call(
            action="search",
            arguments={"query": "查" * 400, "max_results": 1, "domain": "example.com"},
        )

        body = json.loads(requests[0][0].data.decode("utf-8"))
        self.assertLessEqual(len(body["query"]), 128)
        self.assertTrue(body["query"].endswith(" site:example.com"))

    def test_need_content_is_forwarded_only_when_requested(self) -> None:
        requests = []
        client = self._client(requests)
        client.call(action="search", arguments={"query": "天气", "need_content": True})

        self.assertTrue(json.loads(requests[0][0].data.decode("utf-8"))["need_content"])

    def test_missing_key_fails_without_a_request(self) -> None:
        requests = []
        client = self._client(requests, key="")

        with self.assertRaises(SearchRestError) as raised:
            client.call(action="search", arguments={"query": "公开信息"})

        self.assertEqual(raised.exception.reason, "deepseek_api_key_missing")
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(requests, [])

    def test_http_failures_map_to_structured_reasons(self) -> None:
        cases = [
            (401, "search", "deepseek_auth_rejected", False),
            (402, "search", "deepseek_insufficient_balance", False),
            (429, "search", "deepseek_rate_limited", True),
            (500, "search", "deepseek_http_error", True),
            (403, "extract", "deepseek_fetch_rejected", False),
            (404, "extract", "deepseek_page_unavailable", False),
        ]
        for code, action, reason, retryable in cases:
            def open_request(request, *, timeout, status=code):
                raise urllib.error.HTTPError(request.full_url, status, "failed", {}, None)

            client = DeepSeekSearchClient(api_key_provider=lambda: "k", urlopen=open_request)
            arguments = {"url": "https://example.com/a"} if action == "extract" else {"query": "公开信息"}
            with self.subTest(code=code, action=action):
                with self.assertRaises(SearchRestError) as raised:
                    client.call(action=action, arguments=arguments)
                self.assertEqual(raised.exception.reason, reason)
                self.assertEqual(raised.exception.retryable, retryable)

    def test_batch_search_deduplicates_urls_across_queries(self) -> None:
        calls = 0

        def open_request(request, *, timeout):
            nonlocal calls
            calls += 1
            return _Response({"results": [{"title": f"结果{calls}", "url": "https://example.com/same"}]})

        client = DeepSeekSearchClient(api_key_provider=lambda: "k", urlopen=open_request)
        result = client.call(
            action="batch_search",
            arguments={"queries": [{"query": "查询一"}, {"query": "查询二"}]},
        )

        self.assertEqual(calls, 2)
        self.assertEqual(len(result["results"]), 1)

    def test_extract_returns_markdown_and_rejects_empty_pages(self) -> None:
        requests = []
        client = self._client(requests, {"title": "文章", "content": "# 正文"})
        result = client.call(action="extract", arguments={"url": "https://example.com/a"})

        self.assertEqual(result["title"], "文章")
        self.assertEqual(result["content"], "# 正文")
        self.assertEqual(json.loads(requests[0][0].data.decode("utf-8")), {"url": "https://example.com/a"})

        empty = self._client([], {"title": "空", "content": ""})
        with self.assertRaises(SearchRestError) as raised:
            empty.call(action="extract", arguments={"url": "https://example.com/a"})
        self.assertEqual(raised.exception.reason, "deepseek_page_empty")

    def test_extract_preserves_markdown_and_literal_escapes(self) -> None:
        source = (
            "\\# 标题\n"
            "行内代码 `\\d+\\.\\d+` 保持字面量\n"
            "\\*literal\\* 与 \\| 表格 \\|\n"
            "```\n\\# not a heading\n```\n"
            "https\\:\\/\\/example.com"
        )
        client = self._client([], {"title": "文章", "content": source})
        result = client.call(action="extract", arguments={"url": "https://example.com/a"})

        self.assertEqual(result["content"], source)

    def test_site_filter_prefers_the_narrower_sub_domain(self) -> None:
        requests = []
        client = self._client(requests)
        client.call(
            action="search",
            arguments={"query": "docs", "domain": "example.com", "sub_domain": "docs.example.com"},
        )

        body = json.loads(requests[0][0].data.decode("utf-8"))
        self.assertEqual(body["query"], "docs site:docs.example.com")

    def test_site_filter_rejects_unexpressible_combinations(self) -> None:
        cases = [
            ({"query": "q", "domain": "example.com", "sub_domain": "other.com"}, "deepseek_site_filter_conflict"),
            ({"query": "q", "domain": "exa mple.com"}, "deepseek_site_filter_invalid"),
            ({"query": "q", "domain": "a" * 125 + ".com"}, "deepseek_site_filter_too_long"),
        ]
        for arguments, reason in cases:
            with self.subTest(arguments=arguments):
                with self.assertRaises(SearchRestError) as raised:
                    self._client([]).call(action="search", arguments=arguments)
                self.assertEqual(raised.exception.reason, reason)

    def test_long_domain_keeps_the_final_query_within_the_limit(self) -> None:
        requests = []
        client = self._client(requests)
        domain = "a" * 96 + ".com"
        client.call(action="search", arguments={"query": "查" * 200, "domain": domain})

        body = json.loads(requests[0][0].data.decode("utf-8"))
        self.assertLessEqual(len(body["query"]), 128)
        self.assertTrue(body["query"].endswith(" site:" + domain))

    def test_query_site_term_must_agree_with_domain_arguments(self) -> None:
        requests = []
        client = self._client(requests)
        client.call(action="search", arguments={"query": "docs site:example.com", "domain": "example.com"})

        body = json.loads(requests[0][0].data.decode("utf-8"))
        self.assertEqual(body["query"], "docs site:example.com")
        self.assertEqual(body["query"].count("site:"), 1)

        with self.assertRaises(SearchRestError) as raised:
            self._client([]).call(
                action="search", arguments={"query": "docs site:other.com", "domain": "example.com"}
            )
        self.assertEqual(raised.exception.reason, "deepseek_site_filter_conflict")

    def test_truncation_does_not_cut_a_site_term(self) -> None:
        with self.assertRaises(SearchRestError) as raised:
            self._client([]).call(
                action="search", arguments={"query": "查" * 130 + " site:example.com"}
            )
        self.assertEqual(raised.exception.reason, "deepseek_query_too_long")

        requests = []
        self._client(requests).call(
            action="search", arguments={"query": "查" * 100 + " site:example.com"}
        )
        body = json.loads(requests[0][0].data.decode("utf-8"))
        self.assertEqual(body["query"], "查" * 100 + " site:example.com")

    def test_domain_capability_is_reported_unsupported(self) -> None:
        with self.assertRaises(SearchRestError) as raised:
            self._client([]).call(action="get_sub_domains", arguments={"domain": "example.com"})
        self.assertEqual(raised.exception.reason, "deepseek_action_unsupported")

    def test_malformed_payload_is_structured(self) -> None:
        client = self._client([], {"results": "not-a-list"})
        with self.assertRaises(SearchRestError) as raised:
            client.call(action="search", arguments={"query": "公开信息"})
        self.assertEqual(raised.exception.reason, "deepseek_invalid_response")
        self.assertTrue(raised.exception.retryable)


class WebSearchProviderTests(unittest.TestCase):
    def test_auto_uses_anysearch_until_a_dedicated_key_exists(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "auto"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", ""
        ):
            self.assertEqual(resolve_web_search_provider(), "anysearch")

        with patch.object(config, "WEB_SEARCH_PROVIDER", "auto"), patch.object(
            config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"
        ):
            self.assertEqual(resolve_web_search_provider(), "deepseek")

    def test_explicit_providers_and_aliases(self) -> None:
        with patch.object(config, "WEB_SEARCH_PROVIDER", "deepseek"):
            self.assertEqual(resolve_web_search_provider(), "deepseek")
        with patch.object(config, "WEB_SEARCH_PROVIDER", "Any-Search"):
            self.assertEqual(resolve_web_search_provider(), "anysearch")

    def test_unknown_provider_reports_configuration_error(self) -> None:
        """An explicit unknown provider is reported, never silently reselected."""

        for value in ("nonsense", "duckduckgo", "bing"):
            with self.subTest(value=value), patch.object(
                config, "WEB_SEARCH_PROVIDER", value
            ), patch.object(config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"):
                selection = resolve_web_search_provider_selection()
                self.assertFalse(selection.ok)
                self.assertEqual(selection.provider_id, "")
                self.assertEqual(selection.reason, "web_search_provider_unknown")
                self.assertEqual(selection.requested, value)
                with self.assertRaises(WebSearchProviderError) as raised:
                    resolve_web_search_provider()
                self.assertEqual(raised.exception.reason, "web_search_provider_unknown")
                with self.assertRaises(WebSearchProviderError) as raised_client:
                    build_search_rest_client(provider=value)
                self.assertEqual(raised_client.exception.reason, "web_search_provider_unknown")

    def test_chat_key_fallback_only_for_the_official_deepseek_host(self) -> None:
        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", ""), patch.object(
            config, "TEXT_API_KEY", "chat-key"
        ), patch.object(config, "TEXT_BASE_URL", "https://api.deepseek.com"), patch.object(
            config, "CHAT_BASE_URL", ""
        ):
            self.assertEqual(deepseek_search_api_key(), "chat-key")

        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", ""), patch.object(
            config, "TEXT_API_KEY", "relay-key"
        ), patch.object(config, "TEXT_BASE_URL", "https://relay.example.com/v1"), patch.object(
            config, "CHAT_BASE_URL", ""
        ):
            self.assertEqual(deepseek_search_api_key(), "")

    def test_key_is_only_reused_with_its_own_base_url(self) -> None:
        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", ""), patch.object(
            config, "TEXT_API_KEY", "relay-key"
        ), patch.object(config, "TEXT_BASE_URL", "https://relay.example.com/v1"), patch.object(
            config, "CHAT_API_KEY", "official-chat-key"
        ), patch.object(config, "CHAT_BASE_URL", "https://api.deepseek.com"):
            self.assertEqual(deepseek_search_api_key(), "official-chat-key")

        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", ""), patch.object(
            config, "TEXT_API_KEY", ""
        ), patch.object(config, "TEXT_BASE_URL", ""), patch.object(
            config, "CHAT_API_KEY", "official-chat-key"
        ), patch.object(config, "CHAT_BASE_URL", "https://api.deepseek.com"):
            self.assertEqual(deepseek_search_api_key(), "official-chat-key")

        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", ""), patch.object(
            config, "TEXT_API_KEY", "official-text-key"
        ), patch.object(config, "TEXT_BASE_URL", "https://api.deepseek.com"), patch.object(
            config, "CHAT_API_KEY", "relay-key"
        ), patch.object(config, "CHAT_BASE_URL", "https://relay.example.com/v1"):
            self.assertEqual(deepseek_search_api_key(), "official-text-key")

        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", ""), patch.object(
            config, "TEXT_API_KEY", "relay-key"
        ), patch.object(config, "TEXT_BASE_URL", "https://relay.example.com/v1"), patch.object(
            config, "CHAT_API_KEY", "other-relay-key"
        ), patch.object(config, "CHAT_BASE_URL", "https://other.example.com/v1"):
            self.assertEqual(deepseek_search_api_key(), "")

    def test_dedicated_key_wins_over_chat_pairs(self) -> None:
        with patch.object(config, "DEEPSEEK_SEARCH_API_KEY", "dedicated"), patch.object(
            config, "TEXT_API_KEY", "relay-key"
        ), patch.object(config, "TEXT_BASE_URL", "https://api.deepseek.com"):
            self.assertEqual(deepseek_search_api_key(), "dedicated")

    def test_builder_returns_the_selected_client(self) -> None:
        with patch.object(config, "DEEPSEEK_SEARCH_API_HOST", "https://api.deepseek.com"):
            client = build_search_rest_client(provider="deepseek", timeout_seconds=12.0)
        self.assertIsInstance(client, DeepSeekSearchClient)
        self.assertEqual(client.timeout_seconds, 12.0)
        self.assertEqual(client.endpoint, "https://api.deepseek.com/v1/tools/search")
        self.assertEqual(client.fetch_endpoint, "https://api.deepseek.com/v1/tools/fetch")

        fallback = build_search_rest_client(provider="anysearch", timeout_seconds=12.0)
        self.assertIsInstance(fallback, AnySearchRestClient)


if __name__ == "__main__":
    unittest.main()
