"""Explicit known-local-service socket probes, with the original timeouts."""

from __future__ import annotations

import socket
from typing import Any
from companion_v01.capabilities.configuration.approval_policy import apply_approval_policy_to_entry
from .definitions import KNOWN_LOCAL_SERVICE_PROBES, LOCAL_DISCOVERY_PATH, LocalServiceProbe, SCHEMA_VERSION
from .projection import _now_iso, _project_catalog_entry, _summarize_entries


def probe_known_local_services(*, timeout_seconds: float = 0.35) -> dict[str, Any]:
    services = [
        apply_approval_policy_to_entry(_probe_local_service(target, timeout_seconds=timeout_seconds), None)
        for target in KNOWN_LOCAL_SERVICE_PROBES
    ]
    return {
        "ok": True,
        "status": "checked",
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _now_iso(),
        "discoveryPath": LOCAL_DISCOVERY_PATH,
        "scope": "localhost-known-services",
        "autoEnable": False,
        "services": services,
        "summary": _summarize_entries(services),
    }


def _probe_local_service(target: LocalServiceProbe, *, timeout_seconds: float) -> dict[str, Any]:
    status = "unreachable"
    reason = "connection_failed"
    try:
        with socket.create_connection((target.host, target.port), timeout=max(0.05, float(timeout_seconds))):
            status = "ready"
            reason = ""
    except OSError as exc:
        reason = str(exc)[:120] or "connection_failed"

    entry = {
        "id": target.id,
        "kind": "provider",
        "type": target.type,
        "source": "external_executor",
        "adapter": target.adapter,
        "executionMode": "external",
        "name": target.name,
        "enabled": False,
        "status": status,
        "reason": reason,
        "risk": "medium",
        "requiresConfirmation": False,
        "usedBy": ["discovery"],
        "endpoint": target.endpoint,
        "discovered": status == "ready",
        "bindable": status == "ready",
    }
    return _project_catalog_entry(entry)
