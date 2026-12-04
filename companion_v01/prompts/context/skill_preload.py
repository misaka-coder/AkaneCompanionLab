"""Publish explicitly selected workbench Skills before reading model history."""
from __future__ import annotations

import logging

from ...skills.requested import WORKBENCH_REQUESTED_SKILLS
from ...tools.exposure.discovery import CAPABILITY_DISCOVERY_TOOL_IDS
from ...tools.protocol.names import canonical_tool_name
from .memory_projection import _memory_backend
from .tool_context import ToolContext

logger = logging.getLogger("akane.workbench")

def publish_requested_skills(engine, request, environment) -> None:
    state = request.request_projection_state
    if not state or state.get("_workbench_skill_preload_outcomes") is not None:
        return
    names = state[WORKBENCH_REQUESTED_SKILLS]
    outcomes = state["_workbench_skill_preload_outcomes"] = []

    def record(name, status, reason=""):
        outcomes.append({"name": name, "status": status, "reason": reason})
        # This records publication, not proof that an external provider read it.
        logger.info("workbench_skill_preload name=%s publication=%s reason=%s", name, status, reason)

    def skip_all(reason):
        for name in names:
            record(name, "skipped", reason)

    if not names:
        return
    manager = getattr(engine, "memcore_manager", None)
    if (_memory_backend() != "memcore" or manager is None or request.current_input_transient
            or not request.current_user_source_id or not state.get("current_memcore_turn_id")):
        skip_all("writable_memory_anchor_required")
        return
    if not environment.effective_allow_tool_call:
        skip_all("tool_calls_unavailable")
        return

    try:
        selection = ToolContext.resolve_current_selection(engine, request, environment)
        if selection is None or selection.capability_catalog is None:
            skip_all("capability_catalog_unavailable")
            return
        catalog = selection.capability_catalog.current()
        allowlist = selection.execution_allowlist
        ready = {canonical_tool_name(name) for name in selection.tool_names}
        if allowlist is not None:
            ready.intersection_update(allowlist)
        if (not ready.intersection({"load_skill", "capability_load"}) or
                (allowlist is not None and "load_skill" not in allowlist)):
            skip_all("skill_loader_unavailable")
            return
        budget, reason = catalog.load_budget()
        if budget is None:
            skip_all(reason)
            return
        admitted_discovery = frozenset(ready & CAPABILITY_DISCOVERY_TOOL_IDS)
    except Exception as exc:
        skip_all(f"capability_resolution_{type(exc).__name__}")
        return

    # No published native contract has been read yet. Use the conservative
    # loader path and include real dependency interfaces rather than assuming
    # that a desired resident tool was actually declared on the wire.
    remaining = budget
    for name in names:
        try:
            result = catalog.load([f"skill:{name}"], execution_allowlist=allowlist,
                                  discovery_tool_ids=admitted_discovery, load_max_bytes=budget)
            if result["status"] != "ok":
                record(name, "skipped", result["reason"])
                continue
            if result["bundle_bytes"] > remaining:
                record(name, "skipped", "capability_load_budget_exceeded")
                continue
            receipt = manager.append_tool_instructions(
                documents=result["documents"], anchor_source_id=request.current_user_source_id,
                client_mode=environment.client_context.effective_mode.value,
                profile_user_id=request.profile_user_id, session_id=request.session_id,
                character_pack_id=request.character_pack_id,
            )
            item = next(iter(receipt.get("items") or []), {})
            if receipt.get("ok") and item.get("status") in {"loaded", "already_visible"}:
                if item["status"] == "loaded":
                    remaining -= result["bundle_bytes"]
                record(name, item["status"])
            else:
                record(name, "skipped", item.get("reason") or receipt.get("reason") or "instruction_not_published")
        except Exception as exc:
            record(name, "skipped", f"skill_preload_{type(exc).__name__}")

    # The manual is deduplicated per generation. The user's choice, however,
    # belongs to this input, including when the same manual is already visible.
    selected = [item["name"] for item in outcomes if item["status"] in {"loaded", "already_visible"}]
    if not selected:
        return
    try:
        receipt = manager.append_tool_instructions(
            documents=[{"kind": "workbench_skill_choice", "capability_id": "workbench:skill-choice",
                        "anchor": request.current_user_source_id, "skills": selected}],
            anchor_source_id=request.current_user_source_id, client_mode=environment.client_context.effective_mode.value,
            profile_user_id=request.profile_user_id, session_id=request.session_id, character_pack_id=request.character_pack_id,
        )
    except Exception as exc:
        logger.warning("workbench_skill_choice not published: %s", type(exc).__name__)
        return
    if not receipt.get("ok"):
        logger.warning("workbench_skill_choice not published: %s", receipt.get("reason") or receipt.get("status"))
