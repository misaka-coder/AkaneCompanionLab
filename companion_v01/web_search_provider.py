"""Choose and build the REST client that backs the web_search tool.

Provider selection is a dependency-free decision so callers (readiness probes,
tool display, execution and the client factory) all observe the same result.

Every provider is described by one :class:`SearchProviderDescriptor`. The tool
runtime reads the descriptor instead of comparing provider names, so a new
provider can join by registering a descriptor through :func:`register_provider`
— it does not need another execution branch in the consumer.

The registry is process-local. Nothing here writes to a plugin or market
directory; a test double registers at test time and disappears with the process.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from threading import RLock
from typing import Any, Callable
from urllib.parse import urlparse

import config

from companion_v01.anysearch_rest_client import AnySearchRestClient
from companion_v01.deepseek_search_client import DeepSeekSearchClient
from companion_v01.search_provider_contract import SearchRestError

DEEPSEEK = "deepseek"
ANYSEARCH = "anysearch"
AUTO = "auto"

PROVIDER_UNKNOWN_REASON = "web_search_provider_unknown"
PROVIDER_UNAVAILABLE_REASON = "web_search_provider_unavailable"

# Transport failures that any MCP-fronted provider can report.
_MCP_TRANSIENT_REASONS = frozenset(
    {"mcp_tool_call_timeout", "mcp_call_failed", "mcp_result_error"}
)


@dataclass(frozen=True)
class SearchProviderDescriptor:
    """Everything the tool runtime needs to know about one provider.

    ``display_name``, ``supported_actions``, ``uses_mcp`` and
    ``transient_reasons`` replace the per-name branches that used to live in the
    browser/search runtime. ``rest_client_factory`` is the only way a REST
    client is constructed for this provider.
    """

    provider_id: str
    display_name: str
    aliases: frozenset[str] = field(default_factory=frozenset)
    supported_actions: frozenset[str] = field(
        default_factory=lambda: frozenset({"search", "batch_search", "extract"})
    )
    # Whether an MCP server may front this provider (with its own fallback rule).
    uses_mcp: bool = False
    rest_client_factory: Callable[[float], Any] | None = None
    transient_reasons: frozenset[str] = field(default_factory=frozenset)

    @property
    def reason_prefix(self) -> str:
        return self.provider_id

    def supports(self, action: str) -> bool:
        return str(action or "") in self.supported_actions

    def is_transient(self, reason: str) -> bool:
        return str(reason or "") in self.transient_reasons or str(reason or "") in _MCP_TRANSIENT_REASONS


def _build_anysearch_client(timeout_seconds: float) -> Any:
    return AnySearchRestClient(timeout_seconds=timeout_seconds)


def _build_deepseek_client(timeout_seconds: float) -> Any:
    return DeepSeekSearchClient(
        api_host=str(getattr(config, "DEEPSEEK_SEARCH_API_HOST", "") or "").strip(),
        timeout_seconds=timeout_seconds,
        api_key_provider=deepseek_search_api_key,
    )


ANYSEARCH_DESCRIPTOR = SearchProviderDescriptor(
    provider_id=ANYSEARCH,
    display_name="AnySearch",
    aliases=frozenset({"anysearch", "any_search", "as"}),
    supported_actions=frozenset({"search", "batch_search", "extract", "get_sub_domains"}),
    uses_mcp=True,
    rest_client_factory=_build_anysearch_client,
    transient_reasons=frozenset(
        {
            "anysearch_network_unavailable",
            "anysearch_rate_limited",
            "anysearch_http_error",
            "anysearch_upstream_error",
            "anysearch_rest_failed",
            "search_rest_failed",
        }
    ),
)

DEEPSEEK_DESCRIPTOR = SearchProviderDescriptor(
    provider_id=DEEPSEEK,
    display_name="DeepSeek",
    aliases=frozenset({"deepseek", "deepseek_search", "ds"}),
    supported_actions=frozenset({"search", "batch_search", "extract"}),
    uses_mcp=False,
    rest_client_factory=_build_deepseek_client,
    transient_reasons=frozenset(
        {
            "deepseek_network_unavailable",
            "deepseek_rate_limited",
            "deepseek_http_error",
            "deepseek_upstream_error",
            "deepseek_timeout",
            "deepseek_site_filter_conflict",
            "deepseek_site_filter_invalid",
            "deepseek_site_filter_too_long",
        }
    ),
)


def normalize_requested_provider(raw: Any) -> str:
    """Use the same identity for configured names, registrations and aliases."""

    return str(raw if raw is not None else "").strip().lower().replace("-", "_")


_REGISTRY: dict[str, SearchProviderDescriptor] = {}
_REGISTRY_LOCK = RLock()


def register_provider(descriptor: SearchProviderDescriptor) -> None:
    """Register one provider for this process.

    IDs and aliases share configuration normalization. A collision rejects the
    whole registration; replacing a provider requires unregistering it first.
    Existing selections retain their descriptor and client factory.
    """

    if not isinstance(descriptor, SearchProviderDescriptor):
        raise TypeError("search_provider_descriptor_required")
    provider_id = normalize_requested_provider(descriptor.provider_id)
    if not provider_id or provider_id == AUTO:
        raise ValueError("search_provider_id_invalid")
    aliases = frozenset(normalize_requested_provider(alias) for alias in descriptor.aliases)
    if "" in aliases or AUTO in aliases:
        raise ValueError("search_provider_alias_invalid")
    normalized = replace(descriptor, provider_id=provider_id, aliases=aliases)
    keys = {provider_id, *aliases}
    with _REGISTRY_LOCK:
        if any(key in _REGISTRY for key in keys):
            raise ValueError("search_provider_registration_conflict")
        _REGISTRY.update({key: normalized for key in keys})


def unregister_provider(provider_id: str) -> None:
    """Remove a provider and its aliases; used by tests to restore the process."""

    with _REGISTRY_LOCK:
        target = _REGISTRY.get(normalize_requested_provider(provider_id))
        if target is None:
            return
        for key in [key for key, value in _REGISTRY.items() if value is target]:
            _REGISTRY.pop(key)


def get_provider_descriptor(provider_id: str) -> SearchProviderDescriptor | None:
    with _REGISTRY_LOCK:
        return _REGISTRY.get(normalize_requested_provider(provider_id))


def known_provider_ids() -> tuple[str, ...]:
    with _REGISTRY_LOCK:
        return tuple(sorted({descriptor.provider_id for descriptor in _REGISTRY.values()}))


register_provider(ANYSEARCH_DESCRIPTOR)
register_provider(DEEPSEEK_DESCRIPTOR)


def deepseek_search_api_key() -> str:
    """Return the key used for Search/Fetch, or an empty string.

    A key is only reused together with the base URL it belongs to: the URL that
    authorises reuse must be the same configuration pair as the key. Text and
    chat may point at different backends, so they are checked as separate pairs
    and never mixed.
    """

    dedicated = str(getattr(config, "DEEPSEEK_SEARCH_API_KEY", "") or "").strip()
    if dedicated:
        return dedicated
    for key_attribute, url_attribute in (
        ("CHAT_API_KEY", "CHAT_BASE_URL"),
        ("TEXT_API_KEY", "TEXT_BASE_URL"),
    ):
        if not _url_targets_deepseek(getattr(config, url_attribute, "")):
            continue
        key = str(getattr(config, key_attribute, "") or "").strip()
        if key:
            return key
    return ""


class WebSearchProviderError(RuntimeError):
    """A configuration or availability failure that must stay visible."""

    def __init__(self, reason: str, *, requested: str = "") -> None:
        super().__init__(str(reason or PROVIDER_UNAVAILABLE_REASON))
        self.reason = str(reason or PROVIDER_UNAVAILABLE_REASON)[:120]
        self.requested = str(requested or "")[:80]


@dataclass(frozen=True)
class WebSearchProviderSelection:
    """One resolution of the configured provider, shared by every consumer."""

    provider_id: str
    requested: str = ""
    reason: str = ""
    descriptor: SearchProviderDescriptor | None = None

    @property
    def ok(self) -> bool:
        return bool(self.provider_id) and not self.reason

    @property
    def display_name(self) -> str:
        if self.descriptor is not None:
            return self.descriptor.display_name
        requested = self.requested
        return requested[:40] if requested and requested != AUTO else "联网搜索"

    def build_rest_client(self, *, timeout_seconds: float = 20.0) -> Any:
        """Construct from this captured choice, even if the registry changes."""

        factory = self.descriptor.rest_client_factory if self.descriptor is not None else None
        if not self.ok or factory is None:
            raise WebSearchProviderError(
                self.reason or PROVIDER_UNAVAILABLE_REASON, requested=self.requested
            )
        return factory(timeout_seconds)


def resolve_web_search_provider_selection(*, configured: str | None = None) -> WebSearchProviderSelection:
    """Resolve the configured provider without inventing a substitute."""

    if configured is None:
        configured = getattr(config, "WEB_SEARCH_PROVIDER", AUTO)
    requested = normalize_requested_provider(configured) or AUTO
    if requested == AUTO:
        # Existing behaviour: only a dedicated Search key moves auto to DeepSeek.
        chosen = DEEPSEEK if str(getattr(config, "DEEPSEEK_SEARCH_API_KEY", "") or "").strip() else ANYSEARCH
        descriptor = get_provider_descriptor(chosen)
        if descriptor is None:
            return WebSearchProviderSelection("", requested, PROVIDER_UNAVAILABLE_REASON)
        return WebSearchProviderSelection(descriptor.provider_id, requested, "", descriptor)
    descriptor = get_provider_descriptor(requested)
    if descriptor is None:
        return WebSearchProviderSelection("", requested, PROVIDER_UNKNOWN_REASON)
    return WebSearchProviderSelection(descriptor.provider_id, requested, "", descriptor)


def resolve_web_search_provider(*, configured: str | None = None) -> str:
    """Resolve to a concrete provider ID, or raise a structured reason."""

    selection = resolve_web_search_provider_selection(configured=configured)
    if not selection.ok:
        raise WebSearchProviderError(selection.reason, requested=selection.requested)
    return selection.provider_id


def build_search_rest_client(*, provider: str, timeout_seconds: float = 20.0) -> Any:
    """Build exactly the requested provider's client, or refuse."""

    return resolve_web_search_provider_selection(configured=provider).build_rest_client(
        timeout_seconds=timeout_seconds
    )


def _url_targets_deepseek(raw: Any) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    try:
        host = (urlparse(text).hostname or "").lower()
    except ValueError:
        return False
    return host == "api.deepseek.com" or host.endswith(".api.deepseek.com")


__all__ = [
    "ANYSEARCH",
    "ANYSEARCH_DESCRIPTOR",
    "AUTO",
    "DEEPSEEK",
    "DEEPSEEK_DESCRIPTOR",
    "PROVIDER_UNAVAILABLE_REASON",
    "PROVIDER_UNKNOWN_REASON",
    "SearchProviderDescriptor",
    "WebSearchProviderError",
    "WebSearchProviderSelection",
    "build_search_rest_client",
    "deepseek_search_api_key",
    "get_provider_descriptor",
    "known_provider_ids",
    "normalize_requested_provider",
    "register_provider",
    "resolve_web_search_provider",
    "resolve_web_search_provider_selection",
    "SearchRestError",
    "unregister_provider",
]
