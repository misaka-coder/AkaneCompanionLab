"""Bounded client for DeepSeek's official Search and Fetch APIs.

`POST {host}/v1/tools/search` returns ranked public web results; `POST
{host}/v1/tools/fetch` returns one page as Markdown. Both use the DeepSeek API
key as a Bearer token, are billed per successful request and share an
account-wide 5 QPS limit, so this client performs no retry of its own and keeps
the call budget of the tool runtime.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .search_provider_contract import SearchRestError

DEFAULT_DEEPSEEK_API_HOST = "https://api.deepseek.com"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_QUERY_CHARS = 128
MAX_COUNT = 50
MAX_QUERIES = 4


def _normalize_site_host(value: Any) -> str:
    """Reduce a domain argument to the bare host usable in a `site:` term."""

    text = str(value or "").strip().lower().rstrip(".")
    if not text or not text.isascii():
        return ""
    if "://" in text:
        try:
            text = (urllib.parse.urlparse(text).hostname or "").lower()
        except ValueError:
            return ""
    if not text or " " in text or "/" in text or ":" in text:
        return ""
    if not re.fullmatch(r"[a-z0-9.-]{1,253}", text):
        return ""
    if ".." in text or text.startswith((".", "-")) or text.endswith("-"):
        return ""
    if text in {"localhost"} or text.endswith(".local"):
        return ""
    return text


def _query_site_hosts(query: str) -> list[str]:
    return [
        match.group(1).strip("/").lower()
        for match in re.finditer(r"site:\s*([^\s,]+)", str(query or ""), re.IGNORECASE)
    ]


def _fit_query(query: str, site_clause: str) -> str:
    """Return a query that fits the API limit without cutting a `site:` term."""

    budget = MAX_QUERY_CHARS - len(site_clause)
    if budget < 1:
        raise SearchRestError("deepseek_site_filter_too_long", retryable=False)
    if len(query) <= budget:
        return (query + site_clause).strip()
    head = query[:budget]
    cut = head.rfind(" ")
    if cut > 0:
        head = head[:cut]
    if head.count("site:") != query.count("site:"):
        raise SearchRestError("deepseek_query_too_long", retryable=False)
    return (head + site_clause).strip()


class DeepSeekSearchClient:
    """Call DeepSeek Search/Fetch without depending on its model endpoints."""

    label = "deepseek"

    def __init__(
        self,
        *,
        api_host: str = DEFAULT_DEEPSEEK_API_HOST,
        timeout_seconds: float = 20.0,
        api_key_provider: Callable[[], str] | None = None,
        urlopen: Callable[..., Any] | None = None,
    ) -> None:
        host = str(api_host or DEFAULT_DEEPSEEK_API_HOST).strip().rstrip("/")
        self.api_host = host if host.startswith(("https://", "http://")) else DEFAULT_DEEPSEEK_API_HOST
        self.endpoint = f"{self.api_host}/v1/tools/search"
        self.fetch_endpoint = f"{self.api_host}/v1/tools/fetch"
        self.timeout_seconds = max(2.0, min(60.0, float(timeout_seconds)))
        self._api_key_provider = api_key_provider or (
            lambda: str(os.environ.get("DEEPSEEK_SEARCH_API_KEY") or "")
        )
        self._urlopen = urlopen or urllib.request.urlopen

    def api_key(self) -> str:
        return str(self._api_key_provider() or "").strip()

    def call(self, *, action: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        normalized_action = str(action or "search").strip().lower()
        if normalized_action == "search":
            return {"results": self._search(arguments)}
        if normalized_action == "batch_search":
            return {"results": self._batch_search(arguments)}
        if normalized_action == "extract":
            return self._fetch(arguments)
        if normalized_action == "get_sub_domains":
            raise SearchRestError("deepseek_action_unsupported", retryable=False)
        raise SearchRestError("deepseek_action_unsupported", retryable=False)

    def _batch_search(self, arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
        raw_queries = arguments.get("queries")
        queries = raw_queries if isinstance(raw_queries, Sequence) and not isinstance(raw_queries, str) else ()
        merged: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for raw in list(queries)[:MAX_QUERIES]:
            query_args = dict(raw) if isinstance(raw, Mapping) else {"query": str(raw or "")}
            for item in self._search(query_args):
                url = str(item.get("url") or "").strip()
                dedupe_key = url or json.dumps(item, ensure_ascii=True, sort_keys=True, default=str)
                if dedupe_key in seen_urls:
                    continue
                seen_urls.add(dedupe_key)
                item.setdefault("search_query", str(query_args.get("query") or "")[:240])
                merged.append(item)
        return merged

    def _search(self, arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
        query = " ".join(str(arguments.get("query") or "").strip().split())
        if not query:
            raise SearchRestError("deepseek_query_missing", retryable=False)
        try:
            count = max(1, min(MAX_COUNT, int(arguments.get("max_results") or 5)))
        except (TypeError, ValueError, OverflowError):
            count = 5
        requested_host = self._site_host(arguments)
        if "site:" in query.lower():
            if requested_host and requested_host not in set(_query_site_hosts(query)):
                raise SearchRestError("deepseek_site_filter_conflict", retryable=False)
            site_clause = ""
        else:
            site_clause = f" site:{requested_host}" if requested_host else ""
        query = _fit_query(query, site_clause)
        if not query:
            raise SearchRestError("deepseek_query_missing", retryable=False)
        payload: dict[str, Any] = {"query": query, "count": count}
        ori_question = " ".join(str(arguments.get("ori_question") or "").strip().split())[:MAX_QUERY_CHARS]
        if ori_question:
            payload["ori_question"] = ori_question
        if bool(arguments.get("need_content")):
            payload["need_content"] = True
        decoded = self._post(self.endpoint, payload, action="search")
        results = decoded.get("results")
        if not isinstance(results, list):
            raise SearchRestError("deepseek_invalid_response", retryable=True)
        normalized: list[dict[str, Any]] = []
        for item in results[:count]:
            if not isinstance(item, Mapping):
                continue
            entry = dict(item)
            url = str(entry.get("url") or "").strip()
            if not url:
                continue
            entry["url"] = url
            if not entry.get("title"):
                entry["title"] = "无标题"
            if not str(entry.get("source") or "").strip() and entry.get("site_name"):
                entry["source"] = str(entry.get("site_name") or "").strip()
            normalized.append(entry)
        return normalized

    def _fetch(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        url = str(arguments.get("url") or "").strip()
        if not url:
            raise SearchRestError("deepseek_url_missing", retryable=False)
        decoded = self._post(self.fetch_endpoint, {"url": url}, action="extract")
        title = str(decoded.get("title") or "").strip()
        content = str(decoded.get("content") or "").strip()
        if not content:
            raise SearchRestError("deepseek_page_empty", retryable=False)
        # Fetch returns Markdown verbatim: its backslash escapes are part of the
        # document (inline code, literals), so the client must not rewrite them.
        return {"url": url, "title": title, "content": content}

    def _post(self, endpoint: str, payload: Mapping[str, Any], *, action: str) -> Mapping[str, Any]:
        api_key = self.api_key()
        if not api_key:
            raise SearchRestError("deepseek_api_key_missing", retryable=False)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self._urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            reason, retryable = self._http_error_reason(int(exc.code or 0), action=action)
            raise SearchRestError(reason, retryable=retryable) from None
        except (TimeoutError, urllib.error.URLError, OSError):
            raise SearchRestError("deepseek_network_unavailable", retryable=True) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise SearchRestError("deepseek_response_too_large", retryable=False)
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SearchRestError("deepseek_invalid_response", retryable=True) from None
        if not isinstance(decoded, Mapping):
            raise SearchRestError("deepseek_invalid_response", retryable=True)
        error = decoded.get("error")
        if isinstance(error, Mapping):
            raise SearchRestError("deepseek_upstream_error", retryable=False)
        return decoded

    @staticmethod
    def _site_host(arguments: Mapping[str, Any]) -> str:
        """Return one host for a `site:` term, preferring the narrower one.

        `sub_domain` narrows `domain`, so it wins when both are present; a
        sub-domain outside the given domain cannot be expressed by a single
        `site:` term and fails instead of silently dropping one filter.
        """

        domain_raw = str(arguments.get("domain") or "").strip()
        sub_domain_raw = str(arguments.get("sub_domain") or "").strip()
        domain = _normalize_site_host(domain_raw)
        sub_domain = _normalize_site_host(sub_domain_raw)
        if (domain_raw and not domain) or (sub_domain_raw and not sub_domain):
            raise SearchRestError("deepseek_site_filter_invalid", retryable=False)
        if domain and sub_domain and sub_domain != domain:
            if not sub_domain.endswith("." + domain):
                raise SearchRestError("deepseek_site_filter_conflict", retryable=False)
        return sub_domain or domain

    @staticmethod
    def _http_error_reason(code: int, *, action: str) -> tuple[str, bool]:
        if code in {401, 403}:
            if code == 403 and action == "extract":
                return "deepseek_fetch_rejected", False
            return "deepseek_auth_rejected", False
        if code == 402:
            return "deepseek_insufficient_balance", False
        if code == 404:
            return ("deepseek_page_unavailable", False) if action == "extract" else ("deepseek_http_error", False)
        if code == 400:
            return "deepseek_invalid_request", False
        if code == 413:
            return "deepseek_request_too_large", False
        if code in {408, 504}:
            return "deepseek_timeout", True
        if code == 429:
            return "deepseek_rate_limited", True
        return "deepseek_http_error", 500 <= code < 600


__all__ = ["DeepSeekSearchClient", "DEFAULT_DEEPSEEK_API_HOST"]
