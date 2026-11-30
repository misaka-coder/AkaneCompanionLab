"""Compose one observation service and own its lifecycle and runtime state."""
from __future__ import annotations
import threading
import time
from pathlib import Path
from typing import Any, Callable
import config
from charpack_core.resource_manifest import ResourceManifest
from companion_v01.configuration.runtime import BotSettingsView
from ..store import MemoryStore
from .contracts import VisionTarget
from .client import VisionClientMixin
from .context import VisionContextMixin
from .instructions import VisionInstructionsMixin
from .observations import VisionObservationsMixin
from .scheduling import VisionSchedulingMixin
from .targets import VisionTargetsMixin

class VisionObservationService(
    VisionContextMixin,
    VisionSchedulingMixin,
    VisionTargetsMixin,
    VisionObservationsMixin,
    VisionClientMixin,
    VisionInstructionsMixin,
):
    """Keep the existing client, lock and job sets on this single instance."""

    def __init__(
        self,
        base_dir: Path,
        *,
        store: MemoryStore,
        resource_manifest: ResourceManifest | None = None,
        analyze_image_fn: Callable[[VisionTarget], dict[str, Any]] | None = None,
        on_observation_ready: Callable[[VisionTarget, dict[str, Any]], None] | None = None,
        settings: BotSettingsView | None = None,
        config_module: Any = config,
    ) -> None:
        self._config_module = config_module
        self.settings = settings or BotSettingsView.from_config(config_module)
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.resource_manifest = resource_manifest
        self._lock = threading.RLock()
        self._jobs_in_flight: set[str] = set()
        self._threads: set[threading.Thread] = set()
        self._closing = threading.Event()
        self._analyze_image_fn = analyze_image_fn or self._analyze_with_remote_model
        self._on_observation_ready = on_observation_ready
        self._client = self._build_client()

    def close(self, *, timeout: float = 10.0) -> bool:
        self._closing.set()
        deadline = time.time() + max(0.1, float(timeout))
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.time()))
        with self._lock:
            return not any(thread.is_alive() for thread in self._threads)

    def reload_client(self, *, settings: BotSettingsView | None = None) -> dict[str, Any]:
        self.settings = settings or BotSettingsView.from_config(self._config_module)
        client = self._build_client()
        with self._lock:
            self._client = client
        return {
            "status": "reloaded" if client is not None else "not_configured",
            "model": self.settings.vision_model_name,
        }
