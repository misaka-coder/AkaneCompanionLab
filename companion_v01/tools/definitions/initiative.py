"""Contract for the single initiative tool: write, list, edit or drop a rule."""

from copy import deepcopy
from dataclasses import replace

from capcore import CapabilityToolSpec

# Success answers with a human-readable follow-up (rules, switch state, recent
# decisions) and mirrors machine-readable data into state_updates, so the
# program value is the receipt text; the shared ``_error`` helper adds a neutral
# reason. Both shapes are legitimate, so nothing is required.
INITIATIVE_RULE_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean", "description": "只有操作失败时出现，值为 false。"},
        "reason": {
            "type": "string",
            "description": "失败原因，例如 initiative_rule_not_found；成功时不出现。",
        },
        "text": {
            "type": "string",
            "description": "回执正文；规则条目与决定记录以正文呈现，机器可读副本另行写入会话状态。",
        },
    },
}

INITIATIVE_RULE_TOOL_SPEC = CapabilityToolSpec(
    capability_id="initiative_rule",
    display_name="安排或管理当前会话的未来定时/条件唤醒与主动提醒",
    description=(
        "在当前会话安排未来唤醒，沿用此处记忆。醒来后可按当前情况行动或静默；reason 原样回放。触发类型和格式见 trigger，condition 只在跨过阈值时触发一次。 "
        "主动搭话开关默认关闭；enable/disable 控制开关，status 查看。规则留在创建它的客户端与会话，群聊不可写；活动目标仅主人私聊可安排，检查外部来源用 timer/clock。 "
        "run 将一次活动提醒加入原会话队列；decide 记录本次理由，实际结果在执行或投递结束后结算。"
    ),
    input_schema={
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "action": {
                "type": "string",
                "enum": ["add", "list", "update", "remove", "status", "enable", "disable", "history", "decide", "run"],
                "description": (
                    "add 新建；list 查看规则；update 修改；remove 删除；"
                    "status 看开关与规则；enable/disable 开关主动搭话；"
                    "history 看最近的决定；decide 记录这次的理由；run 将一次活动提醒加入原会话队列。"
                ),
            },
            "target": {"type": "string", "enum": ["chat"],
                "description": "唤醒主题，都使用原会话；新规则默认 chat，update 省略保留原主题；run 必须选择活动主题。"},
            "execution": {"type": "object", "additionalProperties": False,
                "description": "活动的执行选项；update 提供时替换原选项。"},
            "goal_id": {"type": "string", "maxLength": 80,
                "description": "可选：使用 manage_goal 返回的 goalN 引用，只为当前真实作用域的该目标安排唤醒。目标暂停/终态/不存在时不唤醒；不填是独立提醒，不受目标完成影响。update 省略保留，空字符串解除关联；目标引用不授予权限或恢复授权，旧长ID仍可使用。"},
            "trigger": {
                "type": "object",
                "description": (
                    "触发条件。{\"kind\":\"timer\",\"after_minutes\":90}；"
                    "{\"kind\":\"clock\",\"at\":\"22:30\",\"repeat\":\"daily\"}；"
                    "{\"kind\":\"condition\",\"fact\":\"hunger\",\"op\":\"below\",\"value\":30}；"
                    "{\"kind\":\"date\",\"month\":3,\"day\":9}；"
                    "{\"kind\":\"any\",\"of\":[...]} 或 {\"kind\":\"all\",\"of\":[...]}。"
                    "fact 可用：hunger、energy、affection、minutes_since_user_message、"
                    "minutes_since_own_message、unanswered_own_messages、hour_of_day、weekday。"
                    "work_task_active 只有桌面端状态，QQ 私聊里观测不到，写了也不会响。"
                ),
            },
            "reason": {
                "type": "string",
                "maxLength": 400,
                "description": "为什么想开口。醒来时这句会原样给你看，写短、写傻都可以。",
            },
            "intent": {
                "type": "string",
                "maxLength": 400,
                "description": "醒来打算做什么；可以不写，醒来再想。",
            },
            "persistence": {
                "type": "string",
                "enum": ["once", "persistent"],
                "description": "once 本次开口或静默后结束；persistent 保留等待下一次。没有去浏览也正常结算，执行失败不消耗。默认 once。",
            },
            "expires_in_minutes": {
                "type": "integer",
                "minimum": 0,
                "maximum": 43200,
                "description": (
                    "规则的有效期（分钟），到时还没触发就作废，不再叫醒你；0 表示不限。"
                    "update 时传 0 可以清掉原有期限。"
                ),
            },
            "rule_id": {
                "type": "string",
                "maxLength": 80,
                "description": "update / remove / decide 使用返回的 ruleN 规则引用；仅在原会话与渠道有效，旧长 ID 仍可用。未知引用先 list/status；decide 省略时优先记录本次唤醒，否则用最近记录。",
            },
            "note": {
                "type": "string",
                "maxLength": 400,
                "description": "decide 时的理由原话，例如「他三小时前说去开会，现在大概还在忙」。",
            },
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": "list 分页起点；返回 has_more 为真时用 offset+20 继续看。",
            },
        },
        "required": ["action"],
    },
    risk="low",
    confirm="never",
    effects=("initiative_rule_write",),
    output_schema=INITIATIVE_RULE_OUTPUT_SCHEMA,
    spec_version="1.1.0",
    schema_version=2,
    visible_in=("qq", "desktop"),
    execution_class="sync",
    idempotency="effectful",
    max_result_bytes=8192,
)


def build_initiative_rule_spec(targets):
    """Publish exactly the activity catalog supplied by host assembly."""
    schema = deepcopy(INITIATIVE_RULE_TOOL_SPEC.input_schema)
    schema["properties"]["target"]["enum"] = list(targets.target_ids)
    schema["properties"]["target"]["description"] += targets.description()
    schema["properties"]["execution"] = {**targets.tool_options_schema(),
        "description": "活动的执行选项；update 提供时替换原选项。"}
    return replace(INITIATIVE_RULE_TOOL_SPEC,
        description=INITIATIVE_RULE_TOOL_SPEC.description + targets.description(), input_schema=schema, schema_hash="")
