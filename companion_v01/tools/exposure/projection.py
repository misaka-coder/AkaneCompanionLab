"""One presentation projection over the existing host execution selection."""
from __future__ import annotations
from collections.abc import Mapping

from copy import copy, deepcopy
from dataclasses import replace
from types import MappingProxyType

from .contracts import ContractBoundHandler
from .discovery import CAPABILITY_DISCOVERY_TOOL_IDS, PromptSkillSample, build_capability_discovery_handlers
from .initial import initial_exposure_mode
from .preferences import read_initial_preferences


def project_selection(engine, selection, handlers, *, profile_user_id, session_id, client_context,
                      client_mode, domain_profile_id, character_pack_id="", authorization_profile_user_id="",
                      prompt_skill_sample: PromptSkillSample | None = None):
    from .resolution import resolve_capability_selection

    preferences = read_initial_preferences(base_dir=getattr(engine, "capability_config_base_dir", None), profile_user_id=profile_user_id)
    scope_args = dict(profile_user_id=profile_user_id, session_id=session_id, client_mode=client_mode,
                      domain_profile_id=domain_profile_id, character_pack_id=character_pack_id,
                      authorization_profile_user_id=authorization_profile_user_id)

    def resolve_current(mcp_server_ids=None):
        # Model discovery reads the current implementation.
        current = resolve_capability_selection(
            engine, client_context=client_context, profile_user_id=profile_user_id,
            session_id=session_id, domain_profile_id=domain_profile_id,
            character_pack_id=character_pack_id,
            authorization_profile_user_id=authorization_profile_user_id, _raw_selection=True,
            refresh_mcp_tools=False,
            mcp_server_ids=mcp_server_ids,
        )
        return current

    skill_registry = getattr(handlers.get("load_skill"), "registry", None)
    if skill_registry is None:
        getter = getattr(engine, "_get_skill_registry", None)
        skill_registry = getter() if callable(getter) else getattr(engine, "skill_registry", None)

    def refresh(mcp_server_ids=None, capability_ids=None):
        current = resolve_current(mcp_server_ids)
        _, catalog = build_capability_discovery_handlers(
            {name: current.resolved_handlers[name] for name in current.tool_names
             if name in current.resolved_handlers and (capability_ids is None or name in capability_ids)},
            skill_registry=skill_registry, **scope_args)
        return catalog

    def refresh_targets(capability_ids):
        # Re-read host selection and authorization on every check, but contact
        # only the MCP providers whose contracts are actually being used.
        # Unknown MCP IDs still use full discovery so newly enabled tools load.
        servers = set()
        for name in capability_ids:
            handler = candidates.get(name)
            server_id = getattr(getattr(handler, "adapter", None), "server_id", None)
            if server_id:
                servers.add(str(server_id))
            elif str(name).startswith("mcp."):
                return refresh(capability_ids=capability_ids)
        return refresh(frozenset(servers), capability_ids=capability_ids)

    def resolve_handler(name):
        handler = candidates.get(name)
        server = getattr(getattr(handler, "adapter", None), "server_id", None)
        servers = frozenset((str(server),)) if server else (None if str(name).startswith("mcp.") else frozenset())
        current = resolve_current(servers)
        return current.resolved_handlers.get(name) if name in current.tool_names else None

    candidates = {name: handlers[name] for name in selection.tool_names if name in handlers and name not in CAPABILITY_DISCOVERY_TOOL_IDS}
    entries, catalog = build_capability_discovery_handlers(candidates, refresh=refresh, refresh_targets=refresh_targets,
        resolve_handler=resolve_handler, skill_registry=skill_registry,
        search_enabled=preferences["searchEnabled"], prompt_skill_sample=prompt_skill_sample, **scope_args)
    modes = {name: initial_exposure_mode(name) for name in candidates}
    resident = tuple(sorted(name for name, mode in modes.items() if mode == "resident"))
    resolved = dict(candidates)
    for name in catalog.capability_ids:
        binding = catalog.snapshot(name)
        resolved[name] = ContractBoundHandler(candidates[name], binding, current_handler=catalog.current_handler,
                                              native_declared=modes.get(name) == "resident")
    resolved.update(entries)
    return replace(selection,
        tool_names=tuple(sorted(resolved)),
        schema_tool_names=tuple(sorted((*resident, *entries))),
        resolved_handlers=MappingProxyType(resolved),
        capability_catalog=catalog,
        exposure_modes=MappingProxyType(modes),
        exposure_preferences=MappingProxyType(preferences),
    )


def published_contracts(selection):
    """Serializable native declaration bindings; contains no handlers or grants."""
    from .contracts import contract_snapshot
    catalog = selection.capability_catalog
    return {
        name: (deepcopy(selection.resolved_handlers[name].snapshot)
               if isinstance(selection.resolved_handlers[name], ContractBoundHandler)
               else contract_snapshot(selection.resolved_handlers[name], scope=catalog.scope))
        for name in selection.schema_tool_names
        if name in selection.resolved_handlers
    }


def apply_published_contracts(selection, snapshots, *, prompt_skill_sample: PromptSkillSample | None = None):
    catalog = selection.capability_catalog
    resolved = dict(selection.resolved_handlers)
    # The current selection normally already owns every discovery handler.
    # Rebuilding an unused fallback catalog also rescans every Skill package.
    # Only reconstruct when a frozen declaration is absent from this selection;
    # keep normal current-authority discovery and its live checks untouched.
    missing_discovery = set(snapshots).intersection(CAPABILITY_DISCOVERY_TOOL_IDS).difference(resolved)
    fixed = {}
    if missing_discovery:
        fixed, _ = build_capability_discovery_handlers({}, refresh=catalog.current,
            profile_user_id=catalog.profile_user_id, session_id=catalog.session_id,
            skill_registry=getattr(catalog, "_skill_registry", None), prompt_skill_sample=prompt_skill_sample)
    for name, snapshot in snapshots.items():
        if name in CAPABILITY_DISCOVERY_TOOL_IDS:
            # Reconstruct discovery entries from the published request snapshot.
            if name not in resolved and name in fixed:
                resolved[name] = fixed[name]
            continue
        current_handler = catalog.handler(name)
        binding = ContractBoundHandler(current_handler, snapshot, current_handler=catalog.current_handler)
        resolved[name] = binding
        from ..protocol.names import canonical_tool_name
        if canonical_tool_name(name) != name:
            # Execution uses today's name; publication keeps the frozen wire
            # name and schema, even if today's exposure is on demand.
            resolved[canonical_tool_name(name)] = binding
    return replace(selection, schema_tool_names=tuple(sorted(snapshots)),
                   tool_names=tuple(sorted(resolved)), resolved_handlers=MappingProxyType(resolved),
                   published_contracts=deepcopy(snapshots))


def apply_exposure_modes(selection, modes):
    """Project presentation only; keep the admitted catalog and execution ceiling."""
    effective = {name: modes.get(name, mode) for name, mode in selection.exposure_modes.items()}
    native = tuple(sorted((*[name for name, mode in effective.items() if mode == "resident"],
                           *[name for name in selection.schema_tool_names if name in CAPABILITY_DISCOVERY_TOOL_IDS])))
    handlers = dict(selection.resolved_handlers)
    for name, handler in handlers.items():
        if isinstance(handler, ContractBoundHandler):
            bound = copy(handler)
            bound.native_declared = name in native
            handlers[name] = bound
    return replace(selection, exposure_modes=MappingProxyType(effective), schema_tool_names=native,
                   resolved_handlers=MappingProxyType(handlers))


def directory_text(selection):
    catalog = selection.capability_catalog
    lines = ["【可按需使用的工具】", "按精确 ID 用 capability_invoke 执行；需要用法时用 capability_load 加载。capability_list 可浏览全部工具；manage_tool_exposure 调整本会话展示，不改变权限。"]
    for item in catalog.short_entries():
        if selection.exposure_modes.get(item["capability_id"]) == "on_demand":
            lines.append(f"- {item['capability_id']}：{item['description']}")
    if len(lines) == 2:
        lines.append("当前没有按需工具。常驻工具按本轮原生声明直接调用。")
    return "\n".join(lines)


def catalog_state(selection, plugin_blocks=(), *, skills=None):
    from .contracts import digest
    catalog = getattr(selection, "capability_catalog", None)
    descriptions = {item["capability_id"]: item["description"] for item in catalog.short_entries()} if catalog else {}
    tools = {}
    for name in catalog.capability_ids if catalog else ():
        mode = selection.exposure_modes.get(name, "resident")
        tools[name] = ({"mode": mode} if mode == "catalog_only" else {
            "fingerprint": catalog.snapshot(name)["fingerprint"], "mode": mode,
            "description": descriptions[name],
        })
    state = {"version": 3, "tools": tools, "plugin_blocks": digest(list(plugin_blocks))}
    if skills is not None:
        state["skills"] = deepcopy(skills)
    return state


def native_exposure_scope(catalog_scope):
    """Stable publication namespace, never selected by display preferences."""
    from .contracts import digest
    return digest({"native_catalog": catalog_scope, "publication_version": 2})


_SNAPSHOT_MEMO_LIMIT = 32


def _resolve_tool_exposure_snapshot(manager, *, snapshot, scope, context):
    """Resolve one published exposure era, reusing the same-generation read.

    ``freeze_for_projection`` resolves the same baseline and native snapshot on
    every request. Both depends only on the namespace, the compaction
    generation and the snapshot content, so a bounded per-manager memo removes
    two MemCore round-trips per turn without changing what is published.
    """

    from .contracts import digest

    resolver = getattr(manager, "resolve_tool_exposure_snapshot", None)
    if not callable(resolver):
        return {"ok": False, "reason": "tool_exposure_snapshot_unavailable"}
    # Inventory-aware publications form an append-only same-generation chain.
    # Desired-content memoization could resurrect an older era after A -> B -> A.
    if "inventory" in snapshot:
        return resolver(snapshot=snapshot, scope=scope, **context)
    cache = getattr(manager, "_akane_exposure_snapshot_memo", None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            setattr(manager, "_akane_exposure_snapshot_memo", cache)
        except Exception:
            return resolver(snapshot=snapshot, scope=scope, **context)
    key = digest({"snapshot": snapshot, "scope": scope, "context": context})
    cached = cache.get(key)
    if cached is not None:
        return deepcopy(cached)
    result = resolver(snapshot=snapshot, scope=scope, **context)
    if isinstance(result, dict) and result.get("ok"):
        if len(cache) >= _SNAPSHOT_MEMO_LIMIT:
            cache.pop(next(iter(cache)))
        cache[key] = deepcopy(result)
    return result


def freeze_for_projection(engine, selection, projection, *, plugin_blocks, profile_user_id, session_id, character_pack_id,
                          client_mode="", domain_profile_id="", authorization_profile_user_id="",
                          prompt_skill_sample: PromptSkillSample | None = None,
                          auto_promoted_tools: tuple[str, ...] = ()):
    """Resolve a durable baseline only on the actual MemCore authority path."""
    from .contracts import digest, scope_key
    inventory = selection.capability_catalog.revision if selection is not None else None
    snapshot = {"contracts": {}, "plugin_blocks": list(plugin_blocks)}
    if inventory is not None:
        snapshot["inventory"] = inventory
    # Text-only clients also receive plugin system blocks. Their empty native
    # partition must not establish an empty baseline for a tool-enabled client.
    scope = selection.capability_catalog.scope if selection is not None else digest({
        "prompt_only": scope_key(profile_user_id=profile_user_id, session_id=session_id,
            character_pack_id=character_pack_id, client_mode=client_mode, domain_profile_id=domain_profile_id,
            authorization_profile_user_id=authorization_profile_user_id)})
    if selection is not None:
        catalog = selection.capability_catalog
        if (catalog.profile_user_id, catalog.session_id) != (profile_user_id, session_id):
            # Authorization may use a parent conversation while the published
            # declaration belongs to a different memory namespace. Source IDs
            # are unique in the store, not just within that namespace.
            scope = digest({"catalog": scope, "memory": [profile_user_id, session_id, character_pack_id]})
    manager = getattr(engine, "memcore_manager", None)
    resolver = getattr(manager, "resolve_tool_exposure_snapshot", None)
    if not callable(resolver):
        return selection, tuple(plugin_blocks), {"ok": False, "reason": "tool_exposure_snapshot_unavailable"}
    context = dict(compaction_generation=int(projection["compaction_generation"]), profile_user_id=profile_user_id,
        session_id=session_id, character_pack_id=character_pack_id)
    result = _resolve_tool_exposure_snapshot(manager, snapshot=snapshot, scope=scope, context=context)
    if not result.get("ok"):
        return selection, tuple(plugin_blocks), result
    baseline = result["snapshot"]
    # Removing/changing a higher-priority plugin rule is an explicit safety
    # exception. New rules wait for compaction; revoked rules stop immediately.
    safe_blocks = tuple(block for block in baseline["plugin_blocks"] if block in plugin_blocks)
    revoked = len(safe_blocks) != len(baseline["plugin_blocks"])
    projected = None
    pending = list(plugin_blocks) != baseline["plugin_blocks"]
    memory_revoked = False
    if selection is not None:
        native = {"contracts": published_contracts(selection), "plugin_blocks": [],
                  "modes": dict(selection.exposure_modes), "inventory": inventory}
        result = _resolve_tool_exposure_snapshot(manager, snapshot=native,
            scope=native_exposure_scope(scope), context=context)
        if not result.get("ok"):
            return selection, safe_blocks, result
        published = result["snapshot"]
        contracts = deepcopy(published["contracts"])
        modes = published["modes"]
        if getattr(manager, "retrieval_mode", "hybrid") == "navigation":
            # An explicit startup capability change must also revoke durable
            # declarations from older hybrid turns. Other tools keep their
            # compaction-bound publication policy.
            memory_revoked = contracts.pop("retrieve_memory", None) is not None
            for name in ("browse_memory", "open_memory", "read_memory_timeline", "list_memory_conversations"):
                if name in contracts and name in native["contracts"]:
                    contracts[name] = native["contracts"][name]
        for name in auto_promoted_tools:
            if name in native["contracts"] and modes.get(name) != "resident":
                modes = {**modes, name: "resident"}
                contracts[name] = native["contracts"][name]
        projected = apply_published_contracts(apply_exposure_modes(selection, modes), contracts,
            prompt_skill_sample=prompt_skill_sample)
        pending = pending or digest(native) != digest({"contracts": contracts, "plugin_blocks": [], "modes": modes,
                                                      "inventory": inventory})
    return projected, safe_blocks, {"ok": True, "status": result["status"],
        "compaction_generation": result["compaction_generation"],
        "publication_source_id": result.get("publication_source_id"),
        "pending": pending, "system_revocation_exception": revoked,
        "memory_mode_revocation_exception": memory_revoked}


def route_invocation(raw_call, selection):
    """Convert a generic call to its real target before normalization and hooks."""
    if not _entry_allowed(selection, "capability_invoke"):
        return raw_call, selection
    return _route_target(raw_call, selection)


def route_capability_target(*, capability_id, arguments, selection, invocation_id="", background=None):
    """Route a program subcall through the same live catalog and frozen receipts.

    The caller owns the outer entry admission; this helper never widens the
    host execution ceiling and never permits recursive orchestration.
    """
    from ..protocol.names import canonical_tool_name
    from ..protocol.invocation import TOOL_INVOCATION_ID_FIELD
    if not isinstance(capability_id, str) or not capability_id.strip():
        raise ValueError("capability_id_required")
    if not isinstance(arguments, dict):
        raise ValueError("arguments_must_be_object")
    target = canonical_tool_name(capability_id)
    if target in CAPABILITY_DISCOVERY_TOOL_IDS or target == "capability_exec":
        raise ValueError("orchestration_recursive_entry")
    ceiling = getattr(selection, "execution_allowlist", None)
    if ceiling is not None and target not in ceiling:
        raise ValueError("capability_not_allowed")
    if getattr(selection, "capability_catalog", None) is None:
        raise ValueError("capability_catalog_unavailable")
    values = {"capability_id": target, "arguments": deepcopy(arguments)}
    if background is not None:
        if not isinstance(background, bool):
            raise ValueError("background_must_be_boolean")
        values["background"] = background
    raw = {"type": "capability_invoke", **values}
    if invocation_id:
        raw[TOOL_INVOCATION_ID_FIELD] = invocation_id
    return _route_target(raw, selection)


def _entry_allowed(selection, name):
    ceiling = getattr(selection, "execution_allowlist", None)
    return name in getattr(selection, "tool_names", ()) and (ceiling is None or name in ceiling)


def _route_target(raw_call, selection):
    from ..protocol.invocation import TOOL_MODEL_NAME_FIELD, TOOL_MODEL_ARGUMENTS_FIELD
    catalog = getattr(selection, "capability_catalog", None)
    if catalog is None:
        return raw_call, selection
    arguments = raw_call.get(TOOL_MODEL_ARGUMENTS_FIELD)
    if not isinstance(arguments, dict):
        arguments = {key: value for key, value in raw_call.items() if key != "type" and not key.startswith("_tool_")}
    target = arguments.get("capability_id")
    values = arguments.get("arguments")
    if not isinstance(target, str) or not target or not isinstance(values, dict):
        return raw_call, selection
    from ..protocol.names import canonical_tool_name
    target = canonical_tool_name(target)
    if target in CAPABILITY_DISCOVERY_TOOL_IDS:
        return raw_call, selection
    handler = catalog.current_handler(target)
    if handler is None:
        # Preserve the exact attempted target so the normal executor produces
        # a paired unavailable result, without inventing a ready handler.
        routed_selection = selection
    else:
        from .contracts import contract_snapshot
        snapshot = catalog.snapshot(target) or contract_snapshot(handler, scope=catalog.scope)
        resolved = dict(selection.resolved_handlers)
        resolved[target] = ContractBoundHandler(handler, snapshot, current_handler=catalog.current_handler,
                                                execution_bound=True)
        routed_selection = replace(selection, resolved_handlers=MappingProxyType(resolved),
                                   tool_names=tuple(dict.fromkeys((*selection.tool_names, target))))
    transport = {key: value for key, value in raw_call.items() if key.startswith("_tool_")}
    if "background" in arguments:
        if isinstance(arguments["background"], bool):
            transport["_tool_background"] = arguments["background"]
        else:
            transport["_tool_scheduling_error"] = "background_must_be_boolean"
    # The generic carrier has no device receipt of its own. Bind the routed
    # target to the host's frozen receipt, never to model-supplied metadata.
    from ..protocol.invocation import TOOL_EXECUTION_RECEIPT_FIELD
    transport.pop(TOOL_EXECUTION_RECEIPT_FIELD, None)
    receipt = getattr(selection, "execution_receipts", {}).get(target)
    if isinstance(receipt, Mapping):
        transport[TOOL_EXECUTION_RECEIPT_FIELD] = dict(receipt)
    # Native host tools historically use flat arguments; adapters retain their
    # opaque business object. The provider carrier always retains the outer call.
    from ..handlers.adapters import AdapterCapabilityToolHandler
    payload = {"arguments": deepcopy(values)} if isinstance(handler, AdapterCapabilityToolHandler) else deepcopy(values)
    return {**payload, "type": target, **transport,
            TOOL_MODEL_NAME_FIELD: "capability_invoke", TOOL_MODEL_ARGUMENTS_FIELD: deepcopy(arguments)}, routed_selection


def route_mcp_invocation(raw_call, selection):
    """Legacy server/tool coordinates translate into the shared contract route."""
    if not _entry_allowed(selection, "invoke_mcp"):
        return raw_call, selection
    from ..protocol.invocation import TOOL_MODEL_NAME_FIELD, TOOL_MODEL_ARGUMENTS_FIELD
    catalog = getattr(selection, "capability_catalog", None)
    if catalog is None:
        return raw_call, selection
    arguments = raw_call.get(TOOL_MODEL_ARGUMENTS_FIELD) or {
        key: value for key, value in raw_call.items() if key != "type" and not key.startswith("_tool_")}
    current = catalog.current()
    for name in current.capability_ids:
        adapter = getattr(current.handler(name), "adapter", None)
        if (getattr(adapter, "server_id", None) == arguments.get("server_id")
                and callable(getattr(adapter, "tool_name_for_capability", None))
                and adapter.tool_name_for_capability(name) == arguments.get("tool_name")):
            converted = {**raw_call, "type": "capability_invoke", TOOL_MODEL_ARGUMENTS_FIELD: {
                "capability_id": name, "arguments": arguments.get("arguments"),
                **({"background": arguments["background"]} if "background" in arguments else {})}}
            routed, selected = _route_target(converted, selection)
            routed[TOOL_MODEL_NAME_FIELD] = "invoke_mcp"
            routed[TOOL_MODEL_ARGUMENTS_FIELD] = deepcopy(arguments)
            return routed, selected
    return raw_call, selection
