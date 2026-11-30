"""Resolve and freeze the existing handler selection for one conversation scope."""

from __future__ import annotations
import logging
import time
from dataclasses import replace
from types import MappingProxyType
from typing import Any, Mapping
from .models import CapabilitySelection, CapabilitySnapshot
from .offers import ServerLocalOfferIndex
from .context import is_document_attachment, is_document_generated_file, is_image_attachment, is_image_generated_file, is_media_attachment, is_media_generated_file
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.prompts.domains import (
    DEFAULT_DOMAIN_PROFILE_ID,
    DomainProfile,
    DomainProfileRegistry,
    filter_tool_names,
)

from companion_v01.capabilities.configuration.definitions import (
    APPROVAL_MODE_ASK_EACH_TIME,
    APPROVAL_MODE_TRUSTED_AUTO_ALLOW,
)
from companion_v01.capabilities.configuration.approval_policy import (
    approval_mode_for_capability,
    approval_mode_override_for_capability,
)
from companion_v01.capabilities.configuration.storage import load_capability_config
from .discovery import PromptSkillSample, build_capability_discovery_handlers
import config as _host_config

from .providers import build_adapter_tool_handlers

_local_logger = logging.getLogger("akane.local_timing")

def resolve_tool_handlers(
    engine: Any,
    *,
    client_context: ClientProtocolContext | None = None,
    profile_user_id: str = "",
    session_id: str = "",
    domain_profile_id: str = "",
    capability_selection: CapabilitySelection | None = None,
) -> dict[str, Any]:
    selection = capability_selection
    if selection is None:
        selection = resolve_capability_selection(
            engine,
            client_context=client_context,
            profile_user_id=profile_user_id,
            session_id=session_id,
            domain_profile_id=domain_profile_id,
            _raw_selection=client_context is not None,
        )
    return {
        name: selection.resolved_handlers[name]
        for name in selection.tool_names
        if name in selection.resolved_handlers
    }

def resolve_capability_selection(
    engine: Any,
    *,
    client_context: ClientProtocolContext | None = None,
    profile_user_id: str = "",
    session_id: str = "",
    domain_profile_id: str = "",
    intent_text: str = "",
    authorization_profile_user_id: str = "",
    character_pack_id: str = "",
    _raw_selection: bool = False,
    refresh_mcp_tools: bool = False,
    mcp_server_ids: frozenset[str] | None = None,
    prompt_skill_sample: PromptSkillSample | None = None,
) -> CapabilitySelection:
    from .registry import CapabilityRegistry

    from companion_v01.conversation.targets import is_service_domain
    handlers = {name: handler for name, handler in (getattr(engine, "tool_handlers", {}) or {}).items()
                if not getattr(handler, "service_only", False) or is_service_domain(character_pack_id)}
    domain_profile = DomainProfileRegistry().get(domain_profile_id)
    domain_profile_id = domain_profile.id
    authorization_profile_user_id = str(authorization_profile_user_id or profile_user_id)
    if client_context is None:
        registry = getattr(engine, "capability_registry", None) or CapabilityRegistry()
        server_offer_index = getattr(registry, "server_offer_index", None) or ServerLocalOfferIndex()
        registry.server_offer_index = server_offer_index
        try:
            setattr(engine, "capability_registry", registry)
        except Exception:
            pass
        server_offer_index.replace_handlers(handlers)
        # No-client-context resolution is a compatibility/admin path rather
        # than a model-facing turn.  Keep the host's in-process handlers here
        # so a missing/failed optional plugin cannot remove ordinary Akane
        # tools.  Frontstage and worker selections carry an explicit context
        # and continue to use the strict ServerLocalOfferIndex below.
        static_handlers = dict(handlers)
        dynamic_handlers = _filter_live_dynamic_handlers(
            build_adapter_tool_handlers(
                engine,
                profile_user_id=profile_user_id,
                client_context=None,
                refresh_mcp_tools=refresh_mcp_tools,
                mcp_server_ids=mcp_server_ids,
            )
        )
        all_handlers = {**dict(static_handlers), **dynamic_handlers}
        tool_names = _filter_tool_names_with_policy_extensions(
            tuple(all_handlers.keys()),
            domain_profile,
            handlers=all_handlers,
        )
        return _freeze_or_project_capability_selection(
            engine,
            CapabilitySelection(
                light_hints=(),
                tool_names=tool_names,
                module_names=("all_tools",),
            ),
            all_handlers,
            profile_user_id=profile_user_id,
            session_id=session_id,
            client_mode="",
            domain_profile_id=domain_profile_id,
            character_pack_id=character_pack_id, client_context=client_context,
            authorization_profile_user_id=authorization_profile_user_id, raw_selection=_raw_selection,
            prompt_skill_sample=prompt_skill_sample,
        )
    if not str(profile_user_id or "").strip() or not str(session_id or "").strip():
        registry = getattr(engine, "capability_registry", None) or CapabilityRegistry()
        server_offer_index = getattr(registry, "server_offer_index", None) or ServerLocalOfferIndex()
        registry.server_offer_index = server_offer_index
        try:
            setattr(engine, "capability_registry", registry)
        except Exception:
            pass
        server_offer_index.replace_handlers(handlers)
        client_mode_value = str(
            getattr(client_context.effective_mode, "value", client_context.effective_mode) or ""
        )
        selection = CapabilitySelection(
            light_hints=(),
            tool_names=tuple(
                name
                for name in legacy_mode_tool_names(
                    engine, client_context, domain_profile_id=domain_profile_id
                )
                if server_offer_index.is_offered(
                    name,
                    profile_user_id=profile_user_id,
                    session_id=session_id,
                    client_mode=client_mode_value,
                )
            ),
            module_names=("legacy_mode_pack",),
            schema_tool_names=tuple(
                name
                for name in legacy_mode_tool_names(
                    engine, client_context, domain_profile_id=domain_profile_id
                )
                if name in handlers
            ),
        )
        return _freeze_or_project_capability_selection(
            engine,
            selection,
            handlers,
            profile_user_id=profile_user_id,
            session_id=session_id,
            client_mode=str(getattr(client_context.effective_mode, "value", client_context.effective_mode) or ""),
            domain_profile_id=domain_profile_id,
            character_pack_id=character_pack_id, client_context=client_context,
            authorization_profile_user_id=authorization_profile_user_id, raw_selection=_raw_selection,
            prompt_skill_sample=prompt_skill_sample,
        )
    snapshot = build_capability_snapshot(
        engine,
        client_context=client_context,
        profile_user_id=profile_user_id,
        session_id=session_id,
        authorization_profile_user_id=authorization_profile_user_id,
    )
    registry = getattr(engine, "capability_registry", None) or CapabilityRegistry()
    server_offer_index = getattr(registry, "server_offer_index", None)
    if server_offer_index is None:
        server_offer_index = ServerLocalOfferIndex()
        registry.server_offer_index = server_offer_index
        try:
            setattr(engine, "capability_registry", registry)
        except Exception:
            pass
    replace_handlers = getattr(server_offer_index, "replace_handlers", None)
    if callable(replace_handlers):
        replace_handlers(handlers)
    selection = registry.select(
        snapshot,
        allowed_tool_names=(
            domain_profile.allowed_tool_names
            if domain_profile.id != DEFAULT_DOMAIN_PROFILE_ID
            else tuple(handlers.keys())
        ),
        hidden_tool_names=domain_profile.hidden_tool_names,
        intent_text=intent_text,
        profile_user_id=profile_user_id,
        session_id=session_id,
    )
    if domain_profile.id != DEFAULT_DOMAIN_PROFILE_ID:
        client_mode_value = str(
            getattr(client_context.effective_mode, "value", client_context.effective_mode) or ""
        )

        def domain_handler_is_offered(name: str) -> bool:
            if server_offer_index is None:
                return True
            return server_offer_index.is_offered(
                name,
                profile_user_id=profile_user_id,
                session_id=session_id,
                client_mode=client_mode_value,
            )

        domain_handler_names = tuple(
            name
            for name in filter_tool_names(tuple(handlers.keys()), domain_profile)
            if name in handlers
            and name not in selection.tool_names
            and domain_handler_is_offered(name)
        )
        selection = CapabilitySelection(
            light_hints=domain_profile.capability_hints,
            tool_names=(*selection.tool_names, *domain_handler_names),
            module_names=selection.module_names,
            schema_tool_names=(*selection.schema_tool_names, *domain_handler_names),
            layer_names=selection.layer_names,
            disclosures=selection.disclosures,
            tool_specs=selection.tool_specs,
            execution_receipts=selection.execution_receipts,
        )
    dynamic_handlers = build_adapter_tool_handlers(
        engine,
        profile_user_id=profile_user_id,
        client_context=client_context,
        refresh_mcp_tools=refresh_mcp_tools,
        mcp_server_ids=mcp_server_ids,
    )
    # Dynamic providers must publish an explicit, ready status. Missing or
    # malformed liveness data fails closed and never enters the model schema.
    dynamic_handlers = _filter_live_dynamic_handlers(dynamic_handlers)
    dynamic_tool_names = tuple(
        name
        for name in _filter_tool_names_with_policy_extensions(
            tuple(dynamic_handlers.keys()),
            domain_profile,
            handlers=dynamic_handlers,
        )
        if name not in selection.tool_names
    )
    if dynamic_tool_names:
        selection = CapabilitySelection(
            light_hints=(
                *selection.light_hints,
                "当前 profile 有已显式暴露给 prompt 的扩展能力；调用失败时不要假装完成，涉及高风险动作会先请求确认。",
            ),
            tool_names=(*selection.tool_names, *dynamic_tool_names),
            module_names=(*selection.module_names, "extension_tools"),
            schema_tool_names=(*selection.schema_tool_names, *dynamic_tool_names),
            layer_names=(*selection.layer_names, "extension"),
            disclosures=selection.disclosures,
            tool_specs=selection.tool_specs,
            execution_receipts=selection.execution_receipts,
        )
    return _freeze_or_project_capability_selection(
        engine,
        selection,
        {**dict(handlers), **dynamic_handlers},
        profile_user_id=profile_user_id,
        session_id=session_id,
        client_mode=str(getattr(client_context.effective_mode, "value", client_context.effective_mode) or ""),
        domain_profile_id=domain_profile_id,
        character_pack_id=character_pack_id, client_context=client_context,
        authorization_profile_user_id=authorization_profile_user_id, raw_selection=_raw_selection,
        prompt_skill_sample=prompt_skill_sample,
    )

def _filter_live_dynamic_handlers(dynamic_handlers: Mapping[str, Any]) -> dict[str, Any]:
    live_dynamic_handlers: dict[str, Any] = {}
    for _name, _handler in dynamic_handlers.items():
        _status_fn = getattr(_handler, "capability_status", None)
        if not callable(_status_fn):
            continue
        _started = time.perf_counter()
        try:
            _status = _status_fn()
        except Exception:
            continue  # probe threw → treat as unavailable
        _elapsed_ms = (time.perf_counter() - _started) * 1000
        if _elapsed_ms >= 50.0:
            _local_logger.info("local_slow section=dynamic_liveness tool=%s ms=%.1f", str(_name)[:80], _elapsed_ms)
        if isinstance(_status, bool):
            if _status:
                live_dynamic_handlers[_name] = _handler
        elif isinstance(_status, Mapping):
            _state = str(_status.get("status") or "").strip().lower()
            if bool(_status.get("enabled", False)) and _state in {"available", "degraded", "ok", "ready"}:
                live_dynamic_handlers[_name] = _handler
    return live_dynamic_handlers

def _freeze_capability_selection(
    selection: CapabilitySelection,
    handlers: dict[str, Any] | Mapping[str, Any],
) -> CapabilitySelection:
    schema_tool_names = selection.schema_tool_names or selection.tool_names
    resolved_names = dict.fromkeys((*selection.tool_names, *schema_tool_names))
    resolved = {
        name: handlers[name]
        for name in resolved_names
        if name in handlers
    }
    return replace(
        selection,
        schema_tool_names=tuple(schema_tool_names),
        resolved_handlers=MappingProxyType(resolved),
    )

def _freeze_or_project_capability_selection(
    engine: Any,
    selection: CapabilitySelection,
    handlers: Mapping[str, Any],
    *,
    profile_user_id: str,
    session_id: str,
    client_mode: str,
    domain_profile_id: str,
    character_pack_id: str,
    client_context: ClientProtocolContext | None,
    authorization_profile_user_id: str,
    raw_selection: bool,
    prompt_skill_sample: PromptSkillSample | None,
) -> CapabilitySelection:
    from companion_v01.conversation.targets import is_service_domain, registry_for
    allowed = None
    if is_service_domain(character_pack_id):
        registry = registry_for(engine)
        target = registry.from_domain(character_pack_id)
        registry.validate(target)
        from .discovery import CAPABILITY_DISCOVERY_TOOL_IDS
        # Host discovery entries see only this service's restricted catalog.
        allowed = frozenset(registry.services[target.speaker_id].tools) | CAPABILITY_DISCOVERY_TOOL_IDS
        # Scoped built-ins are registered here, without adding schemas or hints
        # to the ordinary companion's provider prefix.
        additions = tuple(name for name, handler in handlers.items()
                          if name in allowed and getattr(handler, "service_only", False)
                          and name not in selection.tool_names)
        selection = replace(selection, tool_names=(*selection.tool_names, *additions),
                            schema_tool_names=(*(selection.schema_tool_names or selection.tool_names), *additions))
        selection = restrict_capability_selection(_freeze_capability_selection(selection, handlers),
                                                   allowed_tool_names=allowed)
        handlers = selection.resolved_handlers
    if raw_selection or (client_context is None and not profile_user_id and not session_id):
        return _freeze_capability_selection(selection, handlers)
    from .projection import project_selection
    projected = project_selection(
        engine, selection, handlers, profile_user_id=profile_user_id, session_id=session_id,
        client_context=client_context, client_mode=client_mode, domain_profile_id=domain_profile_id,
        character_pack_id=character_pack_id, authorization_profile_user_id=authorization_profile_user_id,
        # Service-domain restriction can build a second catalog. Keep its existing live reads.
        prompt_skill_sample=prompt_skill_sample if allowed is None else None,
    )
    return (restrict_capability_selection(projected, allowed_tool_names=allowed)
            if allowed is not None else projected)

def restrict_capability_selection(
    selection: CapabilitySelection,
    *,
    allowed_tool_names: tuple[str, ...] | list[str],
) -> CapabilitySelection:
    """Intersect one already-resolved selection for a host-owned child turn.

    Filtering the frozen selection keeps schema visibility and execution
    dispatch on the same handler set.  It never resolves a hidden handler by
    name and therefore cannot widen the parent's effective capabilities.
    """

    allowed = {
        str(name or "").strip()
        for name in allowed_tool_names
        if str(name or "").strip()
    }
    if selection.execution_allowlist is not None:
        allowed.intersection_update(selection.execution_allowlist)
    tool_names = tuple(name for name in selection.tool_names if name in allowed)
    schema_tool_names = tuple(
        name for name in (selection.schema_tool_names or selection.tool_names) if name in allowed
    )
    handlers = getattr(selection, "resolved_handlers", {}) or {}
    catalog = getattr(selection, "capability_catalog", None)
    if catalog is not None:
        catalog = catalog.restricted(allowed)
        entries, _ = build_capability_discovery_handlers({}, refresh=catalog.current,
            profile_user_id=catalog.profile_user_id, session_id=catalog.session_id,
            character_pack_id=catalog.character_pack_id, client_mode=catalog.client_mode,
            domain_profile_id=catalog.domain_profile_id,
            authorization_profile_user_id=catalog.authorization_profile_user_id,
            skill_registry=getattr(catalog, "_skill_registry", None))
        handlers = {**handlers, **{name: handler for name, handler in entries.items() if name in allowed}}
    return replace(
        selection,
        tool_names=tool_names,
        schema_tool_names=schema_tool_names,
        native_tool_names=tuple(
            name for name in getattr(selection, "native_tool_names", ()) if name in allowed
        ),
        native_tool_aliases={
            name: alias
            for name, alias in dict(getattr(selection, "native_tool_aliases", {}) or {}).items()
            if alias in allowed
        },
        light_hints=(),
        module_names=(),
        layer_names=(),
        disclosures=tuple(
            disclosure
            for disclosure in selection.disclosures
            if disclosure.tool_names and all(name in allowed for name in disclosure.tool_names)
        ),
        tool_specs=tuple(spec for spec in selection.tool_specs if spec.capability_id in allowed),
        execution_receipts={
            name: receipt for name, receipt in selection.execution_receipts.items() if name in allowed
        },
        execution_allowlist=frozenset(allowed),
        capability_catalog=catalog,
        exposure_modes={name: mode for name, mode in selection.exposure_modes.items() if name in allowed},
        resolved_handlers=MappingProxyType(
            {name: handlers[name] for name in dict.fromkeys((*tool_names, *schema_tool_names)) if name in handlers}
        ),
    )

def _filter_tool_names_with_policy_extensions(
    tool_names: tuple[str, ...] | list[str],
    profile: DomainProfile | None,
    *,
    handlers: dict[str, Any],
) -> tuple[str, ...]:
    normally_allowed = set(filter_tool_names(tool_names, profile))
    return tuple(
        name
        for name in tool_names
        if name in normally_allowed
        or bool(getattr(handlers.get(name), "policy_accepted_plugin_capability", False))
    )

def build_capability_snapshot(
    engine: Any,
    *,
    client_context: ClientProtocolContext,
    profile_user_id: str,
    session_id: str,
    authorization_profile_user_id: str = "",
) -> CapabilitySnapshot:
    store = engine.store
    attachments = store.list_attachment_inbox_items(
        profile_user_id=profile_user_id,
        session_id=session_id,
        statuses=["ready", "pending_observation", "failed"],
        limit=80,
    )
    generated_files = store.list_generated_files(
        profile_user_id=profile_user_id,
        session_id=session_id,
        statuses=["ready", "failed"],
        limit=40,
    )
    workspace_inventory: dict[str, Any] = {}
    if client_context.effective_mode == ClientMode.DESKTOP_PET:
        workspace_service = getattr(engine, "workspace_file_service", None)
        inventory_fn = getattr(workspace_service, "capability_inventory", None)
        if callable(inventory_fn):
            try:
                workspace_inventory = dict(inventory_fn() or {})
            except Exception:
                workspace_inventory = {}
    execution_provider_present = bool(getattr(engine, "execution_provider", None))
    execution_approval_override = ""
    if client_context.effective_mode == ClientMode.QQ_TEXT:
        policy_profile_user_id = str(authorization_profile_user_id or "").strip()
        execution_profile_config = load_capability_config(
            base_dir=getattr(engine, "capability_config_base_dir", None),
            profile_user_id=policy_profile_user_id or profile_user_id,
        )
        if policy_profile_user_id:
            execution_approval_override = approval_mode_for_capability(
                execution_profile_config.get("approvalPolicy"),
                "run_command",
                family_id="ops",
            )
        else:
            # Hidden/system QQ turns have no actor principal and therefore do
            # not inherit a person's broad access family.
            execution_approval_override = approval_mode_override_for_capability(
                execution_profile_config.get("approvalPolicy"),
                "run_command",
            )
    execution_qq_enabled = (
        execution_provider_present
        and bool(getattr(_host_config, "EXECUTION_QQ_ENABLED", False))
        and client_context.effective_mode == ClientMode.QQ_TEXT
        and execution_approval_override
        in {APPROVAL_MODE_ASK_EACH_TIME, APPROVAL_MODE_TRUSTED_AUTO_ALLOW}
    )
    return CapabilitySnapshot(
        client_mode=client_context.effective_mode,
        has_any_attachment=bool(attachments),
        has_document_attachment=any(is_document_attachment(item) for item in attachments),
        has_media_attachment=any(is_media_attachment(item) for item in attachments),
        has_image_attachment=any(is_image_attachment(item) for item in attachments),
        has_generated_file=bool(generated_files),
        has_document_generated_file=any(is_document_generated_file(item) for item in generated_files),
        has_media_generated_file=any(is_media_generated_file(item) for item in generated_files),
        has_image_generated_file=any(is_image_generated_file(item) for item in generated_files),
        has_workspace_file=bool(workspace_inventory.get("has_any_file")),
        has_document_workspace_file=bool(workspace_inventory.get("has_document_file")),
        has_media_workspace_file=bool(workspace_inventory.get("has_media_file")),
        has_image_workspace_file=bool(workspace_inventory.get("has_image_file")),
        execution_enabled=execution_provider_present,
        execution_qq_enabled=execution_qq_enabled,
    )

def legacy_mode_tool_names(
    engine: Any,
    client_context: ClientProtocolContext,
    *,
    domain_profile_id: str = "",
) -> list[str]:
    from .registry import CapabilityRegistry

    registry = getattr(engine, "capability_registry", None) or CapabilityRegistry()
    domain_profile = DomainProfileRegistry().get(domain_profile_id)
    return list(
        filter_tool_names(
            registry.tool_names_for_mode(client_context.effective_mode),
            domain_profile,
        )
    )
