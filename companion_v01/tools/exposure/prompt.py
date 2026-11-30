"""Model-facing guidance over the tools actually attached to this request."""

from __future__ import annotations
from typing import Any




def build_native_tool_round_instruction(native_tools: list[dict[str, Any]] | None) -> str:
    del native_tools
    return (
        "[DIRECT NATIVE TOOL ACCESS]\n"
        "Rely on the attached request tool schemas for exact tool names, parameters, and descriptions. "
        "Emit native tool calls directly when needed; your final user-facing reply must follow the active client output schema."
    )
