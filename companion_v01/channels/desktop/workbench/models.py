"""Owner-scoped model choice, with bounded provider-list tickets and no secrets in DTOs."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import secrets
import threading
import time

from companion_v01.configuration.models.candidates import resolve_subagent_candidate_settings
from companion_v01.configuration.models.contracts import ModelServiceSettings
from companion_v01.configuration.models.probes import probe_model_ids
from companion_v01.configuration.models.providers import normalize_provider_model_id


class WorkbenchModels:
    def __init__(self, workbench, *, probe=probe_model_ids, clock=time.monotonic):
        self.workbench = workbench
        self.probe, self.clock = probe, clock
        self._lock = threading.RLock()
        self._tickets = {}
        self._fetching = set()

    def _require(self, scope, agent_id):
        if not agent_id:
            raise ValueError("workbench_model_agent_required")
        self.workbench.sessions.require(scope, agent_id)

    @staticmethod
    def _key(scope, agent_id):
        return (scope.profile, scope.session, scope.character, "desktop_pet", agent_id)

    def _settings(self):
        runtime = self.workbench.engine.llm._settings_view()
        if runtime.subagent.mode not in {"inherit", "shared_service", "independent"}:
            raise ValueError("subagent_model_mode_invalid")
        settings = ModelServiceSettings(provider_id="openai_compatible", protocol=runtime.chat_api_protocol,
            base_url=runtime.chat_base_url, api_key=runtime.chat_api_key, chat_model=runtime.chat_model_name,
            subagent=runtime.subagent)
        return runtime.subagent.mode, resolve_subagent_candidate_settings(settings, require_model=False)

    @staticmethod
    def _fingerprint(mode, settings):
        # Internal binding includes credentials; neither it nor their hash is sent to a client.
        raw = (mode, settings.protocol, settings.base_url, settings.api_key)
        return hashlib.sha256(json.dumps(raw).encode()).hexdigest()

    def snapshot(self, scope, agent_id):
        self._require(scope, agent_id)
        saved = self.workbench.store.get_agent_model_preference(**scope.view_coordinates(agent_id))
        runtime = self.workbench.engine.llm._settings_view()
        mode = runtime.subagent.mode
        default = runtime.chat_model_name if mode == "inherit" else runtime.subagent.model
        return {"ok": True, "agent_id": agent_id, "revision": saved["revision"],
            "override_model": saved["model_override"], "default_model": default,
            "effective_model": saved["model_override"] or default, "route_mode": mode,
            "applies_to": "new_runs"}

    def options(self, scope, agent_id):
        self._require(scope, agent_id)
        key = self._key(scope, agent_id)
        with self._lock:
            if key in self._fetching or len(self._fetching) >= 4:
                raise ValueError("workbench_models_busy")
            self._fetching.add(key)
            # A failed explicit refresh never leaves an older ticket selectable.
            self._tickets.pop(key, None)
        try:
            mode, settings = self._settings()
            fingerprint = self._fingerprint(mode, settings)
            try:
                models = self.probe(replace(settings, timeout_seconds=20))
            except Exception:
                # Provider failures can contain headers, keys or URLs. Do not expose their text.
                raise ValueError("workbench_models_fetch_failed") from None
            models = sorted({value for value in models if isinstance(value, str) and value
                and normalize_provider_model_id(value) == value}, key=str.casefold)
            if len(models) > 10000:
                raise ValueError("workbench_models_list_too_large")
            self._require(scope, agent_id)
            latest_mode, latest = self._settings()
            if fingerprint != self._fingerprint(latest_mode, latest):
                raise ValueError("workbench_model_service_changed")
            token = secrets.token_urlsafe(24)
            with self._lock:
                now = self.clock()
                self._tickets = {key: value for key, value in self._tickets.items() if value[0] > now}
                if len(self._tickets) >= 128:
                    self._tickets.pop(next(iter(self._tickets)))
                self._tickets[key] = (now + 600, token, fingerprint, frozenset(models))
            return {"ok": True, "models": models, "candidate_ref": token}
        finally:
            with self._lock:
                self._fetching.discard(key)

    def select(self, scope, agent_id, *, model, expected_revision, candidate_ref=""):
        self._require(scope, agent_id)
        if not isinstance(model, str) or (model and normalize_provider_model_id(model) != model):
            raise ValueError("workbench_model_invalid")
        if type(expected_revision) is not int or not 0 <= expected_revision < 2**63 - 1:
            raise ValueError("workbench_model_revision_invalid")
        if not isinstance(candidate_ref, str) or len(candidate_ref) > 128 or not candidate_ref.isascii():
            raise ValueError("workbench_model_candidate_invalid")
        with self._lock:
            if model:
                ticket = self._tickets.get(self._key(scope, agent_id))
                if not ticket or ticket[0] <= self.clock() or not secrets.compare_digest(ticket[1], candidate_ref):
                    raise ValueError("workbench_model_candidates_expired")
                mode, settings = self._settings()
                if ticket[2] != self._fingerprint(mode, settings):
                    raise ValueError("workbench_model_service_changed")
                if model not in ticket[3]:
                    raise ValueError("workbench_model_not_in_candidates")
            result = self.workbench.store.set_agent_model_preference(**scope.view_coordinates(agent_id),
                model_override=model, expected_revision=expected_revision)
            if not result["ok"]:
                return result
        return self.snapshot(scope, agent_id)
