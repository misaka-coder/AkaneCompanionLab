"""Host-owned explicit recollection tool; ordinary memory storage stays in MemCore."""

from capcore import CapabilityToolSpec
from ..results.continuation import FINISH_TURN_PARAMETER


# MemoryNoteStoreMixin.accept_memory_note plus the manager's own guards: status
# is one of saved/accepted on success and unavailable/failed when the note could
# not be accepted. The remaining receipt fields travel as ``text``.
REMEMBER_EXPERIENCE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "笔记是否已被可靠受理；受理后仍要等回合结算才进入长期记忆。",
        },
        "status": {
            "type": "string",
            "enum": ["saved", "accepted", "unavailable", "failed"],
            "description": "saved 表示已进入长期记忆；accepted 表示已排队等待结算。",
        },
        "reason": {
            "type": "string",
            "description": "失败原因，例如 memory_note_turn_not_open 或 memory_note_source_conflict。",
        },
        "text": {
            "type": "string",
            "description": "可直接引用的回执正文，包含其余受理字段。",
        },
    },
    "required": ["ok"],
}


REMEMBER_EXPERIENCE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="remember_experience", display_name="Remember an experience",
    description=(
        "任务结束并完成最终回复后，系统可能将较长的工具调用及结果折叠成可回读的卡片。"
        "你可以在任务收尾时，用这个工具记下自己觉得重要、有意思，或希望以后记得的经历、感想和后续线索，"
        "并关联相关来源。content 是你写好的笔记。工具简短确认可靠受理；回合结算后追加到你当前作用域的记忆，"
        "不会自动发送给人或唤醒另一位 Agent。"
        "若记下笔记就是最后一步且无需向人回复，可设 finish_turn=true 沿共同协议静默收尾。"
    ),
    input_schema={"type": "object", "additionalProperties": False,
        "properties": {"content": {"type": "string", "minLength": 1, "maxLength": 12000},
                       "sources": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 2048},
                                   "maxItems": 16, "description": "相关 URL、BV、记忆或文件引用；只关联实际接触过的来源。"},
                       "finish_turn": dict(FINISH_TURN_PARAMETER)},
        "required": ["content"]},
    risk="low", confirm="never", effects=("memory",), visible_in=("desktop", "qq", "web"),
    output_schema=REMEMBER_EXPERIENCE_OUTPUT_SCHEMA,
    spec_version="1.1.0", schema_version=2, execution_class="sync", idempotency="effectful", max_result_bytes=512,
)
