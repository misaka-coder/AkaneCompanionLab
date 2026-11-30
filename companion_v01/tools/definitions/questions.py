"""Model-facing schema shares all bounds with the question domain."""
from capcore import CapabilityToolSpec
from ..protocol.action_arguments import action_usage
from ...questions.service import (MAX_QUESTION_TEXT_LENGTH, MAX_OPTIONS, MAX_OPTION_LABEL_LENGTH,
                                  MAX_QUESTION_ID_LENGTH, QUESTION_KINDS)

_ID = {"type": "string", "minLength": 1, "maxLength": MAX_QUESTION_ID_LENGTH,
       "pattern": "^[A-Za-z0-9_.:-]+$"}
QUESTION_ACTION_FIELDS = {
    "publish": (("prompt",), ("kind", "options", "allow_custom", "goal_id")),
    "get": (("question_id",), ("detail",)),
    "list": ((), ("limit", "offset", "include_terminal")),
    "update": (("question_id", "expected_revision", "changes"), ()),
    "withdraw": (("question_id", "expected_revision"), ()),
    "close": (("question_id", "expected_revision"), ()),
}
QUESTION_FIELDS_SCHEMA = {
    "prompt": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": MAX_QUESTION_TEXT_LENGTH},
    "kind": {"type": "string", "enum": sorted(QUESTION_KINDS), "description": "publish 默认 single；update 省略则保持原值。text 不带选项。"},
    "options": {"type": "array", "maxItems": MAX_OPTIONS, "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"option_id": _ID, "label": {"type": "string", "minLength": 1, "maxLength": MAX_OPTION_LABEL_LENGTH}},
        "required": ["option_id", "label"]}},
    "allow_custom": {"type": "boolean", "description": "是否接受选项之外的文字回答；publish 默认 false，update 省略保持原值。"},
    "goal_id": {"type": "string", "maxLength": MAX_QUESTION_ID_LENGTH,
                "pattern": "^[A-Za-z0-9_.:-]*$", "description": "返回的 goalN 目标引用，仅关联；空串清除关联，兼容已有完整 ID。"},
}

QUESTION_TOOL_SPEC = CapabilityToolSpec(
    capability_id="manage_question", display_name="Manage a non-blocking question",
    description=(
        "publish 发布非阻塞问题并返回 questionN/revision/pending；未回答不表示同意。"
        "get 查看完整问题与真实回答，get(detail='full') 另含调度诊断；list 列出自身问题索引。"
        "kind=single/multiple/text；单选多选需至少两个带稳定 option_id 的选项，自由文本不带选项。"
        "allow_custom 允许选项之外的文字回答。goal_id 仅关联，不授予工具或自动执行权限。"
        "update/withdraw/close 携带准确 expected_revision；旧版答案拒绝，版本冲突先 get 后判断，未知引用用 list。"
        "withdraw 表示撤回不再需要的问题；close 表示结束收集。两者都只结束 pending，均不可重开，不会生成用户答案。"
        "变更返回状态与回执，不证明已展示或已读；答案随后作为真实人类输入接入原会话，accepted 不证明模型已消费。"
        "活跃委派 Agent 经 agent_message 向协调者汇总问题。QQ 修改需当前真实主人资格；接收端不可用时返回不可用。"
    ),
    input_schema={"type": "object", "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": list(QUESTION_ACTION_FIELDS), "description": action_usage(QUESTION_ACTION_FIELDS)},
            "question_id": {**_ID, "description": "工具返回的 questionN 短引用，兼容已有完整 ID。"},
            "detail": {"type": "string", "enum": ["standard", "full"],
                       "description": "仅 get：默认 standard 返回完整业务内容、真实回答与必要投递状态；full 另含调度回执及时间，不代表模型消费回执。"},
            "expected_revision": {"type": "integer", "minimum": 1, "maximum": 2**63 - 2},
            **QUESTION_FIELDS_SCHEMA,
            "changes": {"type": "object", "additionalProperties": False, "minProperties": 1,
                        "description": "仅 update：要替换的字段；省略保持原值。更换 kind 时一并提供匹配的 options。",
                        "properties": QUESTION_FIELDS_SCHEMA},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 20},
            "offset": {"type": "integer", "minimum": 0, "maximum": 2**63 - 1, "default": 0},
            "include_terminal": {"type": "boolean", "default": True},
        }, "required": ["action"]},
    output_schema={
        "type": "object",
        "properties": {
            "ok": {"type": "boolean"},
            "status": {"type": "string"},
            "reason": {"type": "string"},
            "question_id": {"type": "string"},
            "revision": {"type": "integer"},
            "question": {"type": ["object", "null"], "additionalProperties": True},
            "questions": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            "goal_id": {"type": ["string", "null"]},
            "answer": {"type": ["object", "null"], "additionalProperties": True},
            "next_offset": {"type": ["integer", "null"]},
            "receiver_available": {"type": "boolean"},
            "displayed": {"type": "boolean"},
            "guidance": {"type": "string"},
        },
        "required": ["ok", "status"],
        "additionalProperties": True,
    },
    risk="low", confirm="never", effects=("memory",), visible_in=("desktop", "qq", "web"),
    spec_version="1.2.0", schema_version=3, execution_class="sync", idempotency="effectful",
    max_result_bytes=524288,
)
