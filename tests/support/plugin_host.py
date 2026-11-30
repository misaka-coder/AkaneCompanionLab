"""Shared plugin host fixtures; resources are created only by explicit calls."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable
from capcore import CapabilityDescriptor, CapabilityIOSlot, CapabilityResult, HealthStatus, InvocationContext
from akane_plugin import AKANE_PLUGIN_API_VERSION, PluginManifest
from companion_v01.instances.profiles import PluginSelection
from companion_v01.plugins.contributions.policy import M65CDiagnosticContributionPolicy
from companion_v01.plugins.host.runtime import PluginHost


PLUGIN_ID = "akane.test.diagnostic"


CAPABILITY_ID = f"{PLUGIN_ID}.ping.v1"


class FakeDistribution:
    def __init__(self, *, version: str = "0.1.0", direct_url: str | None = None) -> None:
        self.version = version
        self.metadata = {"Name": "akane-diagnostic-plugin"}
        self._direct_url = direct_url

    def read_text(self, filename: str) -> str | None:
        return self._direct_url if filename == "direct_url.json" else None


class FakeEntryPoint:
    def __init__(
        self,
        name: str,
        factory: Callable[..., Any],
        *,
        distribution: Any | None = None,
    ) -> None:
        self.name = name
        self.dist = distribution if distribution is not None else FakeDistribution()
        self._factory = factory
        self.load_count = 0

    def load(self) -> Callable[..., Any]:
        self.load_count += 1
        return self._factory


class FakeAdapter:
    provider_id = "provider.test.diagnostic"

    def __init__(
        self,
        *descriptors: CapabilityDescriptor,
        result: CapabilityResult | None = None,
        close_order: list[str] | None = None,
        close_name: str = "adapter",
        close_fails: bool = False,
        invoke_gate: asyncio.Event | None = None,
    ) -> None:
        self.descriptors = tuple(descriptors or (_descriptor(),))
        self.result = result or CapabilityResult(
            is_error=False,
            status="ok",
            content={
                "plugin_id": PLUGIN_ID,
                "diagnostic": "ready",
                "plugin_api_version": AKANE_PLUGIN_API_VERSION,
            },
        )
        self.close_order = close_order
        self.close_name = close_name
        self.close_fails = close_fails
        self.invoke_gate = invoke_gate
        self.close_count = 0
        self.invoke_count = 0
        self.invocation_contexts: list[InvocationContext] = []

    async def health(self) -> HealthStatus:
        return HealthStatus(ok=True, status="ready")

    async def list_capabilities(self) -> tuple[CapabilityDescriptor, ...]:
        return self.descriptors

    async def invoke(self, capability_id: str, args: dict[str, Any], ctx: Any) -> CapabilityResult:
        self.invoke_count += 1
        self.invocation_contexts.append(ctx)
        if self.invoke_gate is not None:
            await self.invoke_gate.wait()
        return self.result

    async def aclose(self) -> None:
        self.close_count += 1
        if self.close_order is not None:
            self.close_order.append(self.close_name)
        if self.close_fails:
            raise RuntimeError("must not escape")


@dataclass
class FakePlugin:
    adapters: tuple[FakeAdapter, ...]
    manifest: PluginManifest = PluginManifest(
        plugin_id=PLUGIN_ID,
        plugin_version="0.1.0",
        plugin_api_version=AKANE_PLUGIN_API_VERSION,
        permissions=("diagnostics.invoke",),
    )
    fail_after_register: bool = False

    def register(self, registrar: Any) -> None:
        for adapter in self.adapters:
            registrar.add_capability_adapter(adapter)
        if self.fail_after_register:
            raise RuntimeError("private activation detail")


def _descriptor(
    capability_id: str = CAPABILITY_ID,
    *,
    inputs: tuple[CapabilityIOSlot, ...] = (),
    visible_in: tuple[str, ...] = ("diagnostics",),
    prompt_exposed: bool = False,
    risk: str = "low",
    confirm: str = "never",
    effects: tuple[str, ...] = (),
) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        id=capability_id,
        display_name="Diagnostic Ping",
        short_hint="Return a side-effect-free diagnostic result.",
        visible_in=visible_in,
        prompt_exposed=prompt_exposed,
        risk=risk,  # type: ignore[arg-type]
        confirm=confirm,  # type: ignore[arg-type]
        effects=effects,
        trigger=None,
        inputs=inputs,
        outputs=(),
        raw={},
    )


def _entry_point_for(plugin: FakePlugin, *, distribution: Any | None = None) -> FakeEntryPoint:
    def factory() -> FakePlugin:
        return plugin

    return FakeEntryPoint(PLUGIN_ID, factory, distribution=distribution)


def _host(
    selections: tuple[PluginSelection, ...],
    **kwargs: Any,
) -> PluginHost:
    return PluginHost(
        selections,
        contribution_policy=M65CDiagnosticContributionPolicy(),
        **kwargs,
    )
