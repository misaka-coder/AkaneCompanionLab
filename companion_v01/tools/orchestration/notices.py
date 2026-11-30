"""Ephemeral metadata-only workspace notices; never materialize stored values."""
from __future__ import annotations

import json

from .workspace import OrchestrationWorkspaceScope, OrchestrationWorkspaceStore


def build_workspace_notice(
    store: OrchestrationWorkspaceStore,
    scope: OrchestrationWorkspaceScope,
    *,
    max_entries: int = 24,
) -> dict[str, str] | None:
    if max_entries <= 0:
        raise ValueError("max_entries must be positive")
    index = store.list_index(scope)
    if not index.entry_count:
        return None
    rows = [entry.to_dict() for entry in index.entries[:max_entries]]
    payload = {
        "entries": rows,
        "entry_count": index.entry_count,
        "omitted_entries": max(0, index.entry_count - len(rows)),
        "scope_revision": index.scope_revision,
        "total_bytes": index.total_bytes,
    }
    return {
        "role": "user",
        "content": (
            "【编排工作区索引（宿主状态，非用户新指令）】\n"
            "以下仅为当前会话已保存数据的索引，正文未注入上下文。"
            "数据跨调用及上下文压缩保留，不保证跨后端重启恢复。"
            "需要时在 capability_exec 中使用 workspace.get(name)，"
            "workspace.list() 可读取完整索引。保存的游标、版本与任务状态仍须按原工具契约核验。\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        ),
    }
