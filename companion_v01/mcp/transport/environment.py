"""Resolve existing MCP executable, dotenv and environment references."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Mapping

from companion_v01.mcp.contracts import McpStdioDiscoveryError

_ENV_PLACEHOLDER_RE = re.compile(r"\$\{([A-Z_][A-Z0-9_]{0,79})\}")


_DOTENV_MAX_BYTES = 128 * 1024


def _hydrate_env_placeholders(env: dict[str, str], *, args: list[str], cwd: str | None = None) -> None:
    wanted = {match.group(1) for arg in args for match in _ENV_PLACEHOLDER_RE.finditer(str(arg or ""))}
    missing = {key for key in wanted if key not in env or env.get(key) == ""}
    if not missing:
        return

    dotenv_values: dict[str, str] = {}
    for env_path in _candidate_env_files(cwd):
        dotenv_values.update(_read_dotenv_values(env_path, missing - set(dotenv_values)))
        if missing.issubset(dotenv_values):
            break
    for key in missing:
        value = dotenv_values.get(key)
        if value:
            env[key] = value


def _expand_env_placeholders(args: list[str], env: Mapping[str, str]) -> list[str]:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        value = env.get(key)
        return str(value) if value else match.group(0)

    return [_ENV_PLACEHOLDER_RE.sub(replace, str(arg or "")) for arg in args]


def _resolve_runtime_env_and_args(
    *,
    raw_env: Any,
    args: list[str],
    cwd: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Resolve MCP env references before putting server-owned values in env.

    A common config is ``{"GITHUB_TOKEN": "${GITHUB_TOKEN}"}``. Merging that
    mapping first overwrites a real Host value with the literal placeholder and
    also prevents dotenv hydration because the placeholder only appears in the
    env mapping, not argv. Resolve against the Host/dotenv environment first,
    then merge the expanded server mapping.
    """

    env = os.environ.copy()
    raw_mapping = {str(key): str(value) for key, value in raw_env.items()} if isinstance(raw_env, Mapping) else {}
    raw_values = list(raw_mapping.values())
    _hydrate_env_placeholders(env, args=[*args, *raw_values], cwd=cwd)
    resolved_mapping = {key: _expand_env_placeholders([value], env)[0] for key, value in raw_mapping.items()}
    resolved_args = _expand_env_placeholders(args, {**env, **resolved_mapping})
    _require_resolved_placeholders(
        [*resolved_mapping.values(), *resolved_args],
        reason="mcp_credential_missing",
    )
    env.update(resolved_mapping)
    return env, resolved_args


def _require_resolved_placeholders(values: list[str], *, reason: str) -> None:
    missing = sorted({match.group(1) for value in values for match in _ENV_PLACEHOLDER_RE.finditer(str(value or ""))})
    if missing:
        # Names are configuration references, not credential values. Keeping
        # them visible makes the failure actionable without leaking secrets.
        raise McpStdioDiscoveryError(f"{str(reason or 'mcp_credential_missing')}:{','.join(missing)}")


def _resolve_stdio_command(command: str) -> tuple[str, list[str]]:
    """Return (executable, prefix_args) for the given command.

    Windows .cmd/.bat files must be passed directly to
    create_subprocess_exec. Wrapping them in cmd.exe /c breaks argument
    quoting when the script path and later arguments both contain spaces, which
    is common for npx plus Authorization headers.
    """
    text = str(command or "").strip()
    if not text:
        return text, []
    resolved = shutil.which(text) or text
    if sys.platform == "win32" and resolved.lower().endswith((".cmd", ".bat")):
        return resolved, []
    return resolved, []


def _candidate_env_files(cwd: str | None) -> list[Path]:
    paths: list[Path] = []
    if cwd:
        paths.append(Path(cwd) / ".env")
    paths.append(Path.cwd() / ".env")
    unique: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _read_dotenv_values(path: Path, keys: set[str]) -> dict[str, str]:
    if not keys or not path.is_file():
        return {}
    try:
        if path.stat().st_size > _DOTENV_MAX_BYTES:
            return {}
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}

    values: dict[str, str] = {}
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        if key not in keys:
            continue
        values[key] = _clean_dotenv_value(value)
    return values


def _clean_dotenv_value(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1]
    return text.strip()
