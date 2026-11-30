"""Stable recovery feedback, detection patterns and prompt cache layout."""

import re

GENERATION_TEMPERATURE = 0.8
GENERATION_RECOVERY_FEEDBACK = (
    "【宿主反馈】\n"
    "上一条输出无有效工具调用或可交付回复。基于当前请求和已有结果继续："
    "有剩余工作则调用工具，已完成则直接按当前 `<line>` 协议回复（沉默请用 `<silent/>`）；不要重做已完成操作或解释格式修正。"
)
GENERATION_EXTERNAL_TEXT_FEEDBACK = (
    "【宿主反馈】\n"
    "上一条回复格式不完整，本次未交付。请将完整回复放入 `<line emotion=\"...\">...</line>`（开启语音时附带 `<say>...</say>`），"
    "不要重做已完成操作或解释格式修正。"
)
GENERATION_HISTORY_RECORD_FEEDBACK = (
    "【宿主反馈】\n"
    "上一条输出是历史显示记录。请基于当前请求和已有结果，按当前 `<line>` 协议生成实际答复；有剩余操作则调用工具。"
)
GENERATION_PLAIN_TEXT_FEEDBACK = (
    "【宿主反馈】\n"
    "连续多次输出仍没有形成有效的工具调用或可交付回复。"
    "本次请直接用纯文本向用户说明当前实际完成度、已有证据和具体阻塞；"
    "不要输出标签或 JSON，不要调用工具，也不要把未完成事项写成已完成。"
)
_JSON_FRAGMENT_RE = re.compile(r'[{}]|"[A-Za-z_][A-Za-z0-9_]*"\s*:')
PROMPT_CACHE_LAYOUT_VERSION = "responses-unified-timeline-v3"
