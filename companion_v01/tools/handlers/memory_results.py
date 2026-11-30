"""Prepare retrieve_memory tool results and existing model feedback."""


from __future__ import annotations

import json
from typing import Any

from capcore import CapabilityResult

import config
from companion_v01.tools.contracts import ToolExecutionResult, ToolFollowupEnvelope

from ...memcore_integration.projection.sources import collect_visible_context_source_ids
from ...text_utils import normalize_text
from ..protocol.memory_references import MemoryModelReferences


def _memory_read_error(tool: str, error: dict[str, Any], *, context: Any = None) -> ToolExecutionResult:
    status = str(error.get("status") or "forbidden")
    reason = str(error.get("reason") or status)
    feedback = f"记忆读取失败：status={status}；reason={reason}。"
    capability_result = None
    if getattr(context, "result_consumer", "model") == "program":
        payload = {"ok": False, "status": status, "reason": reason}
        capability_result = CapabilityResult(
            is_error=True,
            status=status,
            reason=reason,
            content=payload,
        )
    return ToolExecutionResult(
        tool_type=tool,
        capability_result=capability_result,
        followup_context=feedback,
        followup_envelope=ToolFollowupEnvelope(
            content=feedback, producer_bounded=True, complete=True,
            diagnostics={"status": status, "reason": reason},
        ),
        state_updates={"memory_retrieval": {"status": status, "reason": reason, "backend": "memcore"}},
    )

def execute_retrieve_memory_tool(
    engine: Any,
    *,
    call: dict[str, Any],
    context: Any,
) -> ToolExecutionResult:
    policy = getattr(engine, "memory_read_policy", None)
    references = MemoryModelReferences(getattr(engine, "job_store", None), context, read_policy=policy)
    try:
        call = references.resolve_call(call, tool="retrieve_memory")
    except ValueError as error:
        return _memory_read_error("retrieve_memory", {"status": "unknown", "reason": str(error)}, context=context)
    target = None
    if policy is not None:
        target, normalized_call, error = policy.prepare(context=context, call=call, tool="retrieve_memory")
        if error is not None:
            return _memory_read_error("retrieve_memory", error, context=context)
        call = normalized_call
    elif "cross_conversation" in call or call.get("conversation", "current") != "current":
        return _memory_read_error("retrieve_memory", {"status": "forbidden", "reason": "forbidden"}, context=context)
    query = normalize_text(str(call.get("query") or "")).strip()
    entity_anchors = [str(item).strip() for item in list(call.get("entity_anchors") or []) if str(item).strip()]
    topic_terms = [str(item).strip() for item in list(call.get("topic_terms") or []) if str(item).strip()]
    time_hint = call.get("time_hint") if isinstance(call.get("time_hint"), dict) else None
    source_layers = [str(item).strip() for item in list(call.get("source_layers") or []) if str(item).strip()]
    memory_facets = [str(item).strip() for item in list(call.get("memory_facets") or []) if str(item).strip()]
    about_roles = [str(item).strip() for item in list(call.get("about_roles") or []) if str(item).strip()]
    within_memory_id = str(call.get("within_memory_id") or "").strip()
    include_explicit = call.get("include_explicit") is True
    kind_patterns = [str(item).strip() for item in list(call.get("kind_patterns") or []) if str(item).strip()]
    current_user_record = (
        engine.store.get_message_by_source_id(context.current_user_source_id)
        if str(context.current_user_source_id or "").strip()
        else None
    )
    original_query = str((current_user_record or {}).get("content") or query)
    character_pack_id = str(getattr(context, "character_pack_id", "") or "").strip()
    extra_excludes = []
    visual_payload = context.visual_payload if isinstance(context.visual_payload, dict) else {}
    raw_extra_excludes = visual_payload.get("_memory_retrieval_exclude_source_ids")
    if isinstance(raw_extra_excludes, list):
        extra_excludes = [str(item).strip() for item in raw_extra_excludes if str(item).strip()]
    memcore_read_payload: dict[str, Any] | None = None
    exclude_source_ids = collect_visible_context_source_ids(
        recent_raw=[],
        recent_episodic_summaries=[],
        recent_semantic_summaries=[],
        extra_source_ids=[context.current_user_source_id, *extra_excludes],
    )
    memcore_read_payload = execute_memcore_retrieve_memory(
        engine,
        context=context,
        target=target,
        current_user_record=current_user_record,
        query=query,
        entity_anchors=entity_anchors,
        topic_terms=topic_terms,
        time_hint=time_hint,
        source_layers=source_layers,
        memory_facets=memory_facets,
        about_roles=about_roles,
        within_memory_id=within_memory_id,
        exclude_source_ids=exclude_source_ids,
        include_explicit=include_explicit,
        kind_patterns=kind_patterns,
    )
    if policy is not None and target is not None:
        memcore_read_payload = policy.project(
            context=context, target=target, tool="retrieve_memory", result=memcore_read_payload,
        )
    if memcore_read_payload.get("ok"):
        snippets = [str(item).strip() for item in memcore_read_payload.get("snippets", []) if str(item).strip()]
        return _build_retrieve_memory_tool_result(
            query=query,
            entity_anchors=entity_anchors,
            topic_terms=topic_terms,
            time_hint=time_hint,
            source_layers=source_layers,
            memory_facets=memory_facets,
            about_roles=about_roles,
            within_memory_id=within_memory_id,
            snippets=snippets,
            retrieval_result=_build_memcore_retrieval_result(
                snippets=snippets,
                time_hint=time_hint,
                source_layers=source_layers,
                memory_facets=memory_facets,
                about_roles=about_roles,
                memcore_payload=memcore_read_payload,
            ),
            retrieval_backend="memcore",
            memcore_read=_sanitize_memcore_read_state(memcore_read_payload),
            retrieval_diagnostics=_build_memcore_retrieval_diagnostics(memcore_read_payload),
            model_references=references if references.store is not None else None,
            result_consumer=str(getattr(context, "result_consumer", "model") or "model"),
        )
    return _build_retrieve_memory_tool_result(
        query=query,
        entity_anchors=entity_anchors,
        topic_terms=topic_terms,
        time_hint=time_hint,
        source_layers=source_layers,
        memory_facets=memory_facets,
        about_roles=about_roles,
        within_memory_id=within_memory_id,
        snippets=[],
        retrieval_result=_build_memcore_retrieval_result(
            snippets=[],
            time_hint=time_hint,
            source_layers=source_layers,
            memory_facets=memory_facets,
            about_roles=about_roles,
            memcore_payload=memcore_read_payload,
        ),
        retrieval_backend="memcore",
        memcore_read=_sanitize_memcore_read_state(memcore_read_payload),
        retrieval_diagnostics=_build_memcore_retrieval_diagnostics(memcore_read_payload),
        model_references=references if references.store is not None else None,
        result_consumer=str(getattr(context, "result_consumer", "model") or "model"),
    )

def _build_retrieve_memory_tool_result(
    *,
    query: str,
    entity_anchors: list[str],
    topic_terms: list[str],
    time_hint: dict[str, Any] | None,
    source_layers: list[str],
    memory_facets: list[str],
    about_roles: list[str],
    within_memory_id: str,
    snippets: list[str],
    retrieval_result: dict[str, Any],
    retrieval_backend: str,
    memcore_read: dict[str, Any] | None = None,
    retrieval_diagnostics: dict[str, Any] | None = None,
    verifier_output: dict[str, Any] | None = None,
    verifier_timing: dict[str, Any] | None = None,
    model_references: MemoryModelReferences | None = None,
    result_consumer: str = "model",
) -> ToolExecutionResult:
    navigation = _memcore_retrieval_navigation(memcore_read)
    conversation = str((memcore_read or {}).get("conversation") or "current")
    display_navigation = (model_references.present({"navigation": navigation, "conversation": conversation},
                          tool="retrieve_memory")["navigation"] if model_references is not None else navigation)
    navigation_by_index: dict[int, dict[str, Any]] = {}
    for item in display_navigation:
        try:
            match_index = int(item.get("match_index") or 0)
        except (TypeError, ValueError):
            continue
        if match_index > 0:
            navigation_by_index[match_index] = item
    read_payload = memcore_read if isinstance(memcore_read, dict) else {}
    raw_anchors = [item for item in display_navigation if str(item.get("layer") or "") == "raw"]
    retrieval_status = str(read_payload.get("retrieval_status") or "").strip()
    if not retrieval_status:
        retrieval_status = (
            "found" if snippets else ("empty" if read_payload.get("ok") else str(read_payload.get("status") or ""))
        )
    candidate_counts = {
        str(key): int(value or 0) for key, value in dict(read_payload.get("candidate_counts") or {}).items()
    }
    candidate_text = ", ".join(f"{key}={value}" for key, value in candidate_counts.items()) or "未提供"
    lineage_scope = dict(read_payload.get("lineage_scope") or {})
    scoped_memory_id = str(lineage_scope.get("within_memory_id") or within_memory_id or "").strip()
    if scoped_memory_id and model_references is not None:
        scoped_memory_id = model_references.memory_id(scoped_memory_id, conversation=conversation)
    if scoped_memory_id:
        scope_text = (
            f"仅限 memory_id={scoped_memory_id} 的精确来源；"
            f"scope_status={str(lineage_scope.get('status') or 'requested')}；"
            f"source_candidates={int(lineage_scope.get('candidate_source_count') or 0)}"
        )
    else:
        scope_text = "当前授权记忆范围（未限定 within_memory_id）"
    truncated = bool(read_payload.get("truncated"))
    omitted_match_count = int(read_payload.get("omitted_match_count") or 0)
    conversation = str(read_payload.get("conversation") or "")
    provenance = {
        "conversation": conversation,
        "source_label": str(read_payload.get("source_label") or ""),
        "navigation": [{key: value for key, value in item.items() if key in {
            "memory_id", "source_id", "time", "timestamp", "match_index", "layer"
        } or key == "turn_id" and model_references is None} for item in display_navigation],
    } if conversation else {}
    status_lines = [
        "【MemCore 语义检索状态】",
        f"- status={retrieval_status or 'unknown'}；returned={len(snippets)}",
        f"- scope={scope_text}",
        f"- pre-score candidates: {candidate_text}",
    ]
    if provenance:
        status_lines.insert(1, json.dumps(provenance, ensure_ascii=False, separators=(",", ":")))
    if bool(read_payload.get("entity_filter_relaxed")):
        status_lines.append("- entity filter: 严格实体候选为零后，仅实体条件被显式放宽；其余过滤仍生效。")
    if truncated:
        status_lines.append(f"- result coverage: partial；omitted_match_count={omitted_match_count}")
    elif snippets:
        status_lines.append("- result coverage: 本次返回 raw-first 排名靠前的完整命中单元，不代表全库只有这些记录。")
    cleaned_snippets: list[str] = []
    if snippets:
        rendered_hits: list[str] = []
        for index, snippet in enumerate(snippets, start=1):
            nav = navigation_by_index.get(index, {})
            layer = str(nav.get("layer") or "").strip()
            memory_id = str(nav.get("memory_id") or "").strip()
            source_id = str(nav.get("source_id") or "").strip()
            attributes = [f"命中 {index}", layer or "layer=unknown"]
            if memory_id and not provenance:
                attributes.append(f"memory_id={memory_id}")
            elif source_id and not provenance:
                attributes.append(f"source_id={source_id}")
            time_label = _memory_navigation_time_label(nav)
            if time_label and not provenance:
                attributes.append(f"time={time_label}")
            heading = "【" + "｜".join(attributes) + "】"
            # Package-rendered summaries retain an ID for standalone context.
            # Here the same selected ID is already in trusted navigation.
            if memory_id and layer in {"summary", "semantic_summary"}:
                original = next((item for item in navigation if item.get("match_index") == index), nav)
                id_line = "memory_id: " + json.dumps(str(original.get("memory_id") or memory_id), ensure_ascii=False)
                summary_prefix = "【摘要回忆】" if layer == "summary" else "【长期语义记忆】"
                if snippet.startswith(summary_prefix) and snippet.endswith("\n" + id_line):
                    snippet = snippet[: -(len(id_line) + 1)]
            cleaned_snippets.append(snippet)
            rendered_hits.append(f"{heading}\n{snippet}")
        followup_context = (
            "\n".join(status_lines)
            + "\n\n下面是可能回答当前问题的真实记忆片段：\n"
            + "\n\n".join(rendered_hits)
            + (
                "\n\n可用于 read_memory_timeline 邻近完整 turn 扩窗的 raw 锚点：\n"
                + "\n".join(
                    "- "
                    + " ".join(
                        part
                        for part in (
                            f"source_id={str(item.get('source_id') or '')}",
                            f"turn_id={str(item.get('turn_id') or '-')}" if model_references is None else "",
                            f"time={_memory_navigation_time_label(item) or str(item.get('timestamp') or '-')}",
                        )
                        if part
                    )
                    for item in raw_anchors
                )
                if raw_anchors and not provenance
                else ""
            )
        )
    else:
        if read_payload and not bool(read_payload.get("ok")):
            reason = str(read_payload.get("reason") or "memory_read_failed")
            followup_context = (
                "\n".join(status_lines) + f"\n\n这次记忆读取没有成功完成，reason={reason}。"
                "这是读取失败，不等于历史中没有记录；请说明目前无法可靠核实，不要编造。"
            )
        else:
            followup_context = (
                "\n".join(status_lines)
                + "\n\n"
                + EMPTY_RETRIEVAL_FOLLOWUP_GUIDANCE
            )
    memory_retrieval_state = {
        "tool_call": {
            "query": query,
            "entity_anchors": entity_anchors,
            "topic_terms": topic_terms,
            "time_hint": time_hint or {},
            "source_layers": source_layers,
            "memory_facets": memory_facets,
            "about_roles": about_roles,
            "within_memory_id": within_memory_id,
        },
        "retrieval_result": retrieval_result,
        "retrieval_backend": retrieval_backend,
        "confirmed_snippets": snippets,
    }
    if retrieval_diagnostics is not None:
        memory_retrieval_state["retrieval_diagnostics"] = retrieval_diagnostics
    if verifier_output is not None:
        memory_retrieval_state["verifier_output"] = verifier_output
    if verifier_timing is not None:
        memory_retrieval_state["verifier_timing"] = verifier_timing
    if memcore_read is not None:
        memory_retrieval_state["memcore_read"] = memcore_read
    followup_envelope = None
    if retrieval_backend == "memcore" and memcore_read is not None:
        followup_envelope = ToolFollowupEnvelope(
            content=followup_context,
            producer_bounded=True,
            complete=not truncated,
            continuation=(
                {
                    "action": "refine_retrieve_memory",
                    "omitted_match_count": omitted_match_count,
                }
                if truncated
                else None
            ),
            diagnostics={
                "retrieval_status": retrieval_status,
                "returned_match_count": len(snippets),
                "candidate_counts": candidate_counts,
                "lineage_scope": lineage_scope,
            },
        )
    capability_result = None
    if result_consumer == "program":
        program_navigation = (
            list(provenance.get("navigation") or [])
            if provenance
            else [
                {
                    key: value
                    for key, value in item.items()
                    if key in {"memory_id", "source_id", "time", "timestamp", "match_index", "layer"}
                    or (key == "turn_id" and model_references is None)
                }
                for item in display_navigation
            ]
        )
        nav_for_program = {
            int(item["match_index"]): item
            for item in program_navigation
            if isinstance(item, dict) and item.get("match_index")
        }
        program_hits: list[dict[str, Any]] = []
        for index, clean_snippet in enumerate(cleaned_snippets, start=1):
            nav = dict(nav_for_program.get(index) or {})
            hit: dict[str, Any] = {"match_index": index, "snippet": clean_snippet}
            for key in ("layer", "memory_id", "source_id", "time", "timestamp"):
                if key in nav and nav[key] not in (None, ""):
                    hit[key] = nav[key]
            program_hits.append(hit)
        is_ok = bool(read_payload.get("ok", True)) if read_payload else True
        cap_status = (
            str(retrieval_status or "ok")
            if is_ok
            else str(read_payload.get("status") or retrieval_status or "failed")
        )
        cap_reason = str(read_payload.get("reason") or ("" if is_ok else "memory_read_failed"))
        program_payload: dict[str, Any] = {
            "ok": is_ok,
            "status": cap_status,
            "reason": cap_reason,
            "conversation": conversation or "current",
            "source_label": str(read_payload.get("source_label") or ""),
            "within_memory_id": scoped_memory_id,
            "returned_match_count": len(program_hits),
            "truncated": truncated,
            "omitted_match_count": omitted_match_count,
            "entity_filter_relaxed": bool(read_payload.get("entity_filter_relaxed")),
            "candidate_counts": candidate_counts,
            "navigation": program_navigation,
            "hits": program_hits,
        }
        capability_result = (
            CapabilityResult(
                is_error=False,
                status="ok",
                reason=cap_reason,
                content=program_payload,
                value=program_payload,
            )
            if is_ok
            else CapabilityResult(
                is_error=True,
                status=cap_status,
                reason=cap_reason,
                content=program_payload,
            )
        )
    return ToolExecutionResult(
        tool_type="retrieve_memory",
        raw_turns=[],
        stream_events=[],
        followup_context=followup_context,
        followup_envelope=followup_envelope,
        capability_result=capability_result,
        state_updates={"memory_retrieval": memory_retrieval_state},
        trace_receipt=(
            dict((memcore_read or {}).get("receipt") or {})
            if isinstance((memcore_read or {}).get("receipt"), dict)
            else None
        ),
    )

def _memcore_retrieval_navigation(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Preserve package navigation, with a compatibility projection for older payloads."""

    if not isinstance(payload, dict):
        return []
    provided = [dict(item) for item in list(payload.get("navigation") or []) if isinstance(item, dict)]
    if provided:
        return provided
    out: list[dict[str, Any]] = []
    for index, match in enumerate(list(payload.get("matches") or []), start=1):
        if not isinstance(match, dict):
            continue
        source_id = str(match.get("source_id") or "").strip()
        if not source_id:
            continue
        layer = str(match.get("layer") or "raw").strip() or "raw"
        item: dict[str, Any] = {"match_index": index, "layer": layer}
        if layer in {"summary", "semantic_summary"}:
            item["memory_id"] = source_id
        else:
            item["source_id"] = source_id
            turn_id = str(match.get("turn_id") or "").strip()
            if turn_id:
                item["turn_id"] = turn_id
            try:
                timestamp = int(match.get("timestamp") or 0)
            except (TypeError, ValueError):
                timestamp = 0
            if timestamp > 0:
                item["timestamp"] = timestamp
        time_metadata = match.get("time")
        if isinstance(time_metadata, dict) and time_metadata:
            item["time"] = dict(time_metadata)
        out.append(item)
    return out

def _memory_navigation_time_label(item: dict[str, Any]) -> str:
    time_metadata = item.get("time") if isinstance(item.get("time"), dict) else {}
    at = str(time_metadata.get("at") or "").strip()
    if at:
        return at
    start_at = str(time_metadata.get("start_at") or "").strip()
    end_at = str(time_metadata.get("end_at") or "").strip()
    if start_at and end_at:
        return f"{start_at} -> {end_at}"
    if start_at or end_at:
        return start_at or end_at
    timestamp = item.get("timestamp")
    try:
        return str(int(timestamp)) if int(timestamp or 0) > 0 else ""
    except (TypeError, ValueError):
        return ""

def _memory_backend() -> str:
    backend = str(getattr(config, "MEMORY_BACKEND", "memcore") or "memcore").strip().lower()
    return backend if backend in {"legacy", "dual", "memcore"} else "memcore"

def execute_memcore_retrieve_memory(
    engine: Any,
    *,
    context: Any,
    target: Any = None,
    current_user_record: dict[str, Any] | None,
    query: str,
    entity_anchors: list[str],
    topic_terms: list[str],
    time_hint: dict[str, Any] | None,
    source_layers: list[str],
    memory_facets: list[str],
    about_roles: list[str],
    within_memory_id: str,
    exclude_source_ids: list[str],
    include_explicit: bool = False,
    kind_patterns: list[str] | None = None,
) -> dict[str, Any]:
    manager = getattr(engine, "memcore_manager", None)
    if manager is None or not getattr(manager, "enabled", False):
        return {
            "operation": "retrieve_memory",
            "ok": False,
            "status": "unavailable",
            "reason": "memcore_manager_not_enabled",
            "snippet_count": 0,
            "snippet_hashes": [],
            "snippets": [],
        }
    if not getattr(manager, "available", False):
        status = manager.status() if hasattr(manager, "status") else {}
        return {
            "operation": "retrieve_memory",
            "ok": False,
            "status": "unavailable",
            "reason": str((status or {}).get("reason") or "memcore_unavailable"),
            "snippet_count": 0,
            "snippet_hashes": [],
            "snippets": [],
        }
    try:
        return manager.retrieve_memory(
            profile_user_id=target.profile_user_id if target is not None else context.memory_coordinates["profile_user_id"],
            session_id=target.session_id if target is not None else context.memory_coordinates["session_id"],
            character_pack_id=target.character_pack_id if target is not None else context.memory_coordinates["character_pack_id"],
            current_user_record=current_user_record,
            query=query,
            entity_anchors=entity_anchors,
            topic_terms=topic_terms,
            time_hint=time_hint,
            source_layers=source_layers,
            memory_facets=memory_facets,
            about_roles=about_roles,
            within_memory_id=within_memory_id,
            exclude_source_ids=exclude_source_ids,
            include_explicit=include_explicit,
            kind_patterns=list(kind_patterns or []),
            external_target=bool(target is not None and target.external),
        )
    except Exception as exc:
        return {
            "operation": "retrieve_memory",
            "ok": False,
            "status": "failed",
            "reason": str(exc) or exc.__class__.__name__,
            "snippet_count": 0,
            "snippet_hashes": [],
            "snippets": [],
        }

def _sanitize_memcore_read_state(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None:
        return None
    out = dict(payload)
    out.pop("snippets", None)
    return out

def _build_memcore_retrieval_result(
    *,
    snippets: list[str],
    time_hint: dict[str, Any] | None,
    source_layers: list[str],
    memory_facets: list[str],
    about_roles: list[str],
    memcore_payload: dict[str, Any],
) -> dict[str, Any]:
    hint = time_hint if isinstance(time_hint, dict) else {}
    candidate_counts = {
        str(key): int(value or 0) for key, value in dict(memcore_payload.get("candidate_counts") or {}).items()
    }
    return {
        "backend": "memcore",
        "filtered_candidate_count": sum(value for key, value in candidate_counts.items() if key.endswith("_effective")),
        "returned_match_count": len(snippets),
        "time_filter": {
            "date_label": hint.get("date_label"),
            "time_of_day": hint.get("time_of_day"),
            "relative_time": hint.get("relative_time"),
            "matched": bool(hint),
        },
        "precision_filters": {
            "source_layers": list(source_layers),
            "memory_facets": list(memory_facets),
            "about_roles": list(about_roles),
            "effective_filters": dict(memcore_payload.get("effective_filters") or {}),
            "candidate_counts": candidate_counts,
            "entity_filter_relaxed": bool(memcore_payload.get("entity_filter_relaxed")),
            "lineage_scope": dict(memcore_payload.get("lineage_scope") or {}),
        },
        "fused_hits": list(memcore_payload.get("matches") or []),
        "memory_snippets": list(snippets),
    }

def _build_memcore_retrieval_diagnostics(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "retrieval_status": str(payload.get("retrieval_status") or payload.get("status") or ""),
        "effective_filters": dict(payload.get("effective_filters") or {}),
        "candidate_counts": dict(payload.get("candidate_counts") or {}),
        "lineage_scope": dict(payload.get("lineage_scope") or {}),
        "returned_match_count": int(payload.get("returned_match_count") or payload.get("snippet_count") or 0),
        "entity_filter_relaxed": bool(payload.get("entity_filter_relaxed")),
        "relaxation_steps": list(payload.get("relaxation_steps") or []),
        "truncated": bool(payload.get("truncated")),
        "omitted_match_count": int(payload.get("omitted_match_count") or 0),
        "latency_ms": int(payload.get("latency_ms") or 0),
    }

EMPTY_RETRIEVAL_FOLLOWUP_GUIDANCE = (
    "本次检索没有新增匹配；当前可见对话和已有结果仍可作为证据。"
    "证据不足且有明确时段线索时，用 read_memory_timeline 核对原文；"
    "过滤条件可能漏掉记录，空结果不能证明事情没有发生。仍无证据时说明无法确认。"
)
