"""Provider-neutral contract for the REST client behind the web search tool.

The search runtime talks to exactly one REST client at a time. A concrete
provider (AnySearch, DeepSeek) owns its endpoint, request mapping and result
shape; the runtime only needs a `label`, an `endpoint` for readiness caching,
`call(action=..., arguments=...)`, the redactable key and one structured error
type. Keeping the error type here lets every provider failure be classified the
same way instead of falling into an `except Exception` bucket.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class SearchRestError(RuntimeError):
    """Structured failure that is safe to project into tool state."""

    def __init__(self, reason: str, *, retryable: bool) -> None:
        super().__init__(str(reason or "search_rest_failed"))
        self.reason = str(reason or "search_rest_failed")[:120]
        self.retryable = bool(retryable)


class SearchRestClient(Protocol):
    """Duck-typed surface the search runtime depends on."""

    label: str
    endpoint: str

    def call(self, *, action: str, arguments: Mapping[str, Any]) -> dict[str, Any]: ...

    def api_key(self) -> str: ...


__all__ = ["SearchRestClient", "SearchRestError"]
