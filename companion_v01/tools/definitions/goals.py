"""Single model-facing contract for the current Agent's durable work goal."""

from capcore import CapabilityToolSpec
from ...goals.service import (MAX_GOAL_TEXT_LENGTH, MAX_CHECKLIST_ITEMS,
    MAX_CHECKLIST_TEXT_LENGTH, MAX_GOAL_ID_LENGTH, GOAL_STATUSES)
from ..protocol.action_arguments import action_usage

GOAL_ACTION_FIELDS = {
    "get": ((), ("goal_id",)), "list": ((), ("limit", "offset")),
    "create": (("objective",), ("changes",)),
    "update": (("goal_id", "expected_revision", "changes"), ()),
    **{action: (("goal_id", "expected_revision"), ("changes",))
       for action in ("pause", "resume", "complete", "cancel")},
}
GOAL_INITIAL_FIELDS = frozenset({"completion_criteria", "progress", "next_step", "checklist"})
GOAL_CHANGE_PROPERTIES = {
    "objective": {"type": "string", "minLength": 1, "maxLength": MAX_GOAL_TEXT_LENGTH,
                  "pattern": "\\S", "description": "目标要达成什么；仅 update 或状态动作的 changes 可修改，create 用顶层 objective。"},
    "completion_criteria": {"type": "string", "maxLength": MAX_GOAL_TEXT_LENGTH, "description": "完成的判定标准；可选，不是每次都必填。"},
    "progress": {"type": "string", "maxLength": MAX_GOAL_TEXT_LENGTH, "description": "已有进展或最终完成结果。"},
    "next_step": {"type": "string", "maxLength": MAX_GOAL_TEXT_LENGTH, "description": "尚需执行的下一步；可选，空串清除。进入终态时省略会清空；显式提供仅作记录，不授权续跑。"},
    "blocker": {"type": "string", "maxLength": MAX_GOAL_TEXT_LENGTH, "description": "当前阻碍；空串清除，进入终态时省略会清空。create 不接受。"},
    "status": {"type": "string", "enum": sorted(GOAL_STATUSES), "description": "update 可设置；其他状态动作已决定状态，若提供必须一致。create 固定 active，不接受此字段。"},
    "checklist": {"type": ["array", "null"], "maxItems": MAX_CHECKLIST_ITEMS,
        "description": "整个清单的替换值；null 清除。勾选不会自动完成目标。",
        "items": {"type": "object", "additionalProperties": False,
            "properties": {"text": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": MAX_CHECKLIST_TEXT_LENGTH}, "done": {"type": "boolean"}},
            "required": ["text", "done"]}},
}

GOAL_TOOL_SPEC = CapabilityToolSpec(
    capability_id="manage_goal", display_name="Manage a persistent goal",
    description=(
        "用于跨轮次和上下文压缩保存当前持久会话的任务目标、进展与下一步（无明确可执行目标的普通聊天无需建目标）。"
        "get 读取当前或指定目标详情，list 分页列索引。"
        "create 用 objective，可用 changes 同时提供初始完成标准、进展、下一步和清单。"
        "update 用非空 changes；pause/resume/complete/cancel 可附 changes，在同一次版本更新中保存进展或结果。"
        "已有目标的变更携带最新 expected_revision；版本冲突时 get 后判断。"
        "active 是目标状态，armed 是本进程续跑资格，以 execution 回执为准；回复和清单不代表完成，也不授予权限。"
        "blocked 可被关联唤醒回访；pause 禁止关联唤醒，需 resume。用户停止、暂停或重启后不自动恢复续跑资格。"
        "complete/cancel 为不可重开的终态。QQ 渠道的创建与修改仅允许当前真实主人发起；get/list 为只读查询。"
    ),
    input_schema={"type": "object", "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": list(GOAL_ACTION_FIELDS), "default": "get", "description": action_usage(GOAL_ACTION_FIELDS)},
            "goal_id": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": MAX_GOAL_ID_LENGTH,
                        "description": "返回的 goalN 短引用；get 省略时读取当前目标。兼容已有完整 ID。"},
            "expected_revision": {"type": "integer", "minimum": 1, "maximum": 2**63 - 2, "description": "已有目标最近回执中的 revision；创建不传。"},
            "objective": {"type": "string", "minLength": 1, "pattern": "\\S", "maxLength": MAX_GOAL_TEXT_LENGTH, "description": "仅 create：要达成的目标。"},
            "changes": {"type": "object", "additionalProperties": False,
                "description": "仅包含要写入的字段；省略字段保留原值，终态的 next_step/blocker 默认清空。create 仅接受 completion_criteria/progress/next_step/checklist。update 必须非空。",
                "properties": GOAL_CHANGE_PROPERTIES},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 20, "description": "仅 list：每页返回条数，默认 20。"},
            "offset": {"type": "integer", "minimum": 0, "maximum": 2**63 - 1, "default": 0, "description": "仅 list：分页偏移量，默认 0。"},
        }},
    output_schema={"type": "object", "properties": {
        "ok": {"type": "boolean"}, "status": {"type": "string"}, "reason": {"type": "string"},
        "goal": {"type": ["object", "null"], "description": "Goal DTO without owner scope. Program results use scoped goalN references and retain full goal details."},
        "goals": {"type": "array", "items": {"type": "object"}},
        "execution": {"type": "object"}, "next_offset": {"type": ["integer", "null"]},
    }, "required": ["ok", "status"], "additionalProperties": True},
    risk="low", confirm="never", effects=("memory",), visible_in=("desktop", "qq", "web"),
    spec_version="1.2.0", schema_version=3, execution_class="sync", idempotency="effectful",
    max_result_bytes=524288,
)
