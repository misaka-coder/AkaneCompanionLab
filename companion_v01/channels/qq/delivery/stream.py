"""QQ reply segmentation, occurrence-preserving replay filtering and staged delivery."""

from __future__ import annotations

import re
from typing import Any

from memcore import segment_speech

from companion_v01.channels.qq.formatting import _normalize_reply_text
from .text import plain_reply_text
from .outcomes import retryable_send


def _canonical_reply_text(value: Any) -> str:
    return re.sub(r"[\s，。！？!?~～、,.;；:：…—-]+", "", str(value or "").strip().lower())


def _strip_canonical_prefix(text: str, canonical_prefix: str) -> str:
    prefix = str(canonical_prefix or "")
    if not prefix:
        return str(text or "").strip()
    matched = ""
    for index, character in enumerate(str(text or "")):
        canonical_character = _canonical_reply_text(character)
        if not canonical_character:
            continue
        matched += canonical_character
        if not prefix.startswith(matched):
            return str(text or "").strip()
        if matched == prefix:
            return str(text or "")[index + 1 :].strip(" \t\r\n，。！？!?~～、,.;；:：…—-")
    return str(text or "").strip()


def _reply_prefix_at_boundary(text: str, prefix: str) -> bool:
    matched = ""
    for index, char in enumerate(text):
        matched += _canonical_reply_text(char)
        if matched == prefix:
            return index + 1 == len(text) or not _canonical_reply_text(text[index + 1])
        if not prefix.startswith(matched):
            return False
    return False


def _filter_unsent_reply_messages(messages: list[str], sent_messages: list[str]) -> list[str]:
    """Subtract delivered text across segment boundaries, preserving occurrences."""
    remaining = [line.strip() for item in sent_messages for line in str(item).splitlines()
                 if _canonical_reply_text(line)]
    unsent: list[str] = []
    for message in messages:
        text = str(message or "").strip()
        while text and remaining:
            canonical = _canonical_reply_text(text)
            best = None
            for start in range(len(remaining)):
                prefix = ""
                raw_prefix = ""
                for end in range(start, len(remaining)):
                    prefix += _canonical_reply_text(remaining[end])
                    raw_prefix += "\n" + remaining[end]
                    if not (canonical.startswith(prefix) or prefix.startswith(canonical)):
                        break
                    if not ((_reply_prefix_at_boundary(text, prefix) and canonical.startswith(prefix))
                            or (_reply_prefix_at_boundary(raw_prefix, canonical) and prefix.startswith(canonical))):
                        continue
                    matched = min(len(canonical), len(prefix))
                    if matched and (best is None or matched > best[0]):
                        best = (matched, start)
            if best is None:
                break
            count, start = best
            text = _strip_canonical_prefix(text, canonical[:count])
            while count and start < len(remaining):
                sent = _canonical_reply_text(remaining[start])
                if len(sent) <= count:
                    count -= len(sent)
                    remaining.pop(start)
                else:
                    remaining[start] = _strip_canonical_prefix(remaining[start], sent[:count])
                    count = 0
        if text:
            unsent.append(text)
    return unsent


class _StageSpeechReplay:
    """Skip an exact leading replay across model stages without buffering speech.

    New text leaves push() immediately. Repetitions within one stage retain
    their count; only prefixes already accepted by an earlier stage are skipped.
    """

    def __init__(self):
        self.previous: list[str] = []
        self.current = ""
        self.candidates: list[str] = []

    def push(self, text: str) -> str:
        before = _canonical_reply_text(self.current)
        self.current += "\n" + text
        canonical = _canonical_reply_text(self.current)
        continuing = [old for old in self.candidates if _canonical_reply_text(old).startswith(canonical)
                      and _reply_prefix_at_boundary(old, canonical)]
        completed = [old for old in self.candidates if canonical.startswith(_canonical_reply_text(old))
                     and len(_canonical_reply_text(old)) > len(before)
                     and _reply_prefix_at_boundary(self.current, _canonical_reply_text(old))]
        if continuing:
            self.candidates = continuing
            return ""
        self.candidates = []
        if completed:
            longest = max((_canonical_reply_text(old) for old in completed), key=len)
            return _strip_canonical_prefix(text, longest[len(before):])
        return text

    def remember_delivered(self, text: str) -> None:
        if text not in self.previous:
            self.previous.append(text)
        if not self.current:
            self.candidates = list(self.previous)

    def finish_stage(self) -> None:
        if self.current and self.current not in self.previous:
            self.previous.append(self.current)
        self.current = ""
        self.candidates = list(self.previous)


class QQTextReplyStream:
    """One text delivery state for both character turns and persistent Agents.

    Only successful sends count as delivered. The serializable snapshot lets
    Jobs settle or retry a working Agent without replaying its visible text.
    """

    def __init__(
        self, *, qq_gateway: Any, context: Any, config_module: Any,
        allow_text: bool = True, single_message: bool = False,
        state: dict[str, Any] | None = None,
    ) -> None:
        self.gateway = qq_gateway
        self.context = context
        saved = dict(state or {})
        self.enabled = saved.get("enabled", (
            bool(getattr(config_module, "QQ_STREAM_REPLIES_ENABLED", True))
            and not single_message and allow_text
        ))
        # Zero means unlimited immediate sends, not disabled streaming.
        self.max_streamed = saved.get("max_streamed", max(0, min(100, int(
            getattr(config_module, "QQ_STREAM_IMMEDIATE_SEGMENTS", 0) or 0
        ))))
        self.pending = list(saved.get("pending", []))
        self.deferred = list(saved.get("deferred", []))
        self.streamed = list(saved.get("streamed", []))
        self.results = [dict(result) for result in saved.get("results", [])]
        for result in self.results:
            if not result.get("ok") and not result.get("status"):
                # Old snapshots discarded the transport status. They cannot
                # prove failure. The sole legacy text reason below came from
                # send_reply's local validation, before any transport call.
                result["status"] = ("failed" if result.get("reason") == "empty_target_or_message"
                                    else "unknown")
                if result["status"] == "unknown" and not result.get("reason"):
                    result["reason"] = "legacy_text_receipt_unresolved"
        self.tool_delivered = dict(saved.get("tool_delivered", {}))
        self.stage_count = saved.get("stage_count", 0)
        self.tool_preface_delivered = saved.get("tool_preface_delivered", False)
        self.final_streamed_text_delivered = saved.get("final_streamed_text_delivered", False)
        self.last_sequence = saved.get("last_sequence", -1)
        # Legacy snapshots and first executions share the original cursor.
        # attempts is the HostJob claim epoch, not a provider HTTP attempt.
        self.execution_epoch = saved.get("execution_epoch", 1)
        self.sequence_identity_version = saved.get("sequence_identity_version", 1)
        self.text_receipt_start = saved.get("text_receipt_start", 0)
        # Recovery merges earlier speech into its final frame. Account for the
        # replay removed here separately from successful transport receipts.
        self.recovery_replayed = list(saved.get("recovery_replayed", []))
        self.recovering = saved.get("recovering", False)
        self.replay = _StageSpeechReplay()
        replay = saved.get("replay", {})
        self.replay.previous = list(replay.get("previous", []))
        self.replay.current = replay.get("current", "")
        self.replay.candidates = list(replay.get("candidates", []))

    def remember_tool_delivery(self, event: dict[str, Any]) -> None:
        if (event.get("type") != "qq_visible_action_receipt" or event.get("ok") is not True
                or event.get("status") != "success"):
            return
        text = event.get("current_conversation_text")
        if isinstance(text, str) and text.strip():
            key = str(event.get("message_id") or text)
            if key not in self.tool_delivered:
                self.tool_delivered[key] = text
                self.replay.remember_delivered(text)

    def flush(self) -> None:
        before = len(self.streamed)
        self.pending[:] = _send_pending_stage_messages(
            qq_gateway=self.gateway, context=self.context,
            pending_messages=self.pending, deferred_messages=self.deferred,
            streamed_messages=self.streamed, stream_send_results=self.results,
            max_streamed=self.max_streamed,
        )
        self.stage_count += len(self.streamed) - before

    def select_execution_epoch(self, epoch: int) -> bool:
        """Advance the sequence namespace, never erase transport facts."""
        if epoch < self.execution_epoch:
            return False
        if epoch > self.execution_epoch:
            self.execution_epoch = epoch
            self.sequence_identity_version = 2
            self.last_sequence = -1
            # A recovered model may repeat its old preface. Keep its history
            # while starting a fresh stage; do not replay tools or their text.
            self.replay.finish_stage()
        return True

    def consume(self, event: dict[str, Any]) -> bool:
        if not self.select_execution_epoch(event.get("execution_epoch", 1)):
            return False
        sequence = event.get("delivery_sequence")
        if sequence is not None:
            if sequence <= self.last_sequence:
                return False
            self.last_sequence = sequence
        self.remember_tool_delivery(event)
        kind = event.get("type")
        if kind == "speech_segment" and self.enabled:
            original = plain_reply_text(event.get("text", ""))
            text = self.replay.push(original)
            if self.recovering:
                canonical = _canonical_reply_text(original)
                removed = len(canonical) - len(_canonical_reply_text(text))
                if removed > 0:
                    self.recovery_replayed.append(canonical[:removed])
            if _normalize_reply_text(text):
                self.pending.append(text)
            self.flush()
        elif kind == "speech_reset":
            # Recovery starts a new provider attempt, not a final/tool decision.
            # Keep successful sends and failed/deferred text for final settlement.
            self.replay.finish_stage()
            self.recovering = True
        elif kind == "assistant_stage_decision":
            self.replay.finish_stage()
            self.recovering = False
            if self.stage_count:
                if event.get("has_tool_call"):
                    self.tool_preface_delivered = True
                else:
                    self.final_streamed_text_delivered = True
            self.stage_count = 0
        elif kind == "turn_stopped":
            self.pending.clear()
            self.deferred.clear()
        elif kind == "final":
            for receipt in (event.get("payload") or {}).get("tool_events", []):
                self.remember_tool_delivery(receipt)
        return True

    @property
    def unresolved_results(self) -> list[dict[str, Any]]:
        return [result for result in self.results
                if not result.get("ok") and not retryable_send(result)]

    def remaining(self, messages: list[str], *, failed: bool = False) -> list[str]:
        unresolved = self.unresolved_results
        if any("text" not in result for result in unresolved):
            # A legacy uncertain receipt has no body identity. Do not guess
            # which deferred/final occurrence is safe to send automatically.
            return []
        deferred = _coalesce_deferred_stream_messages([*self.deferred, *self.pending])
        if self.streamed and failed:
            return deferred
        tail = _filter_unsent_reply_messages(
            messages, [*self.tool_delivered.values(), *self.streamed, *deferred,
                       *(result["text"] for result in unresolved),
                       *self.recovery_replayed],
        )
        return [*deferred, *tail]

    def snapshot(self) -> dict[str, Any]:
        # Persist delivery facts only, not OneBot action arguments or credentials.
        receipts = [
            {"ok": bool(result.get("ok")), "reason": str(result.get("reason") or ""),
             "status": str(result.get("status") or ("sent" if result.get("ok") else "unknown")),
             **({"text": result["text"]} if "text" in result else {}),
             "message_id": str(result.get("message_id") or (result.get("data") or {}).get("message_id") or "")}
            for result in self.results
        ]
        return {
            "enabled": self.enabled, "max_streamed": self.max_streamed,
            "pending": list(self.pending), "deferred": list(self.deferred),
            "streamed": list(self.streamed), "results": receipts,
            "tool_delivered": dict(self.tool_delivered), "stage_count": self.stage_count,
            "tool_preface_delivered": self.tool_preface_delivered,
            "final_streamed_text_delivered": self.final_streamed_text_delivered,
            "last_sequence": self.last_sequence,
            **({"sequence_identity_version": self.sequence_identity_version,
                "execution_epoch": self.execution_epoch,
                "text_receipt_start": self.text_receipt_start}
               if self.sequence_identity_version > 1 else {}),
            "recovery_replayed": list(self.recovery_replayed), "recovering": self.recovering,
            "replay": {
                "previous": list(self.replay.previous), "current": self.replay.current,
                "candidates": list(self.replay.candidates),
            },
        }


def _send_pending_stage_messages(
    *,
    qq_gateway: Any,
    context: Any,
    pending_messages: list[str],
    deferred_messages: list[str],
    streamed_messages: list[str],
    stream_send_results: list[dict[str, Any]],
    max_streamed: int,
) -> list[str]:
    for text in pending_messages:
        normalized = _normalize_reply_text(text)
        if not normalized:
            continue
        chunks = _split_reply_for_transport(text)
        for chunk in chunks:
            if not chunk:
                continue
            if max_streamed > 0 and len(streamed_messages) >= max_streamed:
                deferred_messages.append(chunk)
                continue
            result = qq_gateway.send_reply(context, chunk)
            stream_send_results.append({**result, "text": chunk,
                "reason": str(result.get("reason") or result.get("code") or result.get("public_reason") or ""),
                "status": str(result.get("status") or ("sent" if result.get("ok") else "failed"))})
            if bool(result.get("ok")):
                streamed_messages.append(chunk)
            elif retryable_send(result):
                # A failed immediate send is still model-authored content.
                # Keep it for the ordinary end-of-turn delivery attempt.
                deferred_messages.append(chunk)
    return []


def _coalesce_deferred_stream_messages(messages: list[str], *, max_chars: int = 1800) -> list[str]:
    """Merge delayed stream segments without deleting model-authored text."""

    visible = [str(item or "") for item in messages if str(item or "").strip()]
    if not visible:
        return []
    joined = "\n".join(visible).strip()
    return _split_reply_for_transport(joined, max_chars=max_chars)


def _split_reply_for_transport(text: str, *, max_chars: int = 1800) -> list[str]:
    """Coalesce safe segments; the delivery target must not break nested pairs."""
    parts = segment_speech(text, min_chars=1, max_chars=max_chars)
    chunks: list[str] = []
    for part in parts:
        if chunks and len(chunks[-1]) + len(part) + 1 <= max_chars:
            chunks[-1] += "\n" + part
        else:
            chunks.append(part)
    return chunks
