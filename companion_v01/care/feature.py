"""Care participation in turns; identity and execution timing remain host-owned."""
from __future__ import annotations

import logging
from typing import Any

from companion_v01.care.config import normalize_desktop_care_config
from companion_v01.care.context import (
    care_conversation_id,
    care_relation_user_id,
    shared_desktop_account,
)
from companion_v01.care.runtime import CareModulePort
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.characters.pack_config import load_character_care_config
from companion_v01.conversation.private.scope import PrivateTurnScope

logger = logging.getLogger("akane.engine")


class CareFeature:
    """Use one supplied Care authority and an already verified turn scope.

    No engine discovery, store construction, or independently scheduled work.
    """

    def __init__(self, *, module: CareModulePort, resources: Any) -> None:
        self.module = module
        self.resources = resources

    def _load_desktop_care_config(self, character_pack_id: str) -> dict[str, Any]:
        return load_character_care_config(
            self.resources,
            character_pack_id,
        )

    def enabled_for_context(
        self,
        *,
        character_pack_id: str,
        client_context: ClientProtocolContext | None,
    ) -> bool:
        from companion_v01.conversation.targets import is_service_domain
        if is_service_domain(character_pack_id):
            return False
        if not self.module.enabled:
            return False
        if client_context is not None and client_context.effective_mode == ClientMode.DESKTOP_PET:
            return bool(normalize_desktop_care_config(self._load_desktop_care_config(character_pack_id))["enabled"])
        return True

    def build_desktop_care_snapshot(
        self,
        *,
        scope: PrivateTurnScope | None,
        profile_user_id: str,
        character_pack_id: str,
        session_id: str = "",
        legacy_state: Any = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        module = self.module
        runtime = module.runtime
        if runtime is None:
            return module.disabled_result()
        raw_config = self._load_desktop_care_config(character_pack_id)
        config = normalize_desktop_care_config(raw_config)
        if not config["enabled"]:
            return {
                "ok": False,
                "status": "disabled",
                "reason": "character_care_disabled",
            }
        return runtime.snapshot_for_desktop(
            profile_user_id=profile_user_id,
            character_pack_id=character_pack_id,
            care_config=raw_config,
            conversation_id=care_conversation_id(
                scope, profile_user_id, session_id, desktop=True,
            ),
            **shared_desktop_account(scope, character_pack_id),
            legacy_state=legacy_state,
            now_ms=now_ms,
        )

    def manage_desktop_care_action(
        self,
        *,
        scope: PrivateTurnScope | None,
        profile_user_id: str,
        character_pack_id: str,
        action: str,
        item_id: str = "",
        session_id: str = "",
        request_id: str = "",
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        module = self.module
        runtime = module.runtime
        if runtime is None:
            return module.disabled_result()
        raw_config = self._load_desktop_care_config(character_pack_id)
        config = normalize_desktop_care_config(raw_config)
        if not config["enabled"]:
            return {
                "ok": False,
                "status": "disabled",
                "reason": "character_care_disabled",
            }
        return runtime.perform_desktop_action(
            profile_user_id=profile_user_id,
            character_pack_id=character_pack_id,
            care_config=raw_config,
            action=action,
            item_id=item_id,
            request_id=request_id,
            conversation_id=care_conversation_id(
                scope, profile_user_id, session_id, desktop=True,
            ),
            **shared_desktop_account(scope, character_pack_id),
            now_ms=now_ms,
        )

    def prepare_turn(
        self,
        payload: dict[str, Any],
        client_context: ClientProtocolContext,
        *,
        scope: PrivateTurnScope | None,
        profile_user_id: str,
        character_pack_id: str = "",
        now_ts: int,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return payload
        sanitized_payload = dict(payload)
        sanitized_payload.pop("desktop_care", None)
        sanitized_payload.pop("care_state", None)
        from companion_v01.conversation.targets import is_service_domain
        if is_service_domain(character_pack_id):
            return sanitized_payload
        care_module = self.module
        care_runtime = care_module.runtime
        if care_runtime is None:
            return sanitized_payload
        client_mode = client_context.effective_mode.value if client_context is not None else ""
        relation_user_id = care_relation_user_id(
            scope,
            payload,
            client_context,
            profile_user_id=profile_user_id,
        )
        now_ms = int(max(1, now_ts) * 1000)
        desktop_care = payload.get("desktop_care")
        try:
            is_desktop = client_context is not None and client_context.effective_mode == ClientMode.DESKTOP_PET
            if is_desktop:
                result = self.build_desktop_care_snapshot(
                    scope=scope,
                    profile_user_id=profile_user_id,
                    session_id=str(payload.get("user_id") or payload.get("session_id") or profile_user_id),
                    character_pack_id=character_pack_id,
                    legacy_state=desktop_care,
                    now_ms=now_ms,
                )
                snapshot = result.get("snapshot") if isinstance(result, dict) else None
                if isinstance(snapshot, dict):
                    enriched_payload = dict(payload)
                    enriched_payload["desktop_care"] = snapshot
                    return enriched_payload
                return sanitized_payload
            if isinstance(desktop_care, dict):
                care_runtime.sync_from_client(
                    profile_user_id=profile_user_id,
                    conversation_id=str(payload.get("user_id") or payload.get("session_id") or profile_user_id),
                    character_pack_id=character_pack_id,
                    client_mode=client_mode,
                    care_payload=desktop_care,
                    relation_user_id=relation_user_id,
                    now_ms=now_ms,
                )
            if client_context is not None and client_context.effective_mode == ClientMode.QQ_TEXT:
                snapshot = care_runtime.snapshot_for_client(
                    profile_user_id=profile_user_id,
                    conversation_id=str(payload.get("user_id") or payload.get("session_id") or profile_user_id),
                    character_pack_id=character_pack_id,
                    client_mode=ClientMode.QQ_TEXT.value,
                    relation_user_id=relation_user_id,
                    now_ms=now_ms,
                )
                if not isinstance(snapshot, dict):
                    return sanitized_payload
                enriched_payload = dict(payload)
                enriched_payload["desktop_care"] = snapshot
                return enriched_payload
        except Exception as exc:
            logger.warning("care runtime context failed: %s", type(exc).__name__)
            return sanitized_payload
        return payload

    def settle_turn(
        self,
        final_output: dict[str, Any],
        client_context: ClientProtocolContext,
        *,
        scope: PrivateTurnScope | None,
        profile_user_id: str,
        character_pack_id: str = "",
        payload: dict[str, Any] | None = None,
        now_ts: int,
        event_id: str = "",
    ) -> None:
        if not isinstance(final_output, dict):
            return
        if any(final_output.get(key) for key in ("_transient_final_failure", "_deliberate_silence", "_notification_suppressed")):
            return
        from companion_v01.conversation.targets import is_service_domain
        if is_service_domain(character_pack_id):
            return
        care_module = self.module
        if not care_module.enabled:
            final_output.pop("state_request", None)
            final_output.pop("care_state", None)
            return
        if client_context is None or client_context.effective_mode not in {
            ClientMode.DESKTOP_PET,
            ClientMode.QQ_TEXT,
        }:
            return
        is_desktop = client_context.effective_mode == ClientMode.DESKTOP_PET
        if is_desktop and not self.enabled_for_context(
            character_pack_id=character_pack_id,
            client_context=client_context,
        ):
            final_output.pop("state_request", None)
            final_output.pop("care_state", None)
            return
        care_runtime = care_module.runtime
        if care_runtime is None:
            return
        now_ms = int(max(1, now_ts) * 1000)
        try:
            relation_user_id = care_relation_user_id(
                scope,
                payload or {},
                client_context,
                profile_user_id=profile_user_id,
            )
        except Exception as exc:
            logger.warning("care runtime relation_user_id resolve failed: %s", exc)
            relation_user_id = ""
        raw_config = self._load_desktop_care_config(character_pack_id) if is_desktop else {}
        desktop_config = normalize_desktop_care_config(raw_config) if is_desktop else {}
        turn_kind = str((payload or {}).get("turn_kind") or "").strip().lower()
        if is_desktop:
            energy_cost = (
                0
                if turn_kind == "desktop_pet_care_feed"
                else int(
                    desktop_config["decay"][
                        "energy_per_proactive" if turn_kind == "desktop_pet_proactive" else "energy_per_reply"
                    ]
                )
            )
            coin_reward = 0
        else:
            energy_cost = 1
            coin_reward = 1
        state_request = final_output.get("state_request")
        try:
            delta = int(state_request.get("affinity", 0)) if isinstance(state_request, dict) else 0
        except (TypeError, ValueError):
            delta = 0
        session_id = str((payload or {}).get("user_id") or (payload or {}).get("session_id") or profile_user_id)
        conversation_id = care_conversation_id(
            scope, profile_user_id, session_id, desktop=is_desktop,
        )
        prior_snapshot = (payload or {}).get("desktop_care")
        consumed = prior_snapshot.get("pending_tier_event") if isinstance(prior_snapshot, dict) else None
        try:
            final_output["care_state"] = care_runtime.settle_turn(
                profile_user_id=profile_user_id, character_pack_id=character_pack_id,
                conversation_id=conversation_id, relation_user_id=relation_user_id,
                client_mode=client_context.effective_mode.value,
                shared_body=bool(scope and scope.shared),
                energy_cost=energy_cost, coin_reward=coin_reward, affinity_delta=delta,
                event_id=event_id, consumed_tier_event=consumed, now_ms=now_ms,
            )
        except Exception as exc:
            logger.warning("care runtime turn settlement failed: %s", type(exc).__name__)
            final_output["care_state_error"] = "care_settlement_failed"
