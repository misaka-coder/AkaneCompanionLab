"""Per-generation character output protocol resolution and tail switch anchoring.

The static System Prompt always declares the default `<line>` text-only
baseline (`line_markup_text_v1`). Switching voice output on/off in settings
never mutates the System Prompt prefix and writes nothing to MemCore until a
real model request is actually prepared.

When a model request is prepared, `publish_output_protocol_snapshot` compares
the target protocol fingerprint against the latest persisted anchor in the
current `(namespace, compaction_generation)` timeline and appends at most one
trusted switch snapshot + full `<line>` example only when the protocol actually
changed (or when upgrading mid-generation from legacy JSON assistant history).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from companion_v01.channels.protocol import ClientCapability
from companion_v01.voice.policy import IRODORI_CAPTION_MAX_CHARS, character_speech_policy

SCENE_PRESENTATION_CAPABILITY = ClientCapability.SCENE_PRESENTATION.value
BASELINE_PROTOCOL_FINGERPRINT = "line_markup_text_v1"
SCENE_PROTOCOL_FINGERPRINT = "line_markup_scene_v1"
EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY = "_ephemeral_output_protocol_snapshot"
OUTPUT_PROTOCOL_EXPECT_VOICE_KEY = "_output_protocol_expect_voice"
OUTPUT_PROTOCOL_MODE_KEY = "_output_protocol_mode"


@dataclass(frozen=True)
class OutputProtocolSpec:
    mode: str
    fingerprint: str
    snapshot_text: str
    expect_voice: bool


def _text_mode_snapshot() -> str:
    return "\n".join(
        (
            "[输出协议切换｜纯文字模式]",
            "自本轮起，请使用纯文字演出标签格式回复（不再输出 style 属性与 <say> 标签）：",
            "每条台词写为 <line emotion=\"表情\">展示文字</line>；保持沉默时仅输出 <silent/>。",
            "可按情绪拆成多条 <line>；如需写入记忆元数据或状态更新，仅在末尾附加 <meta>{...}</meta>；独立代码放 <code>...</code>。",
            "完整示例：",
            "<line emotion=\"happy\">欢迎回来，今天辛苦啦！</line>",
            "<line emotion=\"shy\">刚才一直在等你呢。</line>",
        )
    )


def _scene_mode_snapshot() -> str:
    return "\n".join(
        (
            "[输出协议切换｜沉浸场景节拍模式]",
            "自本轮起，请按场景节拍输出 1~4 条 <line>：",
            "<line emotion=\"表情ID\" motion=\"idle或nod或shake或bounce\" advance=\"click\">对白文字</line>",
            "emotion 从当前服装可用表情里选；motion 仅限 idle/nod/shake/bounce；advance 通常为 click；保持沉默时仅输出 <silent/>。",
        )
    )


def _speech_mode_snapshot(
    *,
    language: str,
    style_mode: str,
    styles: dict[str, dict[str, str]],
    default_style: str = "",
) -> str:
    lang = str(language or "").strip() or "语音"
    lines = [
        f"[输出协议切换｜语音双文本模式（{lang}配音）]",
        "自本轮起，已开启语音输出。请改为语音双文本演出标签格式回复：",
        f"每条台词写为 <line emotion=\"表情\" style=\"语气描述\">展示文字<say>完整{lang}配音台词</say></line>；保持沉默时仅输出 <silent/>。",
        f"- <say>：必须为完整、自然、适合朗读的{lang}台词，与展示文字语义和情绪一致，不可省略；不要把括号动作或舞台说明写进 <say>。",
    ]
    if style_mode == "description":
        lines.append(
            f"- style：用简短自然语言描述这一句的语气与声音表演（不超过 {IRODORI_CAPTION_MAX_CHARS} 字符），不要写外貌或动作；无需特别指定时可省略。"
        )
        ex_style_1 = "親しみを込めて、優しく"
        ex_style_2 = "少し照れながら、小さな声で"
    elif styles:
        style_parts = [
            f"{name}（{meta['description']}）" if meta.get("description") else name
            for name, meta in styles.items()
        ]
        lines.append(f"- style：仅可从以下值中选择（默认 {default_style or next(iter(styles))}）：{', '.join(style_parts)}。")
        style_names = list(styles.keys())
        ex_style_1 = default_style if default_style in styles else style_names[0]
        ex_style_2 = next((s for s in style_names if s != ex_style_1), ex_style_1)
    else:
        lines.append("- style：无需指定，直接省略 style 属性。")
        ex_style_1 = ""
        ex_style_2 = ""

    lang_lower = lang.lower()
    is_japanese = ("日" in lang) or ("japanese" in lang_lower) or (lang_lower == "ja")
    is_chinese = ("中" in lang) or ("普通话" in lang) or ("chinese" in lang_lower) or (lang_lower.startswith("zh"))
    is_english = ("英" in lang) or ("english" in lang_lower) or (lang_lower == "en")
    if is_japanese:
        say_1 = "おかえりなさい、今日もお疲れさまでした！"
        say_2 = "さっきから、ずっと待っていたんですよ。"
    elif is_chinese:
        say_1 = "欢迎回来，今天辛苦啦！"
        say_2 = "刚才一直在等你呢。"
    elif is_english:
        say_1 = "Welcome back, you worked hard today!"
        say_2 = "I've been waiting for you."
    else:
        say_1 = f"完整自然的{lang}配音台词"
        say_2 = f"另一句自然{lang}配音台词"

    lines.append("完整示例：")
    if ex_style_1:
        lines.append(f"<line emotion=\"happy\" style=\"{ex_style_1}\">欢迎回来，今天辛苦啦！<say>{say_1}</say></line>")
        lines.append(f"<line emotion=\"shy\" style=\"{ex_style_2}\">刚才一直在等你呢。<say>{say_2}</say></line>")
    else:
        lines.append(f"<line emotion=\"happy\">欢迎回来，今天辛苦啦！<say>{say_1}</say></line>")
        lines.append(f"<line emotion=\"shy\">刚才一直在等你呢。<say>{say_2}</say></line>")
    return "\n".join(lines)


def resolve_output_protocol(engine: Any, request: Any, environment: Any) -> OutputProtocolSpec:
    """Determine the active `<line>` output protocol spec for one character request."""
    client_context = environment.client_context
    if client_context.has_capability(SCENE_PRESENTATION_CAPABILITY):
        return OutputProtocolSpec(
            mode="scene_presentation",
            fingerprint=SCENE_PROTOCOL_FINGERPRINT,
            snapshot_text=_scene_mode_snapshot(),
            expect_voice=False,
        )

    voice_enabled = bool(getattr(client_context, "voice_output", False))
    if voice_enabled:
        policy = character_speech_policy(engine, request.character_pack_id)
        language = str((policy or {}).get("language") or "").strip()
        if language:
            style_mode = str((policy or {}).get("style_mode") or "").strip()
            raw_styles = (policy or {}).get("styles")
            styles = (
                {
                    str(name): {
                        "profile_id": str((meta or {}).get("profile_id") or ""),
                        "description": str((meta or {}).get("description") or ""),
                    }
                    for name, meta in raw_styles.items()
                    if isinstance(meta, dict)
                }
                if isinstance(raw_styles, dict)
                else {}
            )
            default_style = str((policy or {}).get("default_style") or "").strip()
            digest_payload = json.dumps(
                {
                    "language": language,
                    "style_mode": style_mode,
                    "default_style": default_style,
                    "styles": {k: v.get("description", "") for k, v in sorted(styles.items())},
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            digest = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()[:16]
            return OutputProtocolSpec(
                mode="speech",
                fingerprint=f"line_markup_speech_v1:{digest}",
                snapshot_text=_speech_mode_snapshot(
                    language=language,
                    style_mode=style_mode,
                    styles=styles,
                    default_style=default_style,
                ),
                expect_voice=True,
            )

    return OutputProtocolSpec(
        mode="text",
        fingerprint=BASELINE_PROTOCOL_FINGERPRINT,
        snapshot_text=_text_mode_snapshot(),
        expect_voice=False,
    )


def publish_output_protocol_snapshot(engine: Any, request: Any, environment: Any) -> dict[str, Any]:
    """Reconcile the character output protocol anchor before reading MemCore projection."""
    if request.agent_config is not None:
        return {"ok": True, "written": False, "reason": "working_agent_skipped"}

    spec = resolve_output_protocol(engine, request, environment)
    if isinstance(request.request_projection_state, dict):
        request.request_projection_state[OUTPUT_PROTOCOL_EXPECT_VOICE_KEY] = spec.expect_voice
        request.request_projection_state[OUTPUT_PROTOCOL_MODE_KEY] = spec.mode
        request.request_projection_state.pop(EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY, None)

    manager = engine._memcore_manager_if_enabled() if callable(getattr(engine, "_memcore_manager_if_enabled", None)) else None
    if manager is None or not callable(getattr(manager, "reconcile_output_protocol_snapshot", None)):
        ephemeral = spec.snapshot_text if spec.fingerprint != BASELINE_PROTOCOL_FINGERPRINT else ""
        if ephemeral and isinstance(request.request_projection_state, dict):
            request.request_projection_state[EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY] = ephemeral
        return {"ok": True, "written": False, "reason": "memcore_unavailable", "ephemeral_snapshot": ephemeral}

    anchor_source_id = "" if request.current_input_transient else str(request.current_user_source_id or "").strip()
    receipt = manager.reconcile_output_protocol_snapshot(
        profile_user_id=request.profile_user_id,
        session_id=request.session_id,
        character_pack_id=request.character_pack_id,
        anchor_source_id=anchor_source_id,
        target_fingerprint=spec.fingerprint,
        baseline_fingerprint=BASELINE_PROTOCOL_FINGERPRINT,
        snapshot_text=spec.snapshot_text,
        protocol_mode=spec.mode,
    )
    ephemeral = str(receipt.get("ephemeral_snapshot") or "").strip()
    if ephemeral and isinstance(request.request_projection_state, dict):
        request.request_projection_state[EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY] = ephemeral
    return receipt


__all__ = [
    "BASELINE_PROTOCOL_FINGERPRINT",
    "EPHEMERAL_OUTPUT_PROTOCOL_STATE_KEY",
    "OUTPUT_PROTOCOL_EXPECT_VOICE_KEY",
    "OUTPUT_PROTOCOL_MODE_KEY",
    "OutputProtocolSpec",
    "SCENE_PROTOCOL_FINGERPRINT",
    "publish_output_protocol_snapshot",
    "resolve_output_protocol",
]
