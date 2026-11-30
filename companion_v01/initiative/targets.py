"""Activity contracts shared by rule validation, tool discovery and turn execution."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Callable

from capcore import CapabilityToolSpec, validate_tool_spec_args

from .rules import InitiativeRuleError


def activity_options_schema(extra_properties=None):
    """One schema is used both for published options and runtime validation."""
    return {"type": "object", "additionalProperties": False, "properties": {
        "read_only": {"type": "boolean", "description": "本轮只使用活动明确允许的阅读和记经历工具；仍可聊天或静默。"},
        "wrap_up_after_minutes": {"type": "integer", "minimum": 1, "maximum": 43200,
            "description": "实际开始多少分钟后提醒收尾，默认 5；提醒不取消任务或关闭工具。"},
        **(extra_properties or {}),
    }}


def normalize_activity_options(options, *, schema=None):
    if options is not None and not isinstance(options, dict):
        raise InitiativeRuleError("initiative_execution_options_invalid")
    options = deepcopy(options) if options is not None else {}
    if "wrap_up_after_minutes" in options and type(options["wrap_up_after_minutes"]) is not int:
        raise InitiativeRuleError("initiative_execution_options_invalid")
    spec = CapabilityToolSpec(capability_id="initiative_options", display_name="活动选项", description="活动执行选项",
        input_schema=schema if schema is not None else activity_options_schema(),
        risk="low", confirm="never", effects=(), visible_in=())
    if not validate_tool_spec_args(spec, options).ok:
        raise InitiativeRuleError("initiative_execution_options_invalid")
    return options


@dataclass(frozen=True)
class ActivityPreparation:
    wake: bool = True
    context: str = ""
    silent_note: str = "本次没有新材料，未唤醒模型。"


@dataclass(frozen=True)
class ActivityTarget:
    target: str
    description: str
    guidance: Callable[[dict], str]
    wrap_up_message: str
    read_only_tools: frozenset[str]
    prepare: Callable[..., ActivityPreparation] | None = None
    manual_defaults: Callable[[dict], dict] | None = None
    check_available: Callable[[dict], None] | None = None
    options_schema: dict = field(default_factory=activity_options_schema)


class ActivityTargets:
    """An assembly-owned catalog, replaced as a whole; never globally registered."""

    def __init__(self, definitions=()):
        definitions_by_id = {}
        for definition in definitions:
            if definition.target == "chat" or definition.target in definitions_by_id:
                raise ValueError("initiative_activity_target_duplicate")
            definition = replace(definition, options_schema=deepcopy(definition.options_schema),
                                 read_only_tools=frozenset(definition.read_only_tools))
            definitions_by_id[definition.target] = definition
        self._definitions = MappingProxyType(definitions_by_id)

    @property
    def target_ids(self):
        return ("chat", *self._definitions)

    def require(self, target):
        if not isinstance(target, str) or target not in self._definitions:
            raise InitiativeRuleError("initiative_activity_unavailable")
        return self._definitions[target]

    def normalize_execution(self, target, options=None):
        if target == "chat":
            if options is not None and (not isinstance(options, dict) or options):
                raise InitiativeRuleError("initiative_execution_options_invalid")
            return target, {}
        definition = self.require(target)
        return target, normalize_activity_options(options, schema=definition.options_schema)

    @staticmethod
    def check_scope(scope):
        """Activities retain the original owner-private rule boundary."""
        if scope["profile_user_id"] != "master" or scope["session_id"] != "master" or scope["channel"] != "qq_private":
            raise InitiativeRuleError("activity_owner_required")

    def guidance(self, target, options):
        definition = self.require(target)
        lines = [definition.guidance(options)]
        if options.get("read_only"):
            lines.append("本次明确为只读：可以阅读和记经历，公开互动和主动发送工具不可用；仍可正常聊天或静默。")
        lines.append(f"本轮开始大约 {options.get('wrap_up_after_minutes', 5)} 分钟后会提醒收尾；提醒不取消任务或关闭工具。")
        return "\n".join(lines)

    def check_available(self, target, scope):
        definition = self.require(target)
        if definition.check_available is not None:
            definition.check_available(scope)

    def prepare(self, *, scope, record, decision_id):
        target, options = self.normalize_execution(record["target"], record.get("execution"))
        definition = self.require(target)
        self.check_scope(scope)
        self.check_available(target, scope)
        prepared = (definition.prepare(scope=scope, options=options, decision_id=decision_id)
                    if definition.prepare is not None else ActivityPreparation())
        return prepared, self.guidance(target, options)

    def tool_options_schema(self):
        schemas = []
        for definition in self._definitions.values():
            if definition.options_schema not in schemas:
                schemas.append(deepcopy(definition.options_schema))
        if not schemas:
            return {"type": "object", "additionalProperties": False}
        return schemas[0] if len(schemas) == 1 else {"anyOf": schemas}

    def description(self):
        return "；".join(["chat：普通提醒", *[
            f"{definition.target}：{definition.description}" for definition in self._definitions.values()]]) + "。"
