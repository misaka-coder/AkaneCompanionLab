"""One source-independent initial presentation; never an execution grant.

[关系说明] ../docs/exposure.md#初始模式与会话覆盖
"""
from __future__ import annotations

from types import MappingProxyType


INITIAL_PRESENTATION_VERSION = 1
DEFAULT_EXPOSURE_MODE = "on_demand"

# Exact IDs only. Admission still belongs to the current client/domain/provider.
# Keep discovery reachable using its existing fixed-entry enforcement.
RESIDENT_TOOL_NAMES = (
    # Discovery/control spine: demoted tools stay reachable through these.
    "capability_search", "capability_list", "capability_load", "capability_invoke",
    "capability_exec", "manage_tool_exposure",
    # Core work loop.
    "project_inspect", "write_file", "edit", "apply_patch", "run_command",
    "read_task_output", "cancel_task",
    # Frequent cross-task lookups and delivery. Conversation directory stays
    # on demand because browsing/opening/timeline already point to it.
    "web_search", "browse_memory", "open_memory", "read_memory_timeline",
    "send_file",
    # Long-running goals and agent coordination.
    "manage_goal", "agent_message", "spawn_subagent",
)
# Reachable via full catalog (capability_list/search/load/invoke), omitted from
# both native declarations and the short on-demand directory by default.
CATALOG_ONLY_TOOL_NAMES = (
    "load_mcp", "invoke_mcp", "write_command_input",
)
INITIAL_TOOL_MODES = MappingProxyType({
    **{name: "resident" for name in RESIDENT_TOOL_NAMES},
    **{name: "catalog_only" for name in CATALOG_ONLY_TOOL_NAMES},
})


def initial_exposure_mode(capability_id: str) -> str:
    """Resolve a legal ID's initial display without reading handlers or profiles."""
    return INITIAL_TOOL_MODES.get(capability_id, DEFAULT_EXPOSURE_MODE)
