"""Model previews over the existing artifact store, never a second result store."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile

from capcore import CapabilityResult, InvocationContext

from akane_plugin import ManagedArtifactDraft
from ..host_services.artifacts import ManagedArtifactSink, normalize_managed_artifact_reference
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from ...tools.contracts import ToolFollowupEnvelope


DEFAULT_PLUGIN_RESULT_PREVIEW_CHARS = 16_000


async def project_model_result(
    *,
    result: CapabilityResult,
    rendered: str,
    capability_id: str,
    context: InvocationContext,
    sink: ManagedArtifactSink | None,
    preview_chars: int,
    stored_material: str | None = None,
    prepared_preview: str | None = None,
) -> ToolFollowupEnvelope:
    """Save canonical JSON, or an explicitly supplied final display text, for paging.

The ordinary GeneratedFileService owns scope, storage and subsequent reads.
This function does not execute the capability again or request file delivery.
``prepared_preview`` is a caller-bounded but incomplete display of ``rendered``.
"""

    from ...tools.contracts import ToolFollowupEnvelope

    diagnostics = {"total_chars": len(rendered), "preview_budget_chars": preview_chars}
    if prepared_preview is None and len(rendered) <= preview_chars:
        return ToolFollowupEnvelope(
            content=rendered, producer_bounded=True, complete=True, diagnostics=diagnostics,
        )
    reference = None
    reason = "plugin_result_storage_unavailable"
    if sink is not None:
        try:
            # Use the existing file-backed artifact path, avoiding both an
            # additional inline byte ceiling and another full bytes copy.
            with tempfile.TemporaryDirectory(prefix="akane-plugin-result-") as directory:
                path = Path(directory) / "result.json"
                if stored_material is None:
                    with path.open("w", encoding="utf-8", newline="\n") as stream:
                        json.dump(result.content, stream, ensure_ascii=False, allow_nan=False, indent=2)
                    output_format = "json"
                    mime_type = "application/json"
                    summary = "同一次插件调用的完整结构化结果；用于续读，不代表已发送给用户。"
                else:
                    path = path.with_suffix(".txt")
                    path.write_text(str(stored_material), encoding="utf-8", newline="\n")
                    output_format = "txt"
                    mime_type = "text/plain"
                    summary = "同一次插件调用的最终模型展示文本；用于续读，不代表已发送给用户。"
                draft = ManagedArtifactDraft(
                    path=path, title=f"plugin-result-{capability_id}"[:120],
                    output_format=output_format, mime_type=mime_type,
                    summary=summary,
                    send_to_user=False,
                )
                created = await sink.materialize(draft, context=context, capability_id=capability_id)
                reference = normalize_managed_artifact_reference(created, draft=draft, capability_id=capability_id)
            if reference is None:
                reason = "plugin_result_storage_invalid_reference"
        except Exception:
            # A storage failure must not erase an already executed action or
            # expose physical paths/exception text in model feedback.
            reason = "plugin_result_storage_failed"
    preview = (rendered if prepared_preview is None else prepared_preview)[:preview_chars]
    diagnostics["shown_chars"] = len(preview)
    if reference is None:
        diagnostics["reason"] = reason
        return ToolFollowupEnvelope(
            content=(
                f"{preview}\n\n【结果展示不完整】完整结果材料未能保存（{reason}）。"
                "以上仅为预览，不能据此声称已读取全部结果；不要为续读自动重跑有副作用的动作。"
            ),
            producer_bounded=True, complete=False, diagnostics=diagnostics,
        )
    handle = reference["generated_handle"]
    material_kind = " JSON " if stored_material is None else "结果"
    diagnostics["result_handle"] = handle
    shown = (f"本页展示 {len(preview)} 字，共 {len(rendered)} 字。" if prepared_preview is None
             else "上面按项显示部分结果。")
    reader = (
        f'inspect_generated_file(target="{handle}", section="content")' if prepared_preview is None
        else 'capability_invoke(capability_id="inspect_generated_file", arguments='
             + json.dumps({"target": handle, "section": "content"}, ensure_ascii=False) + ")"
    )
    return ToolFollowupEnvelope(
        content=(
            f"{preview}\n\n【结果展示不完整】{shown}"
            f"同次执行的完整{material_kind}已保存为 {handle}，未自动发送。"
            f"需要完整数据时调用 {reader}；"
            "结果仍长时沿该读取工具返回的 cursor 继续，无需重新执行原工具。"
        ),
        producer_bounded=True, complete=False,
        continuation={"type": "inspect_generated_file", "target": handle, "section": "content"},
        diagnostics=diagnostics,
    )
