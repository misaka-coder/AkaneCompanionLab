"""MCP registration and lifecycle operations over the existing capability stores."""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Mapping

from capcore_adapter_mcp import McpClientError

from companion_v01.capabilities.configuration.definitions import APPROVAL_MODE_DISABLED
from companion_v01.capabilities.configuration.approval_policy import approval_mode_for_capability
from companion_v01.capabilities.configuration.mcp import (
    clear_mcp_server_profile_override,
    get_mcp_server_runtime_config,
    list_mcp_server_configs,
    migrate_legacy_profile_mcp_servers,
    remove_mcp_server_config,
    resolve_mcp_server_runtime_config,
    save_mcp_server_config,
    save_mcp_server_discovery,
    save_mcp_server_profile_enabled,
)
from companion_v01.capabilities.configuration.storage import load_capability_config
from companion_v01.capabilities.configuration.mcp_validation import (
    normalize_mcp_server_config_payload,
    normalize_mcp_tool_discovery_payload,
)
from companion_v01.mcp.contracts import _catalog_config_fingerprints, _catalog_fingerprint, _config_fingerprint
from companion_v01.mcp.diagnostics import build_mcp_failure_diagnostic, mcp_failure_reason
from companion_v01.mcp.runtime import McpHostManager


class McpManagementService:
    """Host-owned config and lifecycle orchestration with last-good replacement."""

    def __init__(self, *, base_dir: Any, manager: McpHostManager) -> None:
        self.base_dir = base_dir
        self.manager = manager
        self._locks_guard = threading.RLock()
        self._server_locks: dict[tuple[str, str], threading.RLock] = {}
        self.manager.catalog_sink = self._persist_invocation_catalog
        try:
            self.migration_status = migrate_legacy_profile_mcp_servers(base_dir=self.base_dir)
        except Exception:
            self.migration_status = {
                "ok": False,
                "status": "migration_failed",
                "reason": "legacy_mcp_registry_migration_failed",
            }

    def _server_lock(self, profile_user_id: str, server_id: str) -> threading.RLock:
        key = (str(profile_user_id), str(server_id))
        with self._locks_guard:
            return self._server_locks.setdefault(key, threading.RLock())

    def _persist_invocation_catalog(self, profile_user_id, server_id, config, tools, revision):
        with self._server_lock("__host__", server_id):
            current = get_mcp_server_runtime_config(
                base_dir=self.base_dir, profile_user_id=profile_user_id, server_id=server_id
            )
            if (
                not current
                or not current.get("enabled")
                or _config_fingerprint(current) != _config_fingerprint(config)
                or self.manager.contract_revision(profile_user_id=profile_user_id, server_id=server_id) != revision
                or _catalog_fingerprint(current.get("tools") or [])
                not in _catalog_config_fingerprints(server_id, config.get("tools") or [], tools)
            ):
                return
            normalized = normalize_mcp_tool_discovery_payload(server_id, {"tools": list(tools)})
            previous = {str(tool.get("name") or ""): tool for tool in current.get("tools") or []}
            merged = [
                {
                    **tool,
                    **{
                        key: previous.get(tool["name"], {})[key]
                        for key in ("risk", "confirm", "effects", "modelVisible", "promptExposed")
                        if key in previous.get(tool["name"], {})
                    },
                }
                for tool in normalized.get("tools") or []
            ]
            if normalized.get("ok") and merged != list(current.get("tools") or []):
                result = save_mcp_server_discovery(
                    base_dir=self.base_dir,
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    payload={"tools": merged},
                )
                if not result.get("ok"):
                    raise McpClientError("mcp_catalog_persist_failed")

    def list(self, *, profile_user_id: str) -> dict[str, Any]:
        payload = list_mcp_server_configs(base_dir=self.base_dir, profile_user_id=profile_user_id)
        payload["registryMigration"] = dict(self.migration_status)
        for server in payload.get("mcpServers") or []:
            if not isinstance(server, dict):
                continue
            runtime = self.manager.status(
                profile_user_id=profile_user_id,
                server_id=str(server.get("serverId") or ""),
            )
            server["runtimeStatus"] = runtime.get("status")
            server["runtimeReason"] = runtime.get("reason")
        return payload

    def prompt_catalog(self, *, profile_user_id: str) -> str:
        config = load_capability_config(base_dir=self.base_dir, profile_user_id=profile_user_id)
        if approval_mode_for_capability(config.get("approvalPolicy"), "mcp.family") == APPROVAL_MODE_DISABLED:
            return ""
        payload = list_mcp_server_configs(base_dir=self.base_dir, profile_user_id=profile_user_id)
        rows: list[tuple[str, str, str, int]] = []
        for server in payload.get("mcpServers") or []:
            if not isinstance(server, Mapping) or not bool(server.get("enabled")):
                continue
            if str(server.get("status") or "") != "ready":
                continue
            server_id = str(server.get("serverId") or "").strip()
            name = str(server.get("name") or server_id).strip()
            tool_count = int(server.get("toolCount") or 0)
            description = str(server.get("catalogDescription") or "").strip()
            if not description:
                description = f"{name} 提供的外部能力，共 {tool_count} 个工具"
            rows.append((server_id, name, description, tool_count))
        if not rows:
            return ""
        stable = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
        revision = hashlib.sha256(stable.encode("utf-8")).hexdigest()[:12]
        lines = [
            f"【可按需加载的 MCP｜目录 {revision}】",
            "MCP 工具默认不占用本轮 schema。可见历史已明确给出准确 server_id、tool_name 和参数契约时，"
            "可用 invoke_mcp 直接复用；否则调用 load_mcp 查看完整工具定义，可一次加载多个。"
            "调用只使用已注册连接及其现有权限；load_mcp 展开的 schema 仅在当前任务回合有效。",
        ]
        lines.extend(f"- {server_id}：{description}" for server_id, _name, description, _count in rows)
        return "\n".join(lines)

    def configure(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        with self._server_lock("__host__", server_id):
            return self._configure_locked(
                profile_user_id=profile_user_id,
                server_id=server_id,
                payload=payload,
            )

    def _configure_locked(
        self,
        *,
        profile_user_id: str,
        server_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        normalized = normalize_mcp_server_config_payload(server_id, payload)
        if not normalized.get("ok"):
            return dict(normalized)
        old = get_mcp_server_runtime_config(
            base_dir=self.base_dir,
            profile_user_id=profile_user_id,
            server_id=server_id,
        )
        candidate = {**normalized, "serverId": server_id}
        tools: list[Mapping[str, Any]] | None = None
        if bool(candidate.get("enabled")):
            try:
                discovery = self.manager.discover(
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    server_config=candidate,
                )
                tools = list(discovery.get("tools") or [])
            except Exception as exc:
                diagnostic = build_mcp_failure_diagnostic(exc, stage="initialize_and_list_tools")
                return {
                    "ok": False,
                    "status": "error",
                    "serverId": server_id,
                    "reason": mcp_failure_reason(exc, fallback="mcp_start_failed"),
                    "diagnostic": diagnostic,
                    "recommendedAction": diagnostic["recommendedAction"],
                    "lastGoodPreserved": bool(old),
                }
        saved = save_mcp_server_config(
            base_dir=self.base_dir,
            profile_user_id=profile_user_id,
            server_id=server_id,
            payload=normalized,
            discovered_tools=tools,
        )
        if not saved.get("ok"):
            if tools is not None:
                self.manager.stop_server(
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    server_config=candidate,
                    mark_status=False,
                )
                self.manager._mark(
                    profile_user_id,
                    server_id,
                    status="ready" if old else "error",
                    reason="" if old else "mcp_config_save_failed",
                )
            return saved
        clear_mcp_server_profile_override(
            base_dir=self.base_dir,
            profile_user_id=profile_user_id,
            server_id=server_id,
        )
        if old and _config_fingerprint(old) != _config_fingerprint(candidate):
            self.manager.stop_server(
                profile_user_id=profile_user_id,
                server_id=server_id,
                server_config=old,
                disabled=not bool(candidate.get("enabled")),
                mark_status=False,
            )
        elif not bool(candidate.get("enabled")):
            self.manager.stop_server(
                profile_user_id=profile_user_id,
                server_id=server_id,
                server_config=old or candidate,
                disabled=True,
            )
        saved["status"] = "ready" if bool(candidate.get("enabled")) else "disabled"
        saved["toolCount"] = (
            len(tools or []) if tools is not None else int(saved.get("mcpServer", {}).get("toolCount") or 0)
        )
        saved["lastGoodPreserved"] = False
        return saved

    def discover(self, *, profile_user_id: str, server_id: str) -> dict[str, Any]:
        with self._server_lock("__host__", server_id):
            resolved = resolve_mcp_server_runtime_config(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
            )
            if resolved.warning:
                return {"ok": False, **resolved.warning}
            config = resolved.config
            if not config:
                return {
                    "ok": False,
                    "status": "not_found",
                    "serverId": server_id,
                    "reason": "mcp_server_config_missing",
                }
            if not config.get("enabled"):
                return {
                    "ok": False,
                    "status": "disabled",
                    "serverId": server_id,
                    "reason": "mcp_server_disabled",
                }
            try:
                discovery = self.manager.discover(
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    server_config=config,
                )
            except Exception as exc:
                diagnostic = build_mcp_failure_diagnostic(exc, stage="list_tools")
                return {
                    "ok": False,
                    "status": "error",
                    "serverId": server_id,
                    "reason": mcp_failure_reason(exc, fallback="mcp_tools_list_failed"),
                    "diagnostic": diagnostic,
                    "recommendedAction": diagnostic["recommendedAction"],
                }
            saved = save_mcp_server_discovery(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
                payload=discovery,
            )
            if saved.get("ok"):
                saved["status"] = "ready"
            return saved

    def set_enabled(self, *, profile_user_id: str, server_id: str, enabled: bool) -> dict[str, Any]:
        with self._server_lock(profile_user_id, server_id):
            resolved = resolve_mcp_server_runtime_config(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
            )
            if resolved.warning:
                return {"ok": False, **resolved.warning}
            config = resolved.config
            if not config:
                return {
                    "ok": False,
                    "status": "not_found",
                    "serverId": server_id,
                    "reason": "mcp_server_config_missing",
                }
            result = save_mcp_server_profile_enabled(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
                enabled=enabled,
            )
            if result.get("ok") and not enabled:
                self.manager.stop_server(
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    server_config=config,
                    disabled=True,
                )
            return result

    def restart(self, *, profile_user_id: str, server_id: str) -> dict[str, Any]:
        with self._server_lock(profile_user_id, server_id):
            resolved = resolve_mcp_server_runtime_config(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
            )
            if resolved.warning:
                return {"ok": False, **resolved.warning}
            config = resolved.config
            if not config:
                return {
                    "ok": False,
                    "status": "not_found",
                    "serverId": server_id,
                    "reason": "mcp_server_config_missing",
                }
            if not config.get("enabled"):
                return {"ok": False, "status": "disabled", "serverId": server_id, "reason": "mcp_server_disabled"}
            self.manager.stop_server(
                profile_user_id=profile_user_id,
                server_id=server_id,
                server_config=config,
            )
            return self.discover(profile_user_id=profile_user_id, server_id=server_id)

    def remove(self, *, profile_user_id: str, server_id: str) -> dict[str, Any]:
        with self._server_lock("__host__", server_id):
            config = get_mcp_server_runtime_config(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
            )
            removed = remove_mcp_server_config(
                base_dir=self.base_dir,
                profile_user_id=profile_user_id,
                server_id=server_id,
            )
            if removed.get("ok") and config:
                self.manager.stop_server(
                    profile_user_id=profile_user_id,
                    server_id=server_id,
                    server_config=config,
                    disabled=True,
                )
            return removed
