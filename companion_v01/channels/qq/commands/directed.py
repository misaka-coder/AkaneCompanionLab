"""QQ slash entries for one host-validated character or service turn."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from companion_v01.conversation.targets import DialogueRegistry, DialogueTarget
from .parser import COMMANDS, QQCommandDefinition, split_qq_command


@dataclass(frozen=True)
class DirectedInput:
    target: DialogueTarget | None
    body: str
    error: str = ""


def parse_directed_dialogue(
    registry: DialogueRegistry, message: str, *, default_pack: str, plugin_broker: Any = None,
) -> DirectedInput | None:
    parts = split_qq_command(message)
    if parts is None:
        return None
    command, body = parts
    if command in {c.name.casefold() for c in COMMANDS}:
        return None
    if plugin_broker is not None and plugin_broker.handles("/" + command):
        return None
    packs = registry.packs()
    services = [s for s in registry.services.values() if s.command.casefold() == command]
    if services and command in packs:
        return DirectedInput(None, body, "dialogue_command_conflict")
    if services:
        # Session preferences can retain filesystem casing (e.g. Cecilia on
        # Windows). Bind the service and its memory to the catalog's real ID.
        service_pack = packs.get(default_pack.casefold(), "") if default_pack else ""
        if default_pack and not service_pack:
            return DirectedInput(None, body, "dialogue_target_unavailable")
        target = DialogueTarget("service", services[0].id, service_pack)
    elif command in packs:
        target = DialogueTarget("character", packs[command])
    else:
        return None
    try:
        registry.validate(target)
        if target.kind == "service":
            registry.service_persona(target)
    except ValueError as exc:
        return DirectedInput(None, body, str(exc))
    return DirectedInput(target, body, "dialogue_body_required" if not body.strip() else "")


def build_directed_help(registry: DialogueRegistry, plugin_broker: Any = None) -> tuple[QQCommandDefinition, ...]:
    entries = []
    if registry.packs():
        entries.append(
            QQCommandDefinition(
                "角色包ID", "角色", "/<角色包ID> 正文", "只对话这一句；ID 见 /角色 列表。", "directed"
            )
        )
    for service in registry.services.values():
        parsed = parse_directed_dialogue(registry, f"/{service.command} 正文", default_pack="", plugin_broker=plugin_broker)
        if parsed is not None and not parsed.error:
            entries.append(
                QQCommandDefinition(
                    service.command, "角色", f"/{service.command} 正文", "单次对话，服务当前主角色。", "directed"
                )
            )
    return tuple(entries)
