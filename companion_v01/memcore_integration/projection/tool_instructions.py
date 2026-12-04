"""Generation-bounded, source-traceable tool instructions, separate from tool receipts.

[关系说明] ../docs/projection.md#instructions
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from ...conversation.private.scope import memory_scope
from ...skills.requested import normalize_requested_skills
from ..contracts import _PROMPT_CONTEXT_KIND_PREFIX

PREFIX = "prompt-context:tool-instructions:"
BOOKMARK_PREFIX = "prompt-context:memory-bookmark:"
OUTPUT_PROTOCOL_PREFIX = "prompt-context:output-protocol:"
GOAL_SNAPSHOT_PREFIX = "prompt-context:goal:"
CUSTOM_PROMPT_PREFIX = "prompt-context:workbench-preferences:"
KIND = f"{_PROMPT_CONTEXT_KIND_PREFIX}.tool_instructions"
BOOKMARK_KIND = f"{_PROMPT_CONTEXT_KIND_PREFIX}.memory_bookmark"
OUTPUT_PROTOCOL_KIND = f"{_PROMPT_CONTEXT_KIND_PREFIX}.output_protocol"
GOAL_SNAPSHOT_KIND = f"{_PROMPT_CONTEXT_KIND_PREFIX}.goal_snapshot"
_GOAL_TERMINAL_STATUSES = frozenset({"complete", "cancelled"})


def client_key(client_mode: str) -> str:
    return hashlib.sha256(str(client_mode or "").encode()).hexdigest()[:16]


def bookmark_scope_key(namespace) -> str:
    return hashlib.sha256(json.dumps([*namespace.hard_key(), namespace.conversation_id],
                                    separators=(",", ":")).encode()).hexdigest()[:24]


def instructions_visible(source_ids, *, generation: int, client_mode: str = "", bookmark_scope: str = "",
                         custom_prompt_scope: str = "") -> bool:
    """Only current-generation runtime context instructions; other evidence is untouched."""
    for source in source_ids:
        source = str(source)
        if source.startswith(CUSTOM_PROMPT_PREFIX):
            parts = source[len(CUSTOM_PROMPT_PREFIX):].split(":")
            if (client_mode != "desktop_pet" or not custom_prompt_scope or not bookmark_scope
                    or len(parts) != 4 or parts[:3] != [str(generation), bookmark_scope, custom_prompt_scope]):
                return False
            continue
        prefix = next(
            (
                value
                for value in (PREFIX, BOOKMARK_PREFIX, OUTPUT_PROTOCOL_PREFIX, GOAL_SNAPSHOT_PREFIX)
                if source.startswith(value)
            ),
            None,
        )
        if prefix is None:
            continue
        tail = source[len(prefix):].split(":")
        if prefix in {OUTPUT_PROTOCOL_PREFIX, GOAL_SNAPSHOT_PREFIX}:
            if len(tail) != 3 or tail[0] != str(generation) or not bookmark_scope or tail[1] != bookmark_scope or not tail[2]:
                return False
            continue
        if prefix == BOOKMARK_PREFIX:
            if len(tail) != 4 or not bookmark_scope or tail[2] != bookmark_scope:
                return False
        elif len(tail) != 3:
            return False
        if tail[0] != str(generation) or tail[1] != client_key(client_mode):
            return False
    return True


def _instruction_body(document: dict[str, Any]) -> str | None:
    """Validate a complete load package before publishing its single entry.

    Bundles are assembled only by the host loader, not supplied as tool arguments.
    Their final text is already rendered and budgeted; do not JSON-wrap it again.
    Legacy per-tool documents retain their existing representation.
    """
    if document.get("kind") == "workbench_skill_choice":
        try:
            skills = normalize_requested_skills(document.get("skills"))
        except ValueError:
            return None
        return "本次任务请使用所选技能：" + "、".join(skills) + "。" if skills else None
    if document.get("kind") == "capability_bundle":
        members = document.get("members")
        content = document.get("content")
        if not isinstance(members, list) or not members or not isinstance(content, str) or not content.strip():
            return None
        seen = set()
        for member in members:
            if not isinstance(member, dict):
                return None
            kind, identifier = member.get("kind"), member.get("id")
            if (kind not in {"tool", "skill"} or not isinstance(identifier, str) or not identifier.strip()
                    or not isinstance(member.get("revision"), str) or not member["revision"]
                    or not isinstance(member.get("content"), str) or not member["content"].strip()):
                return None
            key = (kind, identifier)
            if key in seen:
                return None
            seen.add(key)
            if member["content"] not in content:
                return None
        return content
    if not isinstance(document.get("input_schema"), dict):
        return None
    body = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return ("[工具调用说明快照｜当前压缩代次]\n" +
            "这是工具用法，不授予权限或保证工具可用。通过 capability_invoke 使用精确 ID；执行时仍核验当前契约。"
            "同一 ID 的较新快照替代此前说明；压缩后临时加载不自动续存。\n" + body)


class MemcoreToolInstructionsMixin:
    @memory_scope
    def append_memory_bookmark(self, *, conversation: str, memory_id: str, text: str, anchor_source_id: str,
                               client_mode: str, profile_user_id: str, session_id: str,
                               character_pack_id: str = "") -> str:
        """Write host-authorized evidence, not a tool result or an instruction grant."""
        system = self._get_system_or_none(operation="append_memory_bookmark", profile_user_id=profile_user_id,
                                          session_id=session_id, character_pack_id=character_pack_id)
        if system is None or not 0 < len(text) <= 1800:
            return "unavailable"
        with self._lock:
            namespace, store = system.namespace, system.store
            anchor = store.get_entry(namespace=namespace, source_id=anchor_source_id)
            if (anchor is None or not anchor.turn_id or anchor.origin.value != "user"
                    or anchor.turn_role.value != "stimulus"):
                return "anchor_required"
            turn = store.get_turn(namespace=namespace, turn_id=anchor.turn_id)
            if turn is None or turn.status.value != "open":
                return "anchor_required"
            generation = int(store.get_conversation_generations(namespace=namespace)[0])
            identity = json.dumps([conversation, memory_id], ensure_ascii=False, separators=(",", ":"))
            fingerprint = hashlib.sha256(identity.encode()).hexdigest()
            source_id = f"{BOOKMARK_PREFIX}{generation}:{client_key(client_mode)}:{bookmark_scope_key(namespace)}:{fingerprint}"
            if store.get_entry(namespace=namespace, source_id=source_id) is not None:
                return "already_visible"
            memcore = self._memcore_module
            system.append_entry(turn_id=anchor.turn_id, entry=memcore.TimelineEntryInput(
                source_id=source_id, kind=BOOKMARK_KIND, origin=memcore.EntryOrigin.ENVIRONMENT,
                turn_role=memcore.TurnRole.INTERMEDIATE, semantic_text=text, timestamp=int(time.time()),
                payload={"compaction_generation": generation, "client_mode": client_mode,
                         "anchor_source_id": anchor_source_id}, memory_metadata={},
                annotation_status=memcore.AnnotationStatus.UNANNOTATED,
                retrieval_policy=memcore.RetrievalPolicy.NEVER, retrieval_visibility=memcore.RetrievalVisibility.NEVER,
                semanticize=False, prompt_visible=True, trust=memcore.EntryTrust.UNTRUSTED_DATA,
                compatibility_role=KIND))
            return "published"

    @memory_scope
    def append_tool_instructions(self, *, documents: list[dict[str, Any]], anchor_source_id: str,
                                 client_mode: str = "", profile_user_id: str, session_id: str,
                                 character_pack_id: str = "") -> dict[str, Any]:
        """Called by the host after a complete tool batch, never by tool arguments.

        A unified load package is one document and therefore one append. Legacy
        multi-document callers still report partial results explicitly. Original
        timeline evidence remains after instructions leave the model projection.
        """
        system = self._get_system_or_none(operation="append_tool_instructions",
            profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id)
        if system is None:
            return {"ok": False, "status": "unavailable", "reason": self._reason, "items": []}
        items = []
        with self._lock:
            generation = int(system.store.get_conversation_generations(namespace=system.namespace)[0])
            visible = {entry.source_id for entry in system.store.list_prompt_visible_entries(namespace=system.namespace)}
            anchor = system.store.get_entry(namespace=system.namespace, source_id=anchor_source_id)
            if anchor is None or not anchor.turn_id:
                return {"ok": False, "status": "rejected", "reason": "tool_instruction_anchor_required", "items": []}
            turn = system.store.get_turn(namespace=system.namespace, turn_id=anchor.turn_id)
            if turn is None or str(turn.status.value) != "open":
                return {"ok": False, "status": "rejected", "reason": "tool_instruction_turn_not_open", "items": []}
            for document in documents:
                capability_id = str(document.get("capability_id") or "").strip()
                text = _instruction_body(document)
                if not capability_id or text is None:
                    items.append({"capability_id": capability_id, "status": "failed", "reason": "tool_instruction_invalid"})
                    continue
                body = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                fingerprint = hashlib.sha256(body.encode()).hexdigest()
                source_id = f"{PREFIX}{generation}:{client_key(client_mode)}:{fingerprint}"
                if source_id in visible:
                    items.append({"capability_id": capability_id, "status": "already_visible", "source_id": source_id,
                                  "fingerprint": fingerprint})
                    continue
                try:
                    memcore = self._memcore_module
                    system.append_entry(turn_id=anchor.turn_id, entry=memcore.TimelineEntryInput(
                        source_id=source_id, kind=KIND, origin=memcore.EntryOrigin.ENVIRONMENT,
                        turn_role=memcore.TurnRole.INTERMEDIATE, semantic_text=text, timestamp=int(time.time()),
                        payload={"capability_id": capability_id, "fingerprint": fingerprint,
                                 **({"loaded_capabilities": [
                                     {key: member[key] for key in ("kind", "id", "revision")}
                                     for member in document["members"]]}
                                    if document.get("kind") == "capability_bundle" else {}),
                                 "compaction_generation": generation, "client_mode": client_mode,
                                 "anchor_source_id": anchor_source_id},
                        memory_metadata={}, annotation_status=memcore.AnnotationStatus.UNANNOTATED,
                        retrieval_policy=memcore.RetrievalPolicy.NEVER, retrieval_visibility=memcore.RetrievalVisibility.NEVER,
                        semanticize=False, prompt_visible=True, trust=memcore.EntryTrust.TRUSTED_INSTRUCTION,
                        compatibility_role=KIND))
                    visible.add(source_id)
                    items.append({"capability_id": capability_id, "status": "loaded", "source_id": source_id,
                                  "fingerprint": fingerprint})
                except Exception as exc:
                    items.append({"capability_id": capability_id, "status": "failed", "reason": "tool_instruction_write_failed",
                                  "error_type": type(exc).__name__})
        failed = any(item["status"] == "failed" for item in items)
        return {"ok": not failed, "status": "partial" if failed else "ok", "items": items,
                "source_ids": [item["source_id"] for item in items if "source_id" in item],
                "compaction_generation": generation}

    @memory_scope
    def reconcile_output_protocol_snapshot(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        anchor_source_id: str,
        target_fingerprint: str,
        baseline_fingerprint: str,
        snapshot_text: str,
        protocol_mode: str = "",
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        """Anchor or switch the character output protocol once per `(namespace, compaction_generation)`.

        Protocol anchors are shared across `client_mode` within the same MemCore
        namespace (e.g. Desktop + QQ owner private chat share one assistant
        timeline) and isolated across namespaces by `bookmark_scope_key`.
        """
        operation = "reconcile_output_protocol_snapshot"
        target_fp = str(target_fingerprint or "").strip()
        baseline_fp = str(baseline_fingerprint or "").strip()
        body = str(snapshot_text or "").strip()
        if not target_fp or not body:
            return {
                **self._status(operation, False, "invalid", reason="output_protocol_snapshot_invalid"),
                "written": False,
            }
        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            return {
                **self._status(operation, False, "unavailable", reason=self._reason),
                "written": False,
                "ephemeral_snapshot": body if target_fp != baseline_fp else "",
            }

        from ...replies.streaming.markup import looks_like_character_markup

        with self._lock:
            namespace, store = system.namespace, system.store
            generation = int(store.get_conversation_generations(namespace=namespace)[0])
            scope_key = bookmark_scope_key(namespace)
            output_prefix = f"{OUTPUT_PROTOCOL_PREFIX}{generation}:{scope_key}:"
            visible_entries = list(store.list_prompt_visible_entries(namespace=namespace))

            latest_fingerprint: str | None = None
            max_seq = 0
            has_legacy_non_markup_assistant = False
            for entry in visible_entries:
                source = str(getattr(entry, "source_id", "") or "")
                if source.startswith(output_prefix):
                    seq_tail = source[len(output_prefix) :]
                    try:
                        seq_num = int(seq_tail)
                    except ValueError:
                        seq_num = 0
                    payload = getattr(entry, "payload", None) or {}
                    fp = str(payload.get("protocol_fingerprint") or "").strip()
                    if seq_num >= max_seq:
                        max_seq = seq_num
                        if fp:
                            latest_fingerprint = fp
                elif str(getattr(entry, "kind", "") or "") == "message.assistant":
                    payload = getattr(entry, "payload", None) or {}
                    raw_candidate = str(
                        getattr(entry, "provider_output_raw", None)
                        or payload.get("provider_output_raw")
                        or ""
                    ).strip()
                    if raw_candidate and not looks_like_character_markup(raw_candidate):
                        lowered = raw_candidate.lstrip().lower()
                        if lowered.startswith("{") or lowered.startswith("```json"):
                            has_legacy_non_markup_assistant = True

            if latest_fingerprint is not None:
                if latest_fingerprint == target_fp:
                    return {
                        **self._status(operation, True, "ok", reason="matches_anchor"),
                        "written": False,
                        "compaction_generation": generation,
                        "anchored_fingerprint": latest_fingerprint,
                    }
            else:
                if not has_legacy_non_markup_assistant and target_fp == baseline_fp:
                    return {
                        **self._status(operation, True, "ok", reason="matches_baseline"),
                        "written": False,
                        "compaction_generation": generation,
                        "anchored_fingerprint": baseline_fp,
                    }

            anchor_id = str(anchor_source_id or "").strip()
            anchor = store.get_entry(namespace=namespace, source_id=anchor_id) if anchor_id else None
            turn = (
                store.get_turn(namespace=namespace, turn_id=anchor.turn_id)
                if anchor is not None and anchor.turn_id
                else None
            )
            if anchor is None or turn is None or str(turn.status.value) != "open":
                return {
                    **self._status(operation, True, "ephemeral", reason="no_turn_anchor"),
                    "written": False,
                    "compaction_generation": generation,
                    "ephemeral_snapshot": body,
                }

            next_seq = max_seq + 1
            while store.get_entry(namespace=namespace, source_id=f"{output_prefix}{next_seq}") is not None:
                next_seq += 1
            source_id = f"{output_prefix}{next_seq}"
            try:
                memcore = self._memcore_module
                system.append_entry(
                    turn_id=anchor.turn_id,
                    entry=memcore.TimelineEntryInput(
                        source_id=source_id,
                        kind=OUTPUT_PROTOCOL_KIND,
                        origin=memcore.EntryOrigin.ENVIRONMENT,
                        turn_role=memcore.TurnRole.INTERMEDIATE,
                        semantic_text=body,
                        timestamp=int(time.time()),
                        payload={
                            "protocol_fingerprint": target_fp,
                            "protocol_mode": str(protocol_mode or "").strip(),
                            "seq": next_seq,
                            "compaction_generation": generation,
                            "scope_key": scope_key,
                            "anchor_source_id": anchor_id,
                        },
                        memory_metadata={},
                        annotation_status=memcore.AnnotationStatus.UNANNOTATED,
                        retrieval_policy=memcore.RetrievalPolicy.NEVER,
                        retrieval_visibility=memcore.RetrievalVisibility.NEVER,
                        semanticize=False,
                        prompt_visible=True,
                        trust=memcore.EntryTrust.TRUSTED_INSTRUCTION,
                        compatibility_role=KIND,
                    ),
                )
            except Exception as exc:
                return {
                    **self._status(
                        operation,
                        False,
                        "failed",
                        reason="output_protocol_write_failed",
                        error_type=type(exc).__name__,
                    ),
                    "written": False,
                    "ephemeral_snapshot": body,
                }

            return {
                **self._status(operation, True, "ok", reason="switched"),
                "written": True,
                "source_id": source_id,
                "seq": next_seq,
                "compaction_generation": generation,
                "anchored_fingerprint": target_fp,
            }

    @memory_scope
    def reconcile_goal_snapshot(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        anchor_source_id: str,
        goal_ref: str = "",
        revision: int = 0,
        status: str = "",
        content_hash: str = "",
        full_snapshot_text: str = "",
        status_delta_text: str = "",
        unavailable: bool = False,
        unavailable_text: str = "",
        character_pack_id: str = "",
    ) -> dict[str, Any]:
        """Reconcile the authoritative goal view once per `(namespace, compaction_generation)`.

        - New generation (or after stage-2 compaction): re-anchors full status + body
          only for non-terminal goals; terminal goals are skipped cleanly.
        - Same generation with body change or new non-terminal goal: appends one full
          merged snapshot.
        - Same generation with unchanged body (e.g. external pause/resume/cancel or
          terminal completion of the anchored goal): appends only a one-line status
          delta without repeating the goal body.
        - Stage-1 tool-card compaction does not advance `compaction_generation` and
          never folds `prompt-context:goal:*`, so no redundant re-injection happens.
        """
        operation = "reconcile_goal_snapshot"
        goal_id_ref = str(goal_ref or "").strip()
        goal_status = str(status or "").strip()
        goal_content_hash = str(content_hash or "").strip()
        full_body = str(full_snapshot_text or "").strip()
        delta_body = str(status_delta_text or "").strip()
        unavailable_body = str(unavailable_text or "").strip()
        is_terminal = goal_status in _GOAL_TERMINAL_STATUSES

        if not unavailable and not goal_id_ref:
            return {
                **self._status(operation, True, "ok", reason="no_goal"),
                "written": False,
            }
        if unavailable and not unavailable_body:
            return {
                **self._status(operation, False, "invalid", reason="goal_snapshot_invalid"),
                "written": False,
            }
        if not unavailable and (not goal_status or not full_body):
            return {
                **self._status(operation, False, "invalid", reason="goal_snapshot_invalid"),
                "written": False,
            }

        system = self._get_system_or_none(
            operation=operation,
            profile_user_id=profile_user_id,
            session_id=session_id,
            character_pack_id=character_pack_id,
        )
        if system is None:
            ephemeral = unavailable_body if unavailable else ("" if is_terminal else full_body)
            return {
                **self._status(operation, False, "unavailable", reason=self._reason),
                "written": False,
                "snapshot_kind": "unavailable" if unavailable else ("none" if is_terminal else "full"),
                "ephemeral_snapshot": ephemeral,
            }

        with self._lock:
            namespace, store = system.namespace, system.store
            generation = int(store.get_conversation_generations(namespace=namespace)[0])
            scope_key = bookmark_scope_key(namespace)
            goal_prefix = f"{GOAL_SNAPSHOT_PREFIX}{generation}:{scope_key}:"
            visible_entries = list(store.list_prompt_visible_entries(namespace=namespace))

            latest_payload: dict[str, Any] | None = None
            max_seq = 0
            for entry in visible_entries:
                source = str(getattr(entry, "source_id", "") or "")
                if not source.startswith(goal_prefix):
                    continue
                seq_tail = source[len(goal_prefix) :]
                try:
                    seq_num = int(seq_tail)
                except ValueError:
                    seq_num = 0
                payload = getattr(entry, "payload", None) or {}
                if seq_num >= max_seq:
                    max_seq = seq_num
                    latest_payload = dict(payload)

            if unavailable:
                if latest_payload is not None and str(latest_payload.get("snapshot_kind") or "") == "unavailable":
                    return {
                        **self._status(operation, True, "ok", reason="matches_anchor"),
                        "written": False,
                        "compaction_generation": generation,
                        "snapshot_kind": "unavailable",
                    }
                snapshot_kind = "unavailable"
                body = unavailable_body
                write_reason = "goal_unavailable"
            elif latest_payload is None:
                if is_terminal:
                    return {
                        **self._status(operation, True, "ok", reason="terminal_no_reanchor"),
                        "written": False,
                        "compaction_generation": generation,
                        "snapshot_kind": "none",
                    }
                snapshot_kind = "full"
                body = full_body
                write_reason = "anchored"
            else:
                latest_kind = str(latest_payload.get("snapshot_kind") or "")
                latest_goal = str(latest_payload.get("goal_id") or "")
                latest_rev = int(latest_payload.get("revision") or 0)
                latest_status = str(latest_payload.get("status") or "")
                latest_hash = str(latest_payload.get("content_hash") or "")

                if (
                    latest_kind in {"full", "status_delta"}
                    and latest_goal == goal_id_ref
                    and latest_rev == int(revision)
                    and latest_status == goal_status
                    and latest_hash == goal_content_hash
                ):
                    return {
                        **self._status(operation, True, "ok", reason="matches_anchor"),
                        "written": False,
                        "compaction_generation": generation,
                        "snapshot_kind": latest_kind,
                    }

                if is_terminal:
                    if latest_kind in {"full", "status_delta"} and latest_goal == goal_id_ref:
                        snapshot_kind = "status_delta"
                        body = delta_body or full_body
                        write_reason = "status_changed"
                    else:
                        return {
                            **self._status(operation, True, "ok", reason="terminal_no_reanchor"),
                            "written": False,
                            "compaction_generation": generation,
                            "snapshot_kind": "none",
                        }
                elif (
                    latest_kind in {"full", "status_delta"}
                    and latest_goal == goal_id_ref
                    and latest_hash == goal_content_hash
                ):
                    snapshot_kind = "status_delta"
                    body = delta_body or full_body
                    write_reason = "status_changed"
                else:
                    snapshot_kind = "full"
                    body = full_body
                    write_reason = "content_changed" if latest_goal == goal_id_ref else "anchored"

            anchor_id = str(anchor_source_id or "").strip()
            anchor = store.get_entry(namespace=namespace, source_id=anchor_id) if anchor_id else None
            turn = (
                store.get_turn(namespace=namespace, turn_id=anchor.turn_id)
                if anchor is not None and anchor.turn_id
                else None
            )
            if anchor is None or turn is None or str(turn.status.value) != "open":
                return {
                    **self._status(operation, True, "ephemeral", reason="no_turn_anchor"),
                    "written": False,
                    "compaction_generation": generation,
                    "snapshot_kind": snapshot_kind,
                    "ephemeral_snapshot": body,
                }

            next_seq = max_seq + 1
            while store.get_entry(namespace=namespace, source_id=f"{goal_prefix}{next_seq}") is not None:
                next_seq += 1
            source_id = f"{goal_prefix}{next_seq}"
            try:
                memcore = self._memcore_module
                system.append_entry(
                    turn_id=anchor.turn_id,
                    entry=memcore.TimelineEntryInput(
                        source_id=source_id,
                        kind=GOAL_SNAPSHOT_KIND,
                        origin=memcore.EntryOrigin.ENVIRONMENT,
                        turn_role=memcore.TurnRole.INTERMEDIATE,
                        semantic_text=body,
                        timestamp=int(time.time()),
                        payload={
                            "goal_id": "" if unavailable else goal_id_ref,
                            "revision": 0 if unavailable else int(revision),
                            "status": "unavailable" if unavailable else goal_status,
                            "content_hash": "" if unavailable else goal_content_hash,
                            "snapshot_kind": snapshot_kind,
                            "seq": next_seq,
                            "compaction_generation": generation,
                            "scope_key": scope_key,
                            "anchor_source_id": anchor_id,
                        },
                        memory_metadata={},
                        annotation_status=memcore.AnnotationStatus.UNANNOTATED,
                        retrieval_policy=memcore.RetrievalPolicy.NEVER,
                        retrieval_visibility=memcore.RetrievalVisibility.NEVER,
                        semanticize=False,
                        prompt_visible=True,
                        trust=memcore.EntryTrust.TRUSTED_INSTRUCTION,
                        compatibility_role=KIND,
                    ),
                )
            except Exception as exc:
                return {
                    **self._status(
                        operation,
                        False,
                        "failed",
                        reason="goal_snapshot_write_failed",
                        error_type=type(exc).__name__,
                    ),
                    "written": False,
                    "snapshot_kind": snapshot_kind,
                    "ephemeral_snapshot": body,
                }

            return {
                **self._status(operation, True, "ok", reason=write_reason),
                "written": True,
                "source_id": source_id,
                "seq": next_seq,
                "compaction_generation": generation,
                "snapshot_kind": snapshot_kind,
            }
