"""Original Host composition profile, enabled Bots and default selection."""

from __future__ import annotations


import tomllib

from dataclasses import dataclass

from pathlib import Path

from typing import Any, Mapping


from companion_v01.bots.profiles import (
    BOT_PROFILE_SCHEMA_VERSION,
    BotConfig,
    parse_bot_config,
    _reject_unknown,
    _safe_id,
    _fail,
)

BOT_PROFILE_FILENAME = "bots.toml"

_ROOT_FIELDS = frozenset({"schema_version", "default_bot_id", "bots"})

_MAX_BOTS = 64


@dataclass(frozen=True, slots=True)
class BotHostProfile:
    schema_version: int
    default_bot_id: str
    bots: tuple[BotConfig, ...]

    @property
    def enabled_bots(self) -> tuple[BotConfig, ...]:
        return tuple(bot for bot in self.bots if bot.enabled)

    def require(self, bot_id: str) -> BotConfig:
        normalized = _safe_id(bot_id, field="bot_id")
        for bot in self.bots:
            if bot.bot_id == normalized:
                return bot
        _fail("bot_not_configured", field="bot_id", status="not_found")


def parse_bot_host_profile(payload: Any) -> BotHostProfile:
    if not isinstance(payload, Mapping):
        _fail("profile_root_must_be_table")
    _reject_unknown(payload, _ROOT_FIELDS, field="")
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        _fail("schema_version_must_be_integer", field="schema_version")
    if schema_version != BOT_PROFILE_SCHEMA_VERSION:
        _fail("unsupported_schema_version", field="schema_version", status="incompatible")

    raw_bots = payload.get("bots")
    if not isinstance(raw_bots, list):
        _fail("bots_must_be_array", field="bots")
    if not raw_bots:
        _fail("bot_required", field="bots")
    if len(raw_bots) > _MAX_BOTS:
        _fail("too_many_bots", field="bots")

    bots = tuple(parse_bot_config(item, field_prefix=f"bots.{index}") for index, item in enumerate(raw_bots))
    bot_ids: set[str] = set()
    memory_spaces: set[str] = set()
    for index, bot in enumerate(bots):
        if bot.bot_id in bot_ids:
            _fail("duplicate_bot_id", field=f"bots.{index}.bot_id")
        if bot.memory_space_id in memory_spaces:
            _fail("duplicate_memory_space_id", field=f"bots.{index}.memory_space_id")
        bot_ids.add(bot.bot_id)
        memory_spaces.add(bot.memory_space_id)

    enabled_ids = {bot.bot_id for bot in bots if bot.enabled}
    if not enabled_ids:
        _fail("enabled_bot_required", field="bots")
    default_bot_id = _safe_id(payload.get("default_bot_id"), field="default_bot_id")
    if default_bot_id not in enabled_ids:
        _fail("default_bot_must_be_enabled", field="default_bot_id")
    return BotHostProfile(
        schema_version=schema_version,
        default_bot_id=default_bot_id,
        bots=bots,
    )


def load_bot_host_profile(path: Path) -> BotHostProfile:
    try:
        with Path(path).open("rb") as profile_file:
            payload = tomllib.load(profile_file)
    except FileNotFoundError:
        _fail("bot_profile_not_found", status="unavailable")
    except (OSError, tomllib.TOMLDecodeError):
        _fail("bot_profile_unreadable")
    return parse_bot_host_profile(payload)
