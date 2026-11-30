"""Validate the workbench's explicit memory references and their display metadata."""
from __future__ import annotations

from collections.abc import Mapping
import logging
import re


WORKBENCH_REQUESTED_MEMORIES = "_workbench_requested_memories"
_MAX_MEMORIES = 2
_CONVERSATION = re.compile(r"(?:current|master|group:[0-9]{1,32})")
logger = logging.getLogger("akane.workbench")


def _references(value):
    if not isinstance(value, list):
        return
    seen = set()
    for item in value:
        if not isinstance(item, Mapping):
            continue
        sid = item.get("memory_id")
        conversation = item.get("conversation", "current")
        if not isinstance(sid, str) or not isinstance(conversation, str):
            continue
        if any(ord(c) < 32 or ord(c) == 127 for c in sid + conversation):
            continue
        sid, conversation = sid.strip(), conversation.strip() or "current"
        if not sid or len(sid) > 512 or not _CONVERSATION.fullmatch(conversation):
            continue
        key = (conversation, sid)
        if key not in seen:
            seen.add(key)
            yield {"conversation": conversation, "memory_id": sid}, item
            if len(seen) == _MAX_MEMORIES:
                break


def _display(reference, card):
    if not isinstance(card, Mapping) or card.get("memory_id") != reference["memory_id"]:
        return None
    kind = card.get("node_type")
    if kind not in ("episodic", "semantic"):
        return None
    result = {**reference, "node_type": kind}
    for key in ("title", "period_label"):
        label = card.get(key)
        result[key] = " ".join(label.split())[:256] if isinstance(label, str) else ""
    return result


def stored_requested_memories(metadata: Mapping) -> list[dict[str, str]]:
    """Project only the host field; safe to use on legacy rows and snapshots."""
    if not isinstance(metadata, Mapping):
        return []
    return [display for ref, item in _references(metadata.get(WORKBENCH_REQUESTED_MEMORIES))
            if (display := _display(ref, {**item, "memory_id": ref["memory_id"]})) is not None]


def resolve_requested_memories(workbench, scope, agent_id, value) -> list[dict[str, str]]:
    """Resolve input references with the existing journal scope, ignoring all client metadata."""
    from .memory_journal import read_card
    from .memory_scope import JournalReadError

    result = []
    for reference, _ in _references(value):
        try:
            opened = read_card(workbench, scope, agent_id, **reference)
        except JournalReadError:
            continue
        except Exception as exc:
            logger.warning("workbench_memory_reference_skipped error_type=%s", type(exc).__name__)
            continue
        if opened.get("status") == "ready" and (display := _display(reference, opened.get("card"))) is not None:
            result.append(display)
    return result
