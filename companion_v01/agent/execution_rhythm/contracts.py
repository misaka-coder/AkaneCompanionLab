"""Execution Rhythm configuration contracts, rule defaults and runtime records."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping

SCHEMA_VERSION = 1

RULE_IDS = (
    "context_pressure",
    "unanchored_read_streak",
    "subagent_guidance",
    "repeated_tool_friction",
)

INJECTION_MODES = ("append_event", "ephemeral_once")
TRIGGER_ORIGINS = ("parent_chat", "human_working_session", "delegated_by_agent")

REMINDER_PREFIX = "【执行节律提醒（非用户新指令）】"

DEFAULT_PLACEHOLDERS: dict[str, tuple[str, ...]] = {
    "context_pressure": ("pressure_pct", "current_tokens", "trigger_tokens", "tool_rounds"),
    "unanchored_read_streak": ("read_streak", "tool_rounds", "rounds_since_anchor"),
    "subagent_guidance": ("tool_rounds", "read_streak", "rounds_since_anchor"),
    "repeated_tool_friction": ("error_streak", "tool_rounds", "last_error_summary"),
}


def default_rules_payload() -> list[dict[str, Any]]:
    """Return built-in default rules ordered for UI presentation and evaluation."""
    return [
        {
            "id": "context_pressure",
            "title": "逼近工作压缩水位",
            "description": "接近工作压缩阈值且任务未结束时，提醒更新同一份可接续工作检查点，保留证据、排除项和下一步最小验证。",
            "enabled": True,
            "injectionMode": "append_event",
            "thresholdPct": 80,
            "hysteresisPct": 70,
            "cooldownRounds": 0,
            "maxTriggersPerTurn": 0,
            "scopes": ["parent_chat", "human_working_session", "delegated_by_agent"],
            "suppressIfActiveGoal": False,
            "suppressIfRunningSubagent": False,
            "promptTemplate": (
                "当前上下文输入约 {current_tokens} / {trigger_tokens} tokens（{pressure_pct}%），接近工作压缩线。"
                "\n本提醒对主会话、人类工作会话和 Agent 委派的子代理同样适用，与模型和执行模式无关。"
                "任务尚未结束时，下一步先用已授权的文件工具创建或更新本任务的一份临时工作文档，再继续读取或实现；"
                "已有文档就更新同一份，不另起一份。向协调者发送阶段汇报不能代替检查点文档。"
                "使用已授权的工作目录，不覆盖无关文件；只读任务不因此获得写文件权限。"
                "\n文档只记录能直接接续工作的内容："
                "1. 当前目标及用户最新约束；"
                "2. 已确认的事实与证据位置（文件、符号、必要行段或可回读引用）；"
                "3. 已排除的方向及排除依据；"
                "4. 尚未证实的假设，与事实明确区分；"
                "5. 已改动文件、验证结果与未完成事项；"
                "6. 下一步最小验证动作：查哪里、验证什么、什么结果能推进或排除假设。"
                "\n不复制大段源码、日志或整轮对话，不写入凭据；检查点不等于结论，不要求强行结束排查或提交代码。"
                "写完后在已有目标进度中记录文档路径；后续每次接近压缩前继续更新同一份文档。"
                "压缩后先读这份文档，再按需回读证据；"
                "没有新的疑点或证据变化，不重新进行已完成的大范围读取。"
                "若无法写文件，将最小检查点记录到已有目标进度中；若也无可用目标，则在本轮回复中明确交接，"
                "不声称已落盘。"
            ),
        },
        {
            "id": "unanchored_read_streak",
            "title": "连续只读探索未锚定进度",
            "description": "连续多轮只读且进度未锚定时，提醒先说明新验证问题与精准定位，避免同版本同范围重复读取并按需同步阶段进展；已有活跃目标时宽限一个周期后仍会触发。",
            "enabled": True,
            "injectionMode": "append_event",
            "streakThreshold": 6,
            "cooldownRounds": 4,
            "maxTriggersPerTurn": 3,
            "scopes": ["parent_chat", "human_working_session", "delegated_by_agent"],
            "suppressIfActiveGoal": True,
            "suppressIfRunningSubagent": False,
            "promptTemplate": (
                "已连续 {read_streak} 轮只读排查（距上次成功锚定 {rounds_since_anchor} 轮）。"
                "若方向已明确，可直接推进修改，或按需用 manage_goal 建立或更新目标进展与阶段清单；长程推进时向用户或请求方简要同步当前阶段进展与下一步验证目标。"
                "下一次读取前，先说明本次要验证的具体问题与新疑点；优先搜索符号、调用点并读取必要行段。"
                "同文件同 revision、同页或同范围已有前文证据时，不无故重复读取；只有多个读取分别对应明确、独立的待验证问题时才并发，避免并发整篇读取多个大文件。"
                "记录本次证据推进或排除了什么，避免没有新疑点却重复已完成的读取。"
            ),
        },
        {
            "id": "subagent_guidance",
            "title": "可拆分任务建议子代理",
            "description": "长程多轮推进且存在独立分支时提醒可按需拆分给子代理；已有运行中子代理或当前由 Agent 委派时默认抑制。",
            "enabled": True,
            "injectionMode": "append_event",
            "streakThreshold": 8,
            "cooldownRounds": 6,
            "maxTriggersPerTurn": 2,
            "scopes": ["parent_chat", "human_working_session"],
            "suppressIfActiveGoal": False,
            "suppressIfRunningSubagent": True,
            "promptTemplate": (
                "本回合已推进 {tool_rounds} 轮工具调用。"
                "若当前存在彼此独立的调研、多文件检查或测试迁移分支，可按需用 spawn_subagent 拆分并行处理；单线任务继续推进即可，长程推进时注意向用户或请求方同步阶段进展。"
            ),
        },
        {
            "id": "repeated_tool_friction",
            "title": "连续工具受挫提醒",
            "description": "连续多轮工具调用失败、冲突或校验拒绝时提醒先核对真实源码与契约，避免原地重复试错。",
            "enabled": True,
            "injectionMode": "append_event",
            "streakThreshold": 3,
            "cooldownRounds": 3,
            "maxTriggersPerTurn": 3,
            "scopes": ["parent_chat", "human_working_session", "delegated_by_agent"],
            "suppressIfActiveGoal": False,
            "suppressIfRunningSubagent": False,
            "promptTemplate": (
                "已连续 {error_streak} 轮工具调用出现失败或冲突（最近：{last_error_summary}）。"
                "建议先核对真实源码、路径或接口返回契约，再继续修改或重试。"
            ),
        },
    ]


def default_config_payload() -> dict[str, Any]:
    return {
        "enabled": True,
        "rules": default_rules_payload(),
    }


@dataclass(frozen=True, slots=True)
class ExecutionRhythmRuleConfig:
    id: str
    title: str
    description: str
    enabled: bool = True
    injection_mode: str = "append_event"
    threshold_pct: int = 80
    hysteresis_pct: int = 70
    streak_threshold: int = 6
    cooldown_rounds: int = 4
    max_triggers_per_turn: int = 2
    scopes: tuple[str, ...] = TRIGGER_ORIGINS
    suppress_if_active_goal: bool = False
    suppress_if_running_subagent: bool = False
    prompt_template: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "enabled": bool(self.enabled),
            "injectionMode": self.injection_mode,
            "cooldownRounds": int(self.cooldown_rounds),
            "maxTriggersPerTurn": int(self.max_triggers_per_turn),
            "scopes": list(self.scopes),
            "suppressIfActiveGoal": bool(self.suppress_if_active_goal),
            "suppressIfRunningSubagent": bool(self.suppress_if_running_subagent),
            "promptTemplate": self.prompt_template,
            "placeholders": list(DEFAULT_PLACEHOLDERS.get(self.id, ())),
        }
        if self.id == "context_pressure":
            payload["thresholdPct"] = int(self.threshold_pct)
            payload["hysteresisPct"] = int(self.hysteresis_pct)
        else:
            payload["streakThreshold"] = int(self.streak_threshold)
        return payload


@dataclass(frozen=True, slots=True)
class ExecutionRhythmConfig:
    enabled: bool = True
    rules: tuple[ExecutionRhythmRuleConfig, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "rules": [rule.to_dict() for rule in self.rules],
        }

    def rule_map(self) -> dict[str, ExecutionRhythmRuleConfig]:
        return {rule.id: rule for rule in self.rules}


@dataclass(frozen=True, slots=True)
class ToolBatchTelemetry:
    round_index: int
    tool_types: tuple[str, ...]
    read_only_only: bool
    has_anchoring: bool
    has_execution: bool
    has_failure: bool
    failure_summary: str
    result_chars: int
    has_confirmed_execution: bool | None = None
    has_missing_result: bool = False
    has_queued_only: bool = False


@dataclass(frozen=True, slots=True)
class RhythmEvaluationContext:
    trigger_origin: str
    session_id: str
    is_subagent: bool
    tool_rounds: int
    read_streak: int
    rounds_since_anchor: int
    error_streak: int
    last_error_summary: str
    has_active_goal: bool
    has_running_subagent: bool
    current_tokens: int
    trigger_tokens: int
    pressure_pct: float
    pressure_source: str
    working_generation_token: str


@dataclass(frozen=True, slots=True)
class RhythmTriggerEvent:
    timestamp: int
    session_id: str
    trigger_origin: str
    rule_id: str
    rule_title: str
    outcome: str  # "triggered" | "suppressed"
    reason: str
    injection_mode: str
    delivery_channel: str
    detail: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": int(self.timestamp),
            "sessionId": self.session_id,
            "triggerOrigin": self.trigger_origin,
            "ruleId": self.rule_id,
            "ruleTitle": self.rule_title,
            "outcome": self.outcome,
            "reason": self.reason,
            "injectionMode": self.injection_mode,
            "deliveryChannel": self.delivery_channel,
            "detail": dict(self.detail),
        }


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def normalize_rhythm_config(raw: Any) -> ExecutionRhythmConfig:
    """Coerce partial or external JSON into a validated ExecutionRhythmConfig."""
    defaults = {item["id"]: item for item in default_rules_payload()}
    raw_dict = raw if isinstance(raw, Mapping) else {}
    enabled = bool(raw_dict.get("enabled", True))
    raw_rules = raw_dict.get("rules")
    by_id: dict[str, Mapping[str, Any]] = {}
    if isinstance(raw_rules, list):
        for item in raw_rules:
            if isinstance(item, Mapping):
                rid = str(item.get("id") or "").strip()
                if rid in defaults:
                    by_id[rid] = item

    normalized: list[ExecutionRhythmRuleConfig] = []
    for rid in RULE_IDS:
        base = defaults[rid]
        override = by_id.get(rid, {})
        mode = str(override.get("injectionMode", override.get("injection_mode", base["injectionMode"])) or "").strip()
        if mode not in INJECTION_MODES:
            mode = base["injectionMode"]
        raw_scopes = override.get("scopes", base["scopes"])
        if isinstance(raw_scopes, (list, tuple)):
            scopes = tuple(
                dict.fromkeys(
                    str(s).strip() for s in raw_scopes if str(s).strip() in TRIGGER_ORIGINS
                )
            )
        else:
            scopes = tuple(base["scopes"])
        template = str(
            override.get("promptTemplate", override.get("prompt_template", base["promptTemplate"])) or ""
        ).strip()
        if not template:
            template = base["promptTemplate"]
        if len(template) > 1200:
            template = template[:1200].rstrip()

        threshold_pct = _bounded_int(
            override.get("thresholdPct", override.get("threshold_pct", base.get("thresholdPct", 80))),
            default=int(base.get("thresholdPct", 80)),
            minimum=50,
            maximum=99,
        )
        hysteresis_pct = _bounded_int(
            override.get("hysteresisPct", override.get("hysteresis_pct", base.get("hysteresisPct", 70))),
            default=int(base.get("hysteresisPct", 70)),
            minimum=20,
            maximum=max(20, threshold_pct - 5),
        )
        streak_threshold = _bounded_int(
            override.get("streakThreshold", override.get("streak_threshold", base.get("streakThreshold", 6))),
            default=int(base.get("streakThreshold", 6)),
            minimum=2,
            maximum=50,
        )
        cooldown_rounds = _bounded_int(
            override.get("cooldownRounds", override.get("cooldown_rounds", base["cooldownRounds"])),
            default=int(base["cooldownRounds"]),
            minimum=0,
            maximum=30,
        )
        max_per_turn = _bounded_int(
            override.get("maxTriggersPerTurn", override.get("max_triggers_per_turn", base["maxTriggersPerTurn"])),
            default=int(base["maxTriggersPerTurn"]),
            minimum=0,
            maximum=20,
        )
        normalized.append(
            ExecutionRhythmRuleConfig(
                id=rid,
                title=base["title"],
                description=base["description"],
                enabled=bool(override.get("enabled", base["enabled"])),
                injection_mode=mode,
                threshold_pct=threshold_pct,
                hysteresis_pct=hysteresis_pct,
                streak_threshold=streak_threshold,
                cooldown_rounds=cooldown_rounds,
                max_triggers_per_turn=max_per_turn,
                scopes=scopes,
                suppress_if_active_goal=bool(
                    override.get("suppressIfActiveGoal", override.get("suppress_if_active_goal", base["suppressIfActiveGoal"]))
                ),
                suppress_if_running_subagent=bool(
                    override.get("suppressIfRunningSubagent", override.get("suppress_if_running_subagent", base["suppressIfRunningSubagent"]))
                ),
                prompt_template=template,
            )
        )
    return ExecutionRhythmConfig(enabled=enabled, rules=tuple(normalized))


__all__ = [
    "DEFAULT_PLACEHOLDERS",
    "ExecutionRhythmConfig",
    "ExecutionRhythmRuleConfig",
    "INJECTION_MODES",
    "REMINDER_PREFIX",
    "RULE_IDS",
    "RhythmEvaluationContext",
    "RhythmTriggerEvent",
    "SCHEMA_VERSION",
    "TRIGGER_ORIGINS",
    "ToolBatchTelemetry",
    "default_config_payload",
    "default_rules_payload",
    "normalize_rhythm_config",
]
