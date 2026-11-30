"""Resolve existing Skill roots without exposing physical paths to the model."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def resolve_skill_roots(config_module: Any) -> tuple[Path, Path, Path]:
    """Return bundled, managed and execution-workspace roots without leaking them."""

    base_dir = Path(getattr(config_module, "BASE_DIR", Path(__file__).resolve().parents[2]))
    data_root = Path(getattr(config_module, "DATA_ROOT", base_dir / "users_data"))
    configured_workspace = str(getattr(config_module, "EXECUTION_WORKSPACE_ROOT", "") or "").strip()
    execution_workspace = Path(configured_workspace) if configured_workspace else data_root / "execution_workspace"
    return base_dir / "skills", data_root / "skills", execution_workspace
