"""Producer-owned model feedback and artifact receipt projection."""

from __future__ import annotations
import json
import logging
from typing import Any, Iterable, Mapping
import config
from ..contracts import ToolFollowupEnvelope

from ..scheduling.budget import _bounded_int, max_tool_rounds

logger = logging.getLogger(__name__)


def tool_metadata_dict(handler: Any, *, tool_type: str = "") -> dict[str, Any]:
    """Project the handler's declared metadata without inventing a shape.

    ``tool_metadata()`` is a declared internal interface whose result is a
    ``ToolMetadata`` or an equivalent mapping; that is the only adaptation this
    boundary performs. A raising implementation is logged rather than silently
    replaced, and the documented defaults remain the fallback for a tool that
    declares nothing - the projected dict says which case it is.
    """
    raw_metadata: Any = None
    declared = False
    if handler is not None and hasattr(handler, "tool_metadata"):
        try:
            raw_metadata = handler.tool_metadata()
            declared = True
        except Exception as exc:
            logger.warning(
                "tool metadata unreadable: tool=%s error=%s",
                str(tool_type or getattr(handler, "tool_type", "") or ""),
                type(exc).__name__,
            )
            raw_metadata = None
    if isinstance(raw_metadata, Mapping):
        metadata = dict(raw_metadata)
    elif raw_metadata is not None:
        metadata = {
            "family": getattr(raw_metadata, "family", ""),
            "operation": getattr(raw_metadata, "operation", ""),
            "risk": getattr(raw_metadata, "risk", ""),
            "default_round_budget": getattr(raw_metadata, "default_round_budget", 3),
            "background": getattr(raw_metadata, "background", False),
        }
    else:
        metadata = {}
    metadata["tool_type"] = str(tool_type or getattr(handler, "tool_type", "") or "").strip()
    metadata["family"] = str(metadata.get("family") or "general").strip() or "general"
    metadata["operation"] = str(metadata.get("operation") or "mixed").strip() or "mixed"
    metadata["risk"] = str(metadata.get("risk") or "medium").strip() or "medium"
    metadata["default_round_budget"] = _bounded_int(
        metadata.get("default_round_budget", 3),
        default=max_tool_rounds(),
    )
    metadata["background"] = bool(metadata.get("background"))
    metadata["metadata_declared"] = declared
    return metadata

def tool_call_signature(tool_call: dict[str, Any]) -> str:
    payload = {str(key): value for key, value in dict(tool_call or {}).items() if not str(key).startswith("_tool_")}
    if str(payload.get("type") or "").strip() == "web_search":
        action = str(payload.get("action") or "search").strip() or "search"
        if action in {"search", "batch_search"}:
            payload.pop("max_results", None)
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return repr(sorted((str(key), str(value)) for key, value in payload.items()))

def describe_tool_call_for_prompt(tool_call: dict[str, Any]) -> str:
    tool_type = str(tool_call.get("type") or "unknown").strip() or "unknown"
    details = {
        str(key): value
        for key, value in dict(tool_call or {}).items()
        if key != "type" and not str(key).startswith("_tool_") and value not in (None, "", [], {})
    }
    if not details:
        return tool_type
    try:
        return f"{tool_type} {json.dumps(details, ensure_ascii=False, sort_keys=True, default=str)[:500]}"
    except Exception:
        return f"{tool_type} {details!r}"[:500]

def append_structured_artifact_receipts(
    followup_context: Any,
    *,
    stream_events: Iterable[Mapping[str, Any]] | None,
) -> str:
    """Ensure newly created artifacts are visible in the tool result once.

    Tool implementations may describe their result naturally, but managed
    artifact bridges are also allowed to report only a structured
    ``generated_file_ready`` event.  The model still needs the stable handle
    in the very next tool round so it can send or reuse the file directly.
    This projection is based only on the result event contract; it never
    guesses from user wording and never injects a persistent workspace list.
    """

    text = str(followup_context or "").strip()
    receipts: list[str] = []
    seen_handles: set[str] = set()
    for raw_event in stream_events or ():
        if not isinstance(raw_event, Mapping):
            continue
        if str(raw_event.get("type") or "").strip() != "generated_file_ready":
            continue
        generated = raw_event.get("generated_file")
        if not isinstance(generated, Mapping):
            continue
        handle = " ".join(str(generated.get("generated_handle") or "").split())[:120]
        if not handle or handle in seen_handles or handle in text:
            continue
        seen_handles.add(handle)
        title = " ".join(str(generated.get("output_title") or "").split())[:160]
        output_format = " ".join(str(generated.get("output_format") or generated.get("file_ext") or "").split())[:40]
        attributes = [f"handle={handle}"]
        if title:
            attributes.append(f"title={title}")
        if output_format:
            attributes.append(f"format={output_format}")
        receipts.append("- generated_file " + " ".join(attributes))
    if not receipts:
        return text
    receipt_block = "\n".join(
        [
            "[NEWLY GENERATED ARTIFACTS IN THIS ROUND]",
            *receipts,
            "These handles are ready for immediate use by subsequent tools; if the user requested file delivery, pass the exact handle to `send_file` without re-querying the workbench.",
        ]
    )
    return "\n\n".join(part for part in (text, receipt_block) if part)

def shape_tool_followup(
    followup_context: Any,
    *,
    tool_type: str,
) -> str:
    """Discipline the tool result text fed back to the model (Claude Code-aligned).

    Rules applied at the single point where a tool result becomes model-facing
    feedback:
    - empty result -> stable neutral placeholder, never an empty tool result
      (mirrors Claude Code's empty tool_result guard; an empty result tail can
      make some models end the turn with no output). Empty text alone does not
      prove execution success.
    - producer-bounded envelope -> preserve the producer's complete logical
      units and continuation cursor instead of applying another character cut.
    - all other internal results -> preserve them unchanged. Long-result producers
      own paging; this shared boundary must not silently remove evidence.

    No paths are introduced here. Producer-owned continuation and independent
    storage-boundary secret/path sanitization remain separate contracts.
    """
    tool_name = str(tool_type or "tool").strip() or "tool"
    envelope = followup_context if isinstance(followup_context, ToolFollowupEnvelope) else None
    text = str(envelope.content if envelope is not None else followup_context or "").strip()
    if not text:
        return f"（{tool_name} 没有返回可展示的内容。）"
    if envelope is not None and envelope.producer_bounded:
        if not envelope.complete and not dict(envelope.continuation or {}):
            text = (
                f"{text}\n"
                "（该工具声明结果尚未完整，但没有提供可执行 continuation；"
                "这次读取链路不完整，请勿假装已经读完。）"
            )
        else:
            return text
    return text

def build_multi_tool_followup_context(
    tool_followups: list[str],
    *,
    allow_more: bool,
    stop_reason: str = "",
) -> str:
    lines: list[str] = ["[CURRENT TURN TOOL EXECUTION LOG]"]
    if tool_followups:
        lines.extend([str(item).strip() for item in tool_followups if str(item).strip()])
    else:
        lines.append("(No tool results available yet.)")
    if allow_more:
        lines.append(
            "Continue remaining authorized work. Verify outcomes from these results; acceptance is not completion."
        )
    else:
        if str(stop_reason or "").strip() == "tool_budget_exhausted":
            lines.append(
                "Tool-round limit reached. The final batch has executed. Clearly distinguish verified results from unfinished work."
            )
        elif str(stop_reason or "").strip() == "tool_unavailable":
            lines.append(
                "This turn's tool phase ended after an unavailable or failed tool. Report verified results and the actual blocker."
            )
        elif str(stop_reason or "").strip() == "finance_no_progress":
            lines.append(
                "Repeated finance queries yielded no new evidence. Answer from existing sources, `as_of` timestamps, and calculations; state gaps."
            )
        lines.append(
            "Do not call more tools in this turn. Use the active reply format to deliver supported findings, limitations, and next steps."
        )
    return "\n\n".join(lines)
