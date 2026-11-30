"""Attachment / file material tool handlers."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from ...materials.references.targets import normalize_file_targets
from ...materials.references.image_normalize import limits_from_config

import config
from capcore import CapabilityResult
from ..definitions.attachment import INSPECT_ATTACHMENT_TOOL_SPEC, LOAD_MATERIAL_TOOL_SPEC, READ_ATTACHMENT_SECTION_TOOL_SPEC
from ..contracts import BaseToolHandler, ToolExecutionContext, ToolExecutionResult, ToolFollowupEnvelope, operation_tool_result
from companion_v01.materials.kinds import DOCUMENT_KINDS, MATERIAL_KINDS, normalize_material_kind

class InspectAttachmentToolHandler(BaseToolHandler):
    tool_type = "inspect_attachment"

    def __init__(self, *, attachment_service) -> None:
        self.attachment_service = attachment_service

    def tool_spec(self):  # M66-C
        return INSPECT_ATTACHMENT_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        return {
            "type": self.tool_type,
            "target": str(value.get("target") or value.get("attachment_id") or value.get("query") or "latest").strip()[
                :120
            ],
            "kind": normalize_material_kind(
                value.get("kind") or value.get("asset_type"),
                allowed=MATERIAL_KINDS,
                fallback="any",
            ),
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        requested_target = str(call.get("target") or "").strip()
        effective_target = requested_target
        request_context = context.request_context if isinstance(context.request_context, dict) else {}
        if self._is_latest_alias(requested_target) and (
            "current_attachment_ids" in request_context or self._is_qq_group_turn(context)
        ):
            bound_ids = self._current_attachment_ids(context)
            if not bound_ids:
                return ToolExecutionResult(
                    tool_type=self.tool_type,
                    followup_context=(
                        "本轮消息没有绑定任何附件，因此不能把共享工作台中的历史 latest 当成本轮图片或文件。"
                        "如果用户指的是历史材料，请先用 inspect_attachment(target=\"all\") 查看发送者、时间和 handle，"
                        "再用精确 handle 打开；不要猜测。"
                    ),
                )
            result = {}
            for bound_id in reversed(bound_ids):
                candidate = self.attachment_service.inspect_attachment(
                    profile_user_id=context.profile_user_id,
                    session_id=context.session_id,
                    target=bound_id,
                    kind=str(call.get("kind") or "any"),
                    timestamp=context.now_ts,
                )
                if bool(candidate.get("ok")):
                    result = candidate
                    break
            if not result:
                result = {
                    "ok": False,
                    "status": "current_attachment_kind_unavailable",
                    "followup_context": "本轮绑定的材料中没有符合 kind 条件的项目；不要改用历史 latest 猜测。",
                }
        else:
            result = self.attachment_service.inspect_attachment(
                profile_user_id=context.profile_user_id,
                session_id=context.session_id,
                target=effective_target,
                kind=str(call.get("kind") or "any"),
                timestamp=context.now_ts,
            )
        item = result.get("item") if isinstance(result, dict) else None
        events = []
        if isinstance(item, dict):
            events.append(
                {
                    "type": "attachment_inspected",
                    "attachment": item,
                }
            )
        return operation_tool_result(
            tool_type=self.tool_type,
            operation_result=result,
            success_events=events,
        )

    @staticmethod
    def _is_latest_alias(value: Any) -> bool:
        return str(value or "").strip().lower() in {"", "latest", "current", "最近", "当前", "最后一张", "最后一个"}

    @staticmethod
    def _is_qq_group_turn(context: ToolExecutionContext) -> bool:
        request_context = context.request_context if isinstance(context.request_context, dict) else {}
        delivery_context = (
            request_context.get("qq_delivery_context")
            if isinstance(request_context.get("qq_delivery_context"), dict)
            else {}
        )
        return str(context.client_mode or request_context.get("client_mode") or "").strip() == "qq_text" and bool(
            delivery_context.get("is_group")
        )

    @staticmethod
    def _current_attachment_ids(context: ToolExecutionContext) -> list[str]:
        request_context = context.request_context if isinstance(context.request_context, dict) else {}
        values = request_context.get("current_attachment_ids", request_context.get("qq_current_attachment_ids"))
        if not isinstance(values, list):
            return []
        return [str(value or "").strip() for value in values if str(value or "").strip()]

class LoadMaterialToolHandler(BaseToolHandler):
    tool_type = "load_images"

    def __init__(self, *, image_material_resolver) -> None:
        self.image_material_resolver = image_material_resolver

    def tool_spec(self):  # M66-C
        return LOAD_MATERIAL_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict) or str(value.get("type") or "").strip() != self.tool_type:
            return None
        raw_targets = value.get("targets")
        if raw_targets is None:
            raw_targets = value.get("target") or value.get("image_ids") or value.get("images")
        if isinstance(raw_targets, str):
            candidates = [part.strip() for part in raw_targets.replace("，", ",").replace("、", ",").split(",")]
        elif isinstance(raw_targets, (list, tuple, set)):
            candidates = [str(item or "").strip() for item in raw_targets]
        else:
            candidates = []
        targets = list(dict.fromkeys(item[:120] for item in candidates if item))[:5]
        if not targets:
            return None
        return {
            "type": self.tool_type,
            "targets": targets,
            "purpose": str(value.get("purpose") or value.get("reason") or "").strip()[:240],
            "detail": "original"
            if str(value.get("detail") or "").strip().lower() == "original"
            else "auto",
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        limits = limits_from_config(config)
        result = self.image_material_resolver.build_model_image_inputs(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            targets=list(call.get("targets") or []),
            max_count=5,
            max_bytes_per_image=int(getattr(config, "VISION_MAX_IMAGE_BYTES", 8 * 1024 * 1024) or 0),
            max_total_bytes=limits.max_request_body_bytes,
            optimize_limits=limits,
            detail=str(call.get("detail") or "auto").strip().lower() or "auto",
        )
        images = [dict(item) for item in list(result.get("images") or []) if isinstance(item, dict)]
        handles = [str(item.get("attachment_handle") or "").strip() for item in images]
        handles = [item for item in handles if item]
        unresolved = [
            {
                "target": str(item.get("target") or "")[:120],
                "reason": str(item.get("reason") or "unavailable")[:120],
            }
            for item in list(result.get("unresolved") or [])
            if isinstance(item, dict)
        ]
        if not images:
            unresolved_labels = ", ".join(
                f"{item['target']}: {item['reason']}" for item in unresolved if item["target"]
            )
            requested_targets = list(call.get("targets") or [])
            # The resolver already knows why each target failed; a program
            # consumer must not have to parse the model-facing prose for it.
            failure_status = str(result.get("status") or "unavailable")
            failure_reasons = sorted({item["reason"] for item in unresolved if item["reason"]})
            raw_reason = failure_reasons[0] if len(failure_reasons) == 1 else "image_material_unavailable"
            failure_reason = re.sub(r"[^A-Za-z0-9_.:-]+", "_", raw_reason)[:120] or "image_material_unavailable"
            return ToolExecutionResult(
                tool_type=self.tool_type,
                stream_events=[
                    {
                        "type": "material_load_failed",
                        "status": "unavailable",
                        "targets": requested_targets,
                    }
                ],
                followup_context=(
                    "<tool_use_error>没有加载到可用原图。"
                    f"未解析目标：{unresolved_labels or '未知'}。"
                    "按原因修正目标；已有摘要可作为摘要证据，需要原图且无法恢复时再请用户重发。</tool_use_error>"
                ),
                capability_result=CapabilityResult(
                    is_error=True,
                    status=failure_status,
                    reason=failure_reason,
                    content={
                        "ok": False,
                        "status": failure_status,
                        "targets": requested_targets,
                        "unresolved": unresolved,
                    },
                ),
            )
        load_status = "ready" if not unresolved else "partial"
        business = {
            "ok": True,
            "status": load_status,
            "handles": handles,
            "image_count": len(images),
            "sent_count": int(result.get("sent_count") or len(images)),
            "failed_count": int(result.get("failed_count") or len(unresolved)),
            "unresolved": unresolved,
            "total_bytes": int(result.get("total_bytes") or 0),
        }
        # The note is built from the same lists that produced the pixels, so what
        # the model is told matches what the request actually carries.
        notice = str(result.get("notice") or "").strip()
        if not notice:
            notice = (
                f"已把当前会话材料 {', '.join(handles)} 的图片加载到紧随本结果的视觉证据消息。"
            )
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[
                {
                    "type": "material_images_loaded",
                    "status": load_status,
                    "handles": handles,
                    "image_count": len(images),
                    "unresolved_count": len(unresolved),
                }
            ],
            followup_context=notice,
            model_image_inputs=images,
            capability_result=CapabilityResult(
                is_error=False,
                status=load_status,
                content=business,
                value=business,
            ),
        )

class ReadAttachmentSectionToolHandler(BaseToolHandler):
    tool_type = "read_attachment_section"

    def __init__(self, *, attachment_service) -> None:
        self.attachment_service = attachment_service

    def tool_spec(self):  # M66-C
        return READ_ATTACHMENT_SECTION_TOOL_SPEC

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        cursor = str(value.get("cursor") or "").strip()
        if cursor:
            return {"type": self.tool_type, "cursor": cursor}
        return {
            "type": self.tool_type,
            "target": str(value.get("target") or value.get("attachment_id") or value.get("query") or "latest").strip()[
                :120
            ],
            "section": str(value.get("section") or value.get("range") or value.get("page") or "当前可用片段").strip()[
                :120
            ],
            "kind": normalize_material_kind(value.get("kind"), allowed=DOCUMENT_KINDS, fallback="document"),
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        from ...paged_reading import FIRST_PAGE_BUDGET_CHARS, FIRST_PAGE_BUDGET_LINES, NEXT_PAGE_BUDGET_CHARS, NEXT_PAGE_BUDGET_LINES, cursor_binding, json_payload, make_paged_cursor, parse_json_payload, parse_paged_cursor, slice_page

        owner_binding = cursor_binding(self.tool_type, context.profile_user_id, context.session_id)
        cursor = str(call.get("cursor") or "").strip()
        start_offset = 0
        expected_fingerprint = ""
        if cursor:
            payload = parse_json_payload(parse_paged_cursor(cursor, tool="as", binding=owner_binding))
            if not isinstance(payload, dict):
                return self._page_failure("cursor_invalid", "cursor 不属于当前用户/会话，或已损坏")
            call = {
                "type": self.tool_type,
                "target": str(payload.get("t") or ""),
                "section": str(payload.get("s") or "当前可用片段"),
                "kind": str(payload.get("k") or "document"),
            }
            try:
                start_offset = max(0, int(payload.get("o") or 0))
            except (TypeError, ValueError):
                return self._page_failure("cursor_invalid", "cursor 偏移无效")
            expected_fingerprint = str(payload.get("f") or "")
        budget_chars, budget_lines = (
            (FIRST_PAGE_BUDGET_CHARS, FIRST_PAGE_BUDGET_LINES)
            if not cursor else (NEXT_PAGE_BUDGET_CHARS, NEXT_PAGE_BUDGET_LINES)
        )
        request = {
            "profile_user_id": context.profile_user_id, "session_id": context.session_id,
            "target": str(call.get("target") or ""), "section": str(call.get("section") or ""),
            "kind": str(call.get("kind") or "document"), "timestamp": context.now_ts,
        }
        page_reader = getattr(self.attachment_service, "read_section_page", None)
        if callable(page_reader):
            result = page_reader(
                **request, start_offset=start_offset, expected_fingerprint=expected_fingerprint,
                budget_chars=budget_chars, budget_lines=budget_lines,
            )
            if result.get("status") in {"source_unavailable", "stale_cursor", "cursor_invalid"}:
                return self._page_failure(result["status"], result.get("reason") or "附件续读未执行")
        else:
            # Keep injected/legacy attachment services on the existing contract.
            result = self.attachment_service.read_section(**request, max_chars=4_000_000)
        item = result.get("item") if isinstance(result, dict) else None
        events = []
        if isinstance(item, dict):
            events.append(
                {
                    "type": "attachment_section_read",
                    "attachment": item,
                    "section": str(call.get("section") or ""),
                }
            )
        content = str(result.get("content") or "") if isinstance(result, dict) else ""
        execution = operation_tool_result(
            tool_type=self.tool_type,
            operation_result=result,
            success_events=events,
        )
        if bool(result.get("ok")):
            page = result.get("page")
            if isinstance(page, dict):
                fingerprint = page["fingerprint"]
                page_text, next_offset, total_chars = content, page["next_offset"], page["total_chars"]
                complete, window_done = page["complete"], page["window_done"]
                source_truncated = page["source_truncated"]
            else:
                fingerprint = hashlib.sha256(content.encode("utf-8")).hexdigest()
                if expected_fingerprint and fingerprint != expected_fingerprint:
                    return self._page_failure("stale_cursor", "附件内容在上一页后已变化")
                if start_offset > len(content):
                    return self._page_failure("stale_cursor", "附件片段比 cursor 记录的更短")
                page_text, next_offset, total_chars = slice_page(
                    content, start=start_offset, budget_chars=budget_chars, budget_lines=budget_lines,
                )
                complete = window_done = next_offset >= total_chars
                source_truncated = len(content) >= 4_000_000
            item = result.get("item") if isinstance(result.get("item"), dict) else {}
            stable_target = str(item.get("attachment_handle") or item.get("attachment_id") or call.get("target") or "")
            section = str(call.get("section") or "当前可用片段")
            followup = (
                f"你刚刚展开读取了工作台材料 {stable_target} 的「{section}」。\n"
                f"本页内容如下：\n{page_text}\n"
                "请基于这段展开内容自然回应；不要把材料全文默认写入长期记忆。"
            )
            continuation = None
            if not window_done:
                next_cursor = make_paged_cursor(
                    tool="as",
                    binding=owner_binding,
                    payload=json_payload(
                        {"t": stable_target, "s": section, "k": str(call.get("kind") or "document"), "o": next_offset, "f": fingerprint}
                    ),
                )
                continuation = {"type": self.tool_type, "cursor": next_cursor}
                followup += (
                    f"\n本页展示 {len(page_text)} 字，该 section 还有未展示内容；"
                    f'按需续读：read_attachment_section(cursor="{next_cursor}")。'
                )
            elif source_truncated:
                followup += "\n本次可提取窗口或预览已读完，原 section 仍未完整读取；需改用更精确的页、行或 sheet 范围，不能声称已读全文。"
            diagnostics = {
                "shown_chars": len(page_text), "total_chars": total_chars, "complete": complete,
                "source_truncated": source_truncated,
            }
            envelope = ToolFollowupEnvelope(
                content=followup,
                producer_bounded=True,
                complete=complete,
                continuation=continuation,
                diagnostics=diagnostics,
            )
            execution.followup_context = envelope.content
            execution.followup_envelope = envelope
        return execution

    def _page_failure(self, status: str, reason: str) -> ToolExecutionResult:
        from ...paged_reading import page_failure_feedback

        content = page_failure_feedback(status=status, tool=self.tool_type, detail=reason)
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=[{"type": "attachment_section_read", "status": status, "reason": reason}],
            followup_context=content,
            followup_envelope=ToolFollowupEnvelope(
                content=content,
                producer_bounded=True,
                complete=True,
                continuation=None,
                diagnostics={"status": status},
            ),
        )

class ClearAttachmentFocusToolHandler(BaseToolHandler):
    tool_type = "clear_attachment_focus"

    def __init__(self, *, attachment_service) -> None:
        self.attachment_service = attachment_service

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        targets = value.get("targets")
        if targets is None:
            targets = value.get("attachment_ids")
        return {
            "type": self.tool_type,
            "target": str(value.get("target") or value.get("attachment_id") or value.get("query") or "current").strip()[
                :120
            ],
            "targets": normalize_file_targets(targets, limit=20),
            "kind": normalize_material_kind(value.get("kind"), allowed=MATERIAL_KINDS, fallback="any"),
            "delete_storage": bool(value.get("delete_storage") or value.get("purge") or value.get("delete_files")),
            "reason": str(value.get("reason") or "").strip()[:160],
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        target = str(call.get("target") or "current")
        targets = list(call.get("targets") or [])
        result = self.attachment_service.clear_focus(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            target=target,
            targets=targets,
            kind=str(call.get("kind") or "any"),
            reason=str(call.get("reason") or ""),
            delete_storage=bool(call.get("delete_storage")),
            timestamp=context.now_ts,
        )
        payload = result if isinstance(result, dict) else {}
        cleared = list(payload.get("cleared") or [])
        unresolved = [str(item)[:120] for item in list(payload.get("unresolved") or [])]
        ambiguous_targets = [str(item)[:240] for item in list(payload.get("ambiguous_targets") or [])]
        events = []
        if cleared:
            events.append(
                {
                    "type": "attachment_focus_cleared",
                    "items": cleared,
                }
            )
        followup_context = str(payload.get("followup_context") or "")
        if not cleared:
            # Nothing left the workbench: the receipt must say so instead of
            # looking like a successful empty clear.
            failure_status = "ambiguous_target" if ambiguous_targets and not unresolved else "not_found"
            failure_reason = (
                "ambiguous_target"
                if failure_status == "ambiguous_target"
                else "target_not_found" if unresolved else "no_matching_material"
            )
            return ToolExecutionResult(
                tool_type=self.tool_type,
                stream_events=events,
                followup_context=followup_context,
                capability_result=CapabilityResult(
                    is_error=True,
                    status=failure_status,
                    reason=failure_reason,
                    content={
                        "ok": False,
                        "status": failure_status,
                        "target": target,
                        "targets": targets,
                        "unresolved": unresolved,
                        "ambiguous_targets": ambiguous_targets,
                    },
                ),
            )
        cleared_handles = [
            str(item.get("attachment_handle") or item.get("attachment_id") or "").strip()
            for item in cleared
            if isinstance(item, dict)
        ]
        business = {
            "ok": True,
            "status": "cleared",
            "cleared": [item for item in cleared_handles if item],
            "cleared_count": len(cleared),
            "purged_files": [str(item)[:120] for item in list(payload.get("purged_files") or [])],
            "purge_failures": [
                {"target": str(item.get("target") or "")[:120], "code": str(item.get("code") or "")[:120]}
                for item in list(payload.get("purge_failures") or [])
                if isinstance(item, dict)
            ],
            "already_absent_files": [str(item)[:120] for item in list(payload.get("already_absent_files") or [])],
            "unresolved": unresolved,
            "ambiguous_targets": ambiguous_targets,
        }
        return ToolExecutionResult(
            tool_type=self.tool_type,
            stream_events=events,
            followup_context=followup_context,
            capability_result=CapabilityResult(
                is_error=False,
                status="cleared",
                content=business,
                value=business,
            ),
        )

class RetryAttachmentToolHandler(BaseToolHandler):
    tool_type = "retry_attachment"

    def __init__(self, *, attachment_ingest_service) -> None:
        self.attachment_ingest_service = attachment_ingest_service

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        return {
            "type": self.tool_type,
            "target": str(value.get("target") or value.get("attachment_id") or value.get("query") or "latest").strip()[
                :120
            ],
            "kind": normalize_material_kind(value.get("kind"), allowed=MATERIAL_KINDS, fallback="any"),
            "reason": str(value.get("reason") or "").strip()[:160],
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        result = self.attachment_ingest_service.retry_attachment(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            target=str(call.get("target") or "latest"),
            kind=str(call.get("kind") or "any"),
            timestamp=context.now_ts,
        )
        item = result.get("item") if isinstance(result, dict) else None
        events = []
        if isinstance(item, dict):
            events.append(
                {
                    "type": "attachment_retry_started",
                    "status": str(result.get("status") or ""),
                    "item": item,
                }
            )
        return operation_tool_result(
            tool_type=self.tool_type,
            operation_result=result,
            success_events=events,
        )


class FetchMediaFromUrlToolHandler(BaseToolHandler):
    tool_type = "fetch_media_from_url"

    def __init__(self, *, attachment_ingest_service) -> None:
        self.attachment_ingest_service = attachment_ingest_service

    def normalize_call(self, value: Any) -> dict[str, Any] | None:
        if not isinstance(value, dict):
            return None
        if str(value.get("type") or "").strip() != self.tool_type:
            return None
        urls_value = (
            value.get("urls")
            if value.get("urls") is not None
            else value.get("links")
            if value.get("links") is not None
            else value.get("url")
        )
        urls = self._normalize_urls(urls_value)
        if not urls:
            return None
        return {
            "type": self.tool_type,
            "url": urls[0],
            "urls": urls,
            "preferred_title": str(value.get("preferred_title") or value.get("title") or "").strip()[:120],
        }

    def execute(self, *, call: dict[str, Any], context: ToolExecutionContext) -> ToolExecutionResult:
        result = self.attachment_ingest_service.fetch_media_from_urls(
            profile_user_id=context.profile_user_id,
            session_id=context.session_id,
            urls=list(call.get("urls") or []),
            preferred_title=str(call.get("preferred_title") or ""),
            character_pack_id=context.character_pack_id,
            timestamp=context.now_ts,
        )
        events = []
        if isinstance(result, dict):
            for item in list(result.get("items") or []):
                if not isinstance(item, dict):
                    continue
                events.append(
                    {
                        "type": "attachment_remote_media_ready",
                        "item": item,
                    }
                )
        return operation_tool_result(
            tool_type=self.tool_type,
            operation_result=result,
            success_events=events,
        )

    def _normalize_urls(self, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw_items = re.split(r"[\s,，;；]+", value)
        elif isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            raw_items = [value]
        urls: list[str] = []
        for item in raw_items:
            text = str(item or "").strip()
            if text.startswith(("http://", "https://")) and text not in urls:
                urls.append(text[:1000])
        return urls[:8]
