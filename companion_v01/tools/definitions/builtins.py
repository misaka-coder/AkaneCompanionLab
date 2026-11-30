"""Built-in model tool tables; semantic authority stays in their original specs."""
from __future__ import annotations

from typing import Any, Mapping
from ..contracts import ToolMetadata
from ..traits import project_tool_metadata
from .browser import BROWSER_PAGE_TOOL_SPEC, OPEN_BROWSER_TOOL_SPEC, WEB_SEARCH_TOOL_SPEC
from .memory import BROWSE_MEMORY_TOOL_SPEC, LOAD_CHARACTER_CONTEXT_TOOL_SPEC, OPEN_MEMORY_TOOL_SPEC, READ_MEMORY_TIMELINE_TOOL_SPEC, RETRIEVE_MEMORY_TOOL_SPEC
from .attachment import CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC, INSPECT_ATTACHMENT_TOOL_SPEC, LOAD_MATERIAL_TOOL_SPEC, READ_ATTACHMENT_SECTION_TOOL_SPEC, RETRY_ATTACHMENT_TOOL_SPEC
from .media import FETCH_MEDIA_FROM_URL_TOOL_SPEC, INSPECT_MEDIA_INFO_TOOL_SPEC, OPEN_MUSIC_SEARCH_TOOL_SPEC
from .workspace import INSPECT_GENERATED_FILE_TOOL_SPEC, LIST_WORKSPACE_TOOL_SPEC, MANAGE_GENERATED_FILE_TOOL_SPEC, READ_WORKSPACE_TOOL_SPEC, REGISTER_WORKSPACE_ITEMS_TOOL_SPEC
from .delivery import ONEBOT_ACTION_TOOL_SPEC, SEND_AUDIO_TOOL_SPEC, SEND_FILE_TOOL_SPEC, SEND_MUSIC_CARD_TOOL_SPEC, SEND_STICKER_TOOL_SPEC
from .execution import EXEC_CANCEL_TOOL_SPEC, EXEC_INPUT_TOOL_SPEC, EXEC_RUN_TOOL_SPEC, EXEC_STATUS_TOOL_SPEC
from .skills import LOAD_SKILL_TOOL_SPEC, MANAGE_SKILL_TOOL_SPEC
from .mcp import INVOKE_MCP_TOOL_SPEC, LOAD_MCP_TOOL_SPEC, MCP_MANAGE_TOOL_SPEC
from .extensions import MANAGE_EXTENSION_TOOL_SPEC
from .project_workspace import MANAGE_PROJECT_WORKSPACE_TOOL_SPEC, PROJECT_INSPECT_TOOL_SPEC, WORKSPACE_EDIT_TOOL_SPEC, WORKSPACE_PATCH_TOOL_SPEC, WORKSPACE_WRITE_TOOL_SPEC
from .discovery import CAPABILITY_LOAD_TOOL_SPEC, CAPABILITY_SEARCH_TOOL_SPEC
from .orchestration import CAPABILITY_EXEC_TOOL_SPEC
from .text_cards import RENDER_CARD_TOOL_SPEC
from .initiative import INITIATIVE_RULE_TOOL_SPEC
from .memory_notes import REMEMBER_EXPERIENCE_TOOL_SPEC
from .goals import GOAL_TOOL_SPEC
from .questions import QUESTION_TOOL_SPEC
from .rooms import AGENT_ROOM_TOOL_SPEC


# Existing schema exports are aliases of the canonical specs, not a second definition.
INSPECT_MEDIA_INFO_INPUT_SCHEMA = INSPECT_MEDIA_INFO_TOOL_SPEC.input_schema
LOAD_CHARACTER_CONTEXT_INPUT_SCHEMA = LOAD_CHARACTER_CONTEXT_TOOL_SPEC.input_schema
INSPECT_ATTACHMENT_INPUT_SCHEMA = INSPECT_ATTACHMENT_TOOL_SPEC.input_schema
LOAD_MATERIAL_INPUT_SCHEMA = LOAD_MATERIAL_TOOL_SPEC.input_schema
READ_ATTACHMENT_SECTION_INPUT_SCHEMA = READ_ATTACHMENT_SECTION_TOOL_SPEC.input_schema
LIST_WORKSPACE_INPUT_SCHEMA = LIST_WORKSPACE_TOOL_SPEC.input_schema
READ_WORKSPACE_INPUT_SCHEMA = READ_WORKSPACE_TOOL_SPEC.input_schema
INSPECT_GENERATED_FILE_INPUT_SCHEMA = INSPECT_GENERATED_FILE_TOOL_SPEC.input_schema


# Supplemental classification only; schema, risk and confirmation come from ToolSpec.
_BUILTIN_TOOL_CLASSIFICATION: dict[str, dict[str, Any]] = {
    'manage_goal': {'family': 'goals', 'operation': 'write', 'default_round_budget': 3},
    'manage_question': {'family': 'questions', 'operation': 'write', 'default_round_budget': 4},
    'agent_room': {'family': 'agents', 'operation': 'write', 'default_round_budget': 8},
    'remember_experience': {'family': 'memory', 'operation': 'write', 'default_round_budget': 3},
    'retrieve_memory': {'family': 'memory', 'default_round_budget': 3},
    'read_memory_timeline': {'family': 'memory', 'default_round_budget': 3},
    'browse_memory': {'family': 'memory', 'default_round_budget': 3},
    'open_memory': {'family': 'memory', 'default_round_budget': 3},
    'load_character_context': {'family': 'character_context', 'default_round_budget': 3},
    'web_search': {'family': 'web_research', 'default_round_budget': 8},
    'browser_page': {'family': 'browser_control', 'operation': 'mixed', 'default_round_budget': 16},
    'open_music_search': {'family': 'music_request', 'operation': 'control', 'default_round_budget': 4},
    'fetch_media_from_url': {'family': 'media_fetch', 'operation': 'control', 'default_round_budget': 4},
    'inspect_attachment': {'family': 'file_workspace', 'default_round_budget': 3},
    'load_images': {'family': 'file_workspace', 'default_round_budget': 4},
    'retry_attachment': {'family': 'file_workspace', 'operation': 'control', 'default_round_budget': 3},
    'clear_attachment_focus': {'family': 'file_workspace', 'operation': 'control', 'default_round_budget': 3},
    'read_attachment_section': {'family': 'file_workspace', 'default_round_budget': 3},
    'list_material_directory': {'family': 'file_workspace', 'default_round_budget': 4},
    'read_material_files': {'family': 'file_workspace', 'default_round_budget': 4},
    'register_material_files': {'family': 'file_workspace', 'operation': 'control', 'default_round_budget': 4},
    'inspect_generated_file': {'family': 'file_workspace', 'default_round_budget': 3},
    'manage_generated_file': {'family': 'file_workspace', 'operation': 'control', 'default_round_budget': 3},
    'send_file': {'family': 'file_handoff', 'operation': 'control', 'default_round_budget': 3},
    'render_card': {'family': 'file_authoring', 'operation': 'write'},
    'initiative_rule': {'family': 'initiative', 'operation': 'control', 'default_round_budget': 3},
    'send_audio': {'family': 'qq_audio_delivery', 'operation': 'control', 'default_round_budget': 3},
    'send_sticker': {'family': 'social_delivery', 'operation': 'control', 'default_round_budget': 3},
    'send_music_card': {'family': 'qq_music_delivery', 'operation': 'control', 'default_round_budget': 3},
    'inspect_media_info': {'family': 'media_workbench', 'default_round_budget': 3},
    'run_command': {'family': 'execution', 'operation': 'control', 'default_round_budget': 4, 'background': True},
    'read_task_output': {'family': 'execution', 'default_round_budget': 4},
    'cancel_task': {'family': 'execution', 'operation': 'control', 'default_round_budget': 3},
    'write_command_input': {'family': 'execution', 'operation': 'control', 'default_round_budget': 4},
    'load_skill': {'family': 'skill', 'default_round_budget': 4},
    'manage_skill': {'family': 'skill', 'operation': 'control', 'default_round_budget': 4},
    'mcp_manage': {'family': 'mcp', 'operation': 'control', 'default_round_budget': 4},
    'manage_extension': {'family': 'extension', 'operation': 'control', 'default_round_budget': 4},
    'load_mcp': {'family': 'mcp', 'default_round_budget': 4},
    'invoke_mcp': {'family': 'mcp', 'operation': 'external', 'default_round_budget': 8},
    'manage_project_workspace': {'family': 'project_workspace', 'operation': 'control', 'default_round_budget': 4},
    'project_inspect': {'family': 'project_workspace', 'default_round_budget': 8},
    'write_file': {'family': 'project_workspace', 'operation': 'control', 'default_round_budget': 8},
    'apply_patch': {'family': 'project_workspace', 'operation': 'control', 'default_round_budget': 8},
    'capability_exec': {'family': 'orchestration', 'operation': 'control', 'default_round_budget': 4},
}


# M66-C: Single canonical ToolSpec lookup for all built-in tools.
# BaseToolHandler.tool_spec() uses this by default. Handlers that define their
# own explicit tool_spec() override this lookup — identical result, more explicit.
TOOL_SPEC_BY_TYPE: dict[str, Any] = {
    "manage_goal": GOAL_TOOL_SPEC,
    "manage_question": QUESTION_TOOL_SPEC,
    "agent_room": AGENT_ROOM_TOOL_SPEC,
    "remember_experience": REMEMBER_EXPERIENCE_TOOL_SPEC,
    "capability_search": CAPABILITY_SEARCH_TOOL_SPEC,
    "capability_load": CAPABILITY_LOAD_TOOL_SPEC,
    "retrieve_memory": RETRIEVE_MEMORY_TOOL_SPEC,
    "read_memory_timeline": READ_MEMORY_TIMELINE_TOOL_SPEC,
    "browse_memory": BROWSE_MEMORY_TOOL_SPEC,
    "open_memory": OPEN_MEMORY_TOOL_SPEC,
    "load_character_context": LOAD_CHARACTER_CONTEXT_TOOL_SPEC,
    "web_search": WEB_SEARCH_TOOL_SPEC,
    "browser_page": BROWSER_PAGE_TOOL_SPEC,
    "open_music_search": OPEN_MUSIC_SEARCH_TOOL_SPEC,
    "fetch_media_from_url": FETCH_MEDIA_FROM_URL_TOOL_SPEC,
    "inspect_attachment": INSPECT_ATTACHMENT_TOOL_SPEC,
    "load_images": LOAD_MATERIAL_TOOL_SPEC,
    "retry_attachment": RETRY_ATTACHMENT_TOOL_SPEC,
    "clear_attachment_focus": CLEAR_ATTACHMENT_FOCUS_TOOL_SPEC,
    "read_attachment_section": READ_ATTACHMENT_SECTION_TOOL_SPEC,
    "list_material_directory": LIST_WORKSPACE_TOOL_SPEC,
    "read_material_files": READ_WORKSPACE_TOOL_SPEC,
    "register_material_files": REGISTER_WORKSPACE_ITEMS_TOOL_SPEC,
    "inspect_generated_file": INSPECT_GENERATED_FILE_TOOL_SPEC,
    "manage_generated_file": MANAGE_GENERATED_FILE_TOOL_SPEC,
    "send_file": SEND_FILE_TOOL_SPEC,
    "render_card": RENDER_CARD_TOOL_SPEC,
    "initiative_rule": INITIATIVE_RULE_TOOL_SPEC,
    "send_audio": SEND_AUDIO_TOOL_SPEC,
    "send_sticker": SEND_STICKER_TOOL_SPEC,
    "send_music_card": SEND_MUSIC_CARD_TOOL_SPEC,
    "onebot_action": ONEBOT_ACTION_TOOL_SPEC,
    "inspect_media_info": INSPECT_MEDIA_INFO_TOOL_SPEC,
    "run_command": EXEC_RUN_TOOL_SPEC,
    "read_task_output": EXEC_STATUS_TOOL_SPEC,
    "cancel_task": EXEC_CANCEL_TOOL_SPEC,
    "write_command_input": EXEC_INPUT_TOOL_SPEC,
    "load_skill": LOAD_SKILL_TOOL_SPEC,
    "manage_skill": MANAGE_SKILL_TOOL_SPEC,
    "mcp_manage": MCP_MANAGE_TOOL_SPEC,
    "manage_extension": MANAGE_EXTENSION_TOOL_SPEC,
    "load_mcp": LOAD_MCP_TOOL_SPEC,
    "invoke_mcp": INVOKE_MCP_TOOL_SPEC,
    "manage_project_workspace": MANAGE_PROJECT_WORKSPACE_TOOL_SPEC,
    "project_inspect": PROJECT_INSPECT_TOOL_SPEC,
    "write_file": WORKSPACE_WRITE_TOOL_SPEC,
    "edit": WORKSPACE_EDIT_TOOL_SPEC,
    "apply_patch": WORKSPACE_PATCH_TOOL_SPEC,
    "capability_exec": CAPABILITY_EXEC_TOOL_SPEC,
}


def _project_tool_metadata_from_spec(spec: Any, *, classification: Mapping[str, Any] | None = None) -> ToolMetadata:
    """Project legacy metadata from the canonical spec and optional classification."""
    if classification is None:
        capability_id = str(getattr(spec, "capability_id", "") or "").strip()
        classification = _BUILTIN_TOOL_CLASSIFICATION.get(capability_id)
    return project_tool_metadata(spec, classification=classification)


# Compatibility projection only: capcore ToolSpec is the semantic/schema authority.
TOOL_METADATA_BY_TYPE = {
    tool_type: _project_tool_metadata_from_spec(spec)
    for tool_type, spec in TOOL_SPEC_BY_TYPE.items()
}
