"""Shared plugin engine fixtures; resources are created only by explicit calls."""
from __future__ import annotations

from typing import Any
from capcore import CapabilityDescriptor, CapabilityIOSlot, CapabilityResult, HealthStatus, InvocationContext
from akane_plugin import AKANE_PLUGIN_API_VERSION, CAPABILITY_PROMPT_INVOKE_PERMISSION, NETWORK_READ_PERMISSION, PluginManifest
from companion_v01.engine import AkaneMemoryEngine
from companion_v01.tools.exposure.registry import CapabilityRegistry
from companion_v01.tools.exposure.resolution import resolve_capability_selection, resolve_tool_handlers
from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge


PLUGIN_ID = "akane.test.read"


CAPABILITY_ID = f"{PLUGIN_ID}.lookup.v1"


class FakeDistribution:
    version = "0.1.0"
    metadata = {"Name": "akane-test-read-plugin"}

    def read_text(self, filename: str) -> str | None:
        del filename
        return None


class FakeEntryPoint:
    name = PLUGIN_ID
    dist = FakeDistribution()

    def __init__(self, factory: Any) -> None:
        self._factory = factory

    def load(self) -> Any:
        return self._factory


class RecordingAdapter:
    provider_id = "provider.akane.test.read"

    def __init__(self) -> None:
        self.contexts: list[InvocationContext] = []
        self.close_count = 0
        self.result: CapabilityResult | None = None

    async def health(self) -> HealthStatus:
        return HealthStatus(ok=True, status="ready")

    async def list_capabilities(self) -> tuple[CapabilityDescriptor, ...]:
        return (
            CapabilityDescriptor(
                id=CAPABILITY_ID,
                display_name="Public Lookup",
                short_hint="Read one public value from an installed plugin.",
                visible_in=("base", "web", "desktop", "qq"),
                prompt_exposed=True,
                risk="low",
                confirm="never",
                effects=("network",),
                trigger=None,
                inputs=(
                    CapabilityIOSlot(
                        name="query",
                        kind="string",
                        required=True,
                        max_bytes=80,
                        raw={"description": "Public lookup query", "minLength": 1, "maxLength": 80},
                    ),
                ),
                outputs=(),
                raw={"contract": "test.read.v1"},
            ),
        )

    async def invoke(
        self,
        capability_id: str,
        args: dict[str, Any],
        ctx: InvocationContext,
    ) -> CapabilityResult:
        self.contexts.append(ctx)
        return self.result or CapabilityResult(
            is_error=False,
            status="ok",
            content={"capability": capability_id, "query": args["query"], "source": "public"},
        )

    async def aclose(self) -> None:
        self.close_count += 1


class ReadPlugin:
    manifest = PluginManifest(
        plugin_id=PLUGIN_ID,
        plugin_version="0.1.0",
        plugin_api_version=AKANE_PLUGIN_API_VERSION,
        permissions=(CAPABILITY_PROMPT_INVOKE_PERMISSION, NETWORK_READ_PERMISSION),
    )

    def __init__(self, adapter: RecordingAdapter) -> None:
        self._adapter = adapter

    def register(self, registrar: Any) -> None:
        registrar.add_capability_adapter(self._adapter)


class EngineFacade:
    _build_execution_host_context = staticmethod(AkaneMemoryEngine._build_execution_host_context)
    _build_tool_prompt_context_sections = AkaneMemoryEngine._build_tool_prompt_context_sections
    _build_loadable_capability_catalog = AkaneMemoryEngine._build_loadable_capability_catalog
    _build_loadable_capability_catalog_projection = AkaneMemoryEngine._build_loadable_capability_catalog_projection

    def __init__(self, source: PluginCapabilityToolBridge) -> None:
        self.tool_handlers: dict[str, Any] = {}
        self.plugin_capability_source = source
        self.capability_registry = CapabilityRegistry()

    def _resolve_tool_handlers(self, **kwargs: Any) -> dict[str, Any]:
        return resolve_tool_handlers(self, **kwargs)

    def _resolve_capability_selection(self, **kwargs: Any) -> Any:
        return resolve_capability_selection(self, **kwargs)
