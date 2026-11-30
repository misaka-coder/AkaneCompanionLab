"""Lifecycle host for explicitly allowlisted, trusted in-process plugins."""

from __future__ import annotations

from typing import Any, Callable, Iterable

from .activation import PluginActivationMixin
from .artifacts import PluginResultMixin
from .background import PluginBackgroundMixin
from .bindings import PluginBindingMixin
from .cleanup import PluginCleanupMixin
from .consumer import PluginConsumerMixin
from .initialization import initialize_host
from .invocation import PluginInvocationMixin
from .lifecycle import PluginLifecycleMixin
from .loading import (
    _installed_plugin_entry_points,
)
from .snapshots import PluginSnapshotMixin

from companion_v01.instances.profiles import PluginSelection
from ..contributions.policy import PluginContributionPolicy
from ..contributions.events import DEFAULT_EVENT_HANDLER_TIMEOUT_SECONDS
from ..contributions.hooks import DEFAULT_HOOK_HANDLER_TIMEOUT_SECONDS


class PluginHost(
    PluginActivationMixin,
    PluginLifecycleMixin,
    PluginBackgroundMixin,
    PluginCleanupMixin,
    PluginSnapshotMixin,
    PluginBindingMixin,
    PluginInvocationMixin,
    PluginConsumerMixin,
    PluginResultMixin,
):
    """Own plugin discovery, generation-scoped registration, and shutdown.

    Each running generation uses one immutable selection snapshot.  The
    extension-management service may replace that snapshot only by draining the
    current generation and starting a new one through :meth:`reconfigure`.
    Discovery, artifact audit, imports, factories, registration, health checks,
    and capability enumeration happen exclusively during lifecycle startup.
    """

    def __init__(
        self,
        selections: tuple[PluginSelection, ...],
        *,
        contribution_policy: PluginContributionPolicy,
        entry_points_provider: Callable[[], Iterable[Any]] | None = None,
        activation_timeout_seconds: float = 5.0,
        invoke_timeout_seconds: float | None = None,
        managed_artifact_timeout_seconds: float = 0.0,
        close_timeout_seconds: float = 2.0,
        event_handler_timeout_seconds: float = DEFAULT_EVENT_HANDLER_TIMEOUT_SECONDS,
        hook_handler_timeout_seconds: float = DEFAULT_HOOK_HANDLER_TIMEOUT_SECONDS,
    ) -> None:
        initialize_host(
            self, selections, contribution_policy=contribution_policy,
            entry_points_provider=entry_points_provider,
            activation_timeout_seconds=activation_timeout_seconds,
            invoke_timeout_seconds=invoke_timeout_seconds,
            managed_artifact_timeout_seconds=managed_artifact_timeout_seconds,
            close_timeout_seconds=close_timeout_seconds,
            event_handler_timeout_seconds=event_handler_timeout_seconds,
            hook_handler_timeout_seconds=hook_handler_timeout_seconds,
            default_entry_points_provider=_installed_plugin_entry_points,
        )


__all__ = ["PluginHost"]
