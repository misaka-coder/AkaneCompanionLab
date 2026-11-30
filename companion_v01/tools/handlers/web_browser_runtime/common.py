"""Shared scalar and URL validation without changing backend network policy."""

from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import urlparse

from ....network.urls import is_private_or_local_host


def normalize_http_url(
    value: Any,
    *,
    is_private_host: Callable[[str], bool],
    allow_private: bool = False,
    reject_secret_query: bool = False,
) -> str:
    url = str(value or "").strip()
    if not url or len(url) > 1600 or any(ord(ch) < 32 for ch in url) or re.search(r"\s", url):
        return ""
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname or ""
        # Accessing port validates malformed/out-of-range values too.
        parsed.port
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return ""
    if not hostname or (is_private_host(hostname) and not allow_private):
        return ""
    if reject_secret_query and re.search(r"(?i)(api[_-]?key|password|secret|token)=", parsed.query or ""):
        return ""
    return url


class BrowserCommonMixin:
    def _search_provider_id(self) -> str:
        """Selected provider ID, or an empty string when nothing was selected."""

        return self.search_provider_selection.provider_id

    def _search_provider_descriptor(self):
        """The selected provider's descriptor, or None when selection failed."""

        return self.search_provider_selection.descriptor

    def _search_provider_display(self) -> str:
        """Human label that keeps an unknown configured value identifiable.

        An unknown ``WEB_SEARCH_PROVIDER`` never resolved to a provider, so the
        label falls back to the configured value itself rather than naming a
        provider that was never selected.
        """

        descriptor = self._search_provider_descriptor()
        if descriptor is not None:
            return descriptor.display_name
        requested = self._search_provider_requested()
        if requested and requested != "auto":
            return requested[:40]
        return "联网搜索"

    def _search_provider_uses_mcp(self) -> bool:
        descriptor = self._search_provider_descriptor()
        return bool(descriptor is not None and descriptor.uses_mcp)

    def _search_provider_supports(self, action: str) -> bool:
        descriptor = self._search_provider_descriptor()
        if descriptor is None:
            return False
        return descriptor.supports(action)

    def _search_provider_reason_prefix(self) -> str:
        """Provider-scoped reason prefix, matching the descriptor's own reasons."""

        descriptor = self._search_provider_descriptor()
        return descriptor.reason_prefix if descriptor is not None else "search_provider"

    def _search_provider_config_error(self) -> str:
        """Return the configuration failure, if the provider never resolved.

        An unknown configured provider is a configuration error: readiness and
        execution must report it instead of answering through another provider.
        """

        return self.search_provider_selection.reason

    def _search_provider_requested(self) -> str:
        return self.search_provider_selection.requested

    def _search_provider_display_name(self) -> str:
        return self._search_provider_display()

    def _search_provider_state_id(self) -> str:
        """Provider identity for tool state; keeps an unknown value traceable."""

        if self._search_provider_config_error():
            requested = self._search_provider_requested()
            if requested and requested != "auto":
                return requested[:40]
            return ""
        return self._search_provider_id()

    def _is_private_or_local_host(self, hostname: str) -> bool:
        """Delegates the classification; each tool keeps its own allowance rule."""

        return is_private_or_local_host(hostname)

    def _coerce_int(self, value: Any, *, minimum: int, maximum: int, default: int) -> int:
        try:
            number = int(value)
        except Exception:
            number = default
        return max(minimum, min(maximum, number))

    def _clip(self, value: str, limit: int) -> str:
        text = str(value or "").strip()
        if len(text) <= limit:
            return text
        return text[: max(0, limit - 20)].rstrip() + "\n...[truncated]"
