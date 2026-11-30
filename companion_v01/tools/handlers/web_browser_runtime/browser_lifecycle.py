"""Browser availability, conversation runners and shutdown."""

from __future__ import annotations

from typing import Any, Mapping
from types import SimpleNamespace

from companion_v01.browser.managed.runner import ManagedBrowserPageRunner
from companion_v01.browser.managed.sessions import ManagedBrowserSessionManager
from companion_v01.capabilities.authorization.permissions import tool_identity_rejection

from ...contracts import ToolExecutionContext


_SHARED_PROFILE_OWNER_POLICY = SimpleNamespace(raw={"owner_only": True})


class BrowserLifecycleMixin:
    def capability_status(self) -> dict[str, Any]:
        if self.personal_browser.available():
            return {"enabled":True, "status":"ready", "reason":"", "personal_chrome":"device_available"}
        status_fn = getattr(self.browser_runner, "capability_status", None)
        if callable(status_fn):
            try:
                status = status_fn()
            except Exception:
                return {"enabled": False, "status": "unavailable", "reason": "browser_runner_status_failed"}
            if isinstance(status, Mapping):
                return {
                    "enabled": bool(status.get("enabled")),
                    "status": str(status.get("status") or "unavailable").strip() or "unavailable",
                    "reason": str(status.get("reason") or "").strip()[:160],
                }
        return {"enabled": True, "status": "ready", "reason": ""}

    def close(self, *, timeout: float = 5.0) -> bool:
        shutdown = getattr(self.browser_runner, "shutdown", None)
        if not callable(shutdown):
            return True
        try:
            try:
                shutdown(timeout=timeout)
            except TypeError:
                shutdown()
            return True
        except Exception:
            return False

    def _runner_for_context(self, context: ToolExecutionContext) -> Any:
        if (isinstance(self.browser_runner, ManagedBrowserSessionManager)
                and self.browser_runner.shared_profile_enabled
                and not tool_identity_rejection(_SHARED_PROFILE_OWNER_POLICY, context)):
            return self.browser_runner.shared_runner()
        get_runner = getattr(self.browser_runner, "runner_for_session", None)
        if callable(get_runner):
            runner = get_runner(context.profile_user_id, context.session_id)
        else:
            runner = self.browser_runner
        if not isinstance(runner, ManagedBrowserPageRunner) and hasattr(runner, "set_session_identity"):
            runner.set_session_identity(context.profile_user_id, context.session_id)
        if hasattr(runner, "set_attachment_service") and self.attachment_service is not None:
            runner.set_attachment_service(self.attachment_service)
        return runner
