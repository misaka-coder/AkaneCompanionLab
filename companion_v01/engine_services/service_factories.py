"""Host wiring for media, approval, skill, execution and project services."""

from __future__ import annotations

import logging
from typing import Any

import config

from companion_v01.capabilities.adapters.media import LocalMediaExecutorClient
from companion_v01.voice.asr.local import LocalTranscriptionService

logger = logging.getLogger("akane.engine")


class ServiceFactoryMixin:
    """Existing media, approval, skill, execution and project service factories."""

    def _create_local_media_executor(self) -> LocalMediaExecutorClient | None:
        base_url = str(getattr(config, "LOCAL_MEDIA_EXECUTOR_BASE_URL", "") or "").strip()
        if not base_url:
            return None
        try:
            return LocalMediaExecutorClient(
                base_url=base_url,
                timeout_seconds=float(getattr(config, "LOCAL_MEDIA_EXECUTOR_TIMEOUT_SECONDS", 1800.0) or 1800.0),
            )
        except ValueError as exc:
            logger.warning("local media executor disabled: %s", exc)
            return None

    def _get_local_transcription_service(self) -> LocalTranscriptionService:
        service = getattr(self, "local_transcription_service", None)
        if service is None:
            service = LocalTranscriptionService()
            self.local_transcription_service = service
        return service

    def _get_local_media_executor(self) -> LocalMediaExecutorClient | None:
        if hasattr(self, "local_media_executor"):
            return getattr(self, "local_media_executor", None)
        service = self._create_local_media_executor()
        self.local_media_executor = service
        return service

    def _get_approval_store(self) -> Any:
        store = getattr(self, "approval_store", None)
        if store is not None:
            return store
        from companion_v01.capabilities.authorization.requests import CapabilityApprovalStore

        store = CapabilityApprovalStore()
        self.approval_store = store
        return store

    def _get_skill_registry(self) -> Any:
        registry = getattr(self, "skill_registry", None)
        if registry is not None:
            return registry
        from companion_v01.skills.registry import SkillRegistry
        from companion_v01.skills.roots import resolve_skill_roots

        bundled_root, managed_root, execution_workspace = resolve_skill_roots(config)
        registry = SkillRegistry(
            bundled_root=bundled_root,
            managed_root=managed_root,
            execution_workspace_root=execution_workspace,
            contributed_roots_provider=getattr(self, "plugin_skill_roots_provider", None),
        )
        self.skill_registry = registry
        return registry

    def _build_execution_provider(self) -> Any | None:
        """Host-bound execution provider, or None when execution is disabled.

        Driven by the host config surface (``EXECUTION_ENABLED`` + paths), which
        is frozen at startup — the model can never select a provider. None keeps
        the exec tools out of the schema entirely; a configured-but-unavailable
        provider degrades to a structured ``capability_unavailable`` result and
        a ``capability_status()`` unavailable disclosure instead.
        """
        provider = getattr(self, "execution_provider", None)
        if provider is not None:
            return provider
        if not bool(getattr(config, "EXECUTION_ENABLED", False)):
            return None
        try:
            from pathlib import Path

            from companion_v01.execution.local.executor import TrustedLocalExecutor

            data_root = Path(getattr(config, "DATA_ROOT", "users_data"))
            state_dir = Path(getattr(config, "STATE_DIR", "users_data"))
            configured_workspace = str(getattr(config, "EXECUTION_WORKSPACE_ROOT", "") or "").strip()
            if configured_workspace:
                workspace_root = Path(configured_workspace)
            else:
                # Default workspace inside the Akane data root. Auto-created only
                # in this host-owned default; an explicitly configured path is
                # never created here so a misspelled host setting fails closed
                # as workspace_missing instead of appearing silently elsewhere.
                workspace_root = data_root / "execution_workspace"
                try:
                    workspace_root.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            run_log_dir = Path(getattr(config, "EXECUTION_RUN_LOG_DIR", "") or (state_dir / "execution_runlogs"))
            allowed_raw = str(getattr(config, "EXECUTION_ALLOWED_ENV_NAMES", "") or "").strip()
            allowed_names = [name.strip() for name in allowed_raw.split(",") if name.strip()] or None
            credential_raw = str(getattr(config, "EXECUTION_CREDENTIAL_ENV_NAMES", "") or "").strip()
            credential_names = [name.strip() for name in credential_raw.split(",") if name.strip()]
            proxy_url = str(getattr(config, "EXECUTION_PROXY_URL", "") or "").strip()
            mounts = self._get_skill_registry().mount_paths()
            sdk_root = Path(getattr(config, "BASE_DIR", Path(__file__).resolve().parents[2])) / "examples" / "plugins"
            if sdk_root.is_dir():
                # Stable entry to the release's public plugin examples.  It is
                # intentionally not advertised by the generic coding prompt;
                # the plugin-development Skill will disclose it when relevant.
                mounts["akane-sdk"] = sdk_root
            provider = TrustedLocalExecutor(
                workspace_root=workspace_root,
                run_log_dir=run_log_dir,
                allowed_env_names=allowed_names,
                credential_env_names=credential_names,
                proxy_url=proxy_url,
                mounts=mounts,
            )
        except Exception as exc:
            logger.warning("execution provider disabled: %s", exc)
            return None
        self.execution_provider = provider
        return provider

    def _get_project_workspace_service(self) -> Any | None:
        service = getattr(self, "project_workspace_service", None)
        if service is not None:
            return service
        provider = self._build_execution_provider()
        workspace_root = getattr(provider, "workspace_root", None) if provider is not None else None
        if workspace_root is None:
            return None
        try:
            from ..project_workspaces.service import ProjectWorkspaceService

            service = ProjectWorkspaceService(
                store=self.store,
                execution_workspace_root=workspace_root,
                protected_roots=(
                    self.runtime_layout.data_root,
                    self.runtime_layout.users_data_dir,
                    self.runtime_layout.state_dir,
                    self.runtime_layout.logs_dir,
                    self.runtime_layout.cache_dir,
                    self.runtime_layout.run_dir,
                )
                if getattr(self, "runtime_layout", None) is not None
                else (),
            )
        except Exception as exc:
            logger.warning("project workspace service disabled: %s", type(exc).__name__)
            return None
        self.project_workspace_service = service
        return service
