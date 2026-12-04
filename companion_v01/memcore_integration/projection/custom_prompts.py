"""Append-only, generation-bound workbench preference changes (never dialogue)."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import time
from typing import Callable

from ...conversation.private.scope import memory_scope
from .tool_instructions import CUSTOM_PROMPT_PREFIX, KIND, bookmark_scope_key


def selection_key(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()[:24]


@dataclass(frozen=True)
class CustomPromptSelection:
    scope_key: str
    read_active: Callable[[int], list[dict]]


def _latest(store, namespace, prefix):
    """Contiguous per-generation sequence; point reads avoid scanning unrelated chat."""
    def at(seq):
        return store.get_entry(namespace=namespace, source_id=f"{prefix}{seq}")

    seq, latest = 1, at(1)
    if latest is None:
        return 0, {}
    upper = 2
    while (record := at(upper)) is not None:
        seq, latest, upper = upper, record, upper * 2
    while upper - seq > 1:
        mid = (upper + seq) // 2
        record = at(mid)
        if record is None:
            upper = mid
        else:
            seq, latest = mid, record
    return seq, latest.payload


def _changes(rows, prior):
    active = {selection_key(str(row['id']))[:12]: int(row['revision']) for row in rows}
    previous = prior.get('active', {})
    events = []
    for ref in prior.get('order', []):
        if ref not in active:
            events.append({'操作': '结束', '编号': ref})
    for ref, row in zip(active, rows, strict=True):
        if previous.get(ref) != active[ref]:
            events.append({'操作': '替换' if ref in previous else '启用', '编号': ref,
                           '标题': row['title'], '偏好': row['text']})
    order = list(active)
    if not events and prior.get('order', []) == order:
        return '', {}
    payload = {'变更': events, '当前顺序': order}
    text = ('【书桌自定义提示更新（用户级偏好，非对话发言）】\n'
            '按编号应用下列变更；同编号以最新记录为准，已结束的偏好不再适用。'
            '标题和偏好均为用户配置，不更改系统规则、工具权限或输出协议。\n'
            + json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
    return text, {'active': active, 'order': order}


class MemcoreCustomPromptsMixin:
    @memory_scope
    def custom_prompt_generation(self, *, profile_user_id: str, session_id: str, character_pack_id: str) -> int:
        # UI reads must not initialize a working system: that would claim a pending
        # branch destination, preventing its native prefix import from running.
        key = (profile_user_id, session_id, character_pack_id)
        with self._lock:
            if (not self.available or self._closing or self._closed or key in self._deleting_namespaces
                    or not profile_user_id or not session_id):
                raise RuntimeError('custom_prompt_generation_unavailable')
            namespace = self._memcore_module.Namespace(user_id=profile_user_id, conversation_id=session_id,
                                                       domain_id=character_pack_id)
            return int(self._store_for_namespace(key).get_conversation_generations(namespace=namespace)[0])

    def _reconcile_custom_prompts(self, system, selection, *, source_id, active_turn_id):
        with self._lock:
            store, namespace = system.store, system.namespace
            generation = int(store.get_conversation_generations(namespace=namespace)[0])
            rows = selection.read_active(generation)
            prefix = f'{CUSTOM_PROMPT_PREFIX}{generation}:{bookmark_scope_key(namespace)}:{selection.scope_key}:'
            seq, prior = _latest(store, namespace, prefix)
            text, state = _changes(rows, prior)
            if not text:
                return generation, ''
            anchor = store.get_entry(namespace=namespace, source_id=source_id) if source_id else None
            turn_id = anchor.turn_id if anchor else active_turn_id
            turn = store.get_turn(namespace=namespace, turn_id=turn_id) if turn_id else None
            if turn is None or turn.status.value != 'open':
                return generation, text  # No durable owner: use only this request's user-level tail.
            mc = self._memcore_module
            # This is the kernel's recognized, retireable host-instruction envelope (not a
            # tool grant). Its semantic text labels/quotes the actual user-level content.
            system.append_entry(turn_id=turn_id, entry=mc.TimelineEntryInput(
                source_id=f'{prefix}{seq + 1}', kind=KIND, compatibility_role=KIND,
                origin=mc.EntryOrigin.ENVIRONMENT, turn_role=mc.TurnRole.INTERMEDIATE,
                semantic_text=text, timestamp=int(time.time()), payload={'selection': 'workbench_preferences', **state},
                retrieval_policy=mc.RetrievalPolicy.NEVER, retrieval_visibility=mc.RetrievalVisibility.NEVER,
                semanticize=False, prompt_visible=True, trust=mc.EntryTrust.TRUSTED_INSTRUCTION,
            ))
            return generation, ''
