"""Explicit assembly of static built-in tool handlers.

Runtime-owned handlers (such as subagents) bind in BotRuntime after their
services exist. This factory does not scan
modules, register anything globally, or read mutable global state; the engine
resolves the required services once and passes them as explicit keyword-only
arguments.
"""

from __future__ import annotations

from typing import Any

from .handlers.adapters import DesktopSatelliteToolHandler
from .handlers.computer_use import ComputerUseToolHandler
from .handlers.attachments import (
    ClearAttachmentFocusToolHandler,
    FetchMediaFromUrlToolHandler,
    InspectAttachmentToolHandler,
    LoadMaterialToolHandler,
    ReadAttachmentSectionToolHandler,
    RetryAttachmentToolHandler,
)
from .handlers.execution import (
    ExecCancelToolHandler,
    ExecInputToolHandler,
    ExecRunToolHandler,
    ExecStatusToolHandler,
)
from .handlers.extensions import ManageExtensionToolHandler
from .handlers.character_world import LoadCharacterContextToolHandler
from .contracts import BaseToolHandler
from .handlers.text_cards import RenderCardToolHandler
from .handlers.initiative import InitiativeRuleToolHandler
from companion_v01.initiative.service import InitiativeRuleService
from .handlers.generated_media import (
    InspectGeneratedFileToolHandler,
    InspectMediaInfoToolHandler,
    ManageGeneratedFileToolHandler,
    SendFileToolHandler,
    SendStickerToolHandler,
)
from .handlers.memory import (
    BrowseMemoryToolHandler,
    ListMemoryConversationsToolHandler,
    OpenMemoryToolHandler,
    ReadMemoryTimelineToolHandler,
    RetrieveMemoryToolHandler,
)
from .handlers.memory_notes import RememberExperienceToolHandler
from .handlers.goals import ManageGoalToolHandler
from .handlers.questions import ManageQuestionToolHandler
from .handlers.rooms import AgentRoomToolHandler
from .handlers.music import SendAudioToolHandler, SendMusicCardToolHandler
from .handlers.mcp_management import InvokeMcpToolHandler, LoadMcpToolHandler, McpManageToolHandler
from .handlers.orchestration import CapabilityExecToolHandler
from .handlers.qq_onebot import OneBotActionToolHandler
from .handlers.project_workspace import (
    ManageProjectWorkspaceToolHandler,
    ProjectInspectToolHandler,
    WorkspacePatchToolHandler,
    WorkspaceEditToolHandler,
    WorkspaceWriteToolHandler,
)
from .handlers.skills import LoadSkillToolHandler, ManageSkillToolHandler
from .handlers.web_browser import (
    BrowserPageToolHandler,
    OpenBrowserToolHandler,
    OpenMusicSearchToolHandler,
    WebSearchToolHandler,
)
from .handlers.workspace import (
    ListWorkspaceToolHandler,
    ReadWorkspaceToolHandler,
    RegisterWorkspaceItemsToolHandler,
)


def build_builtin_tool_handlers(
    *,
    store: Any,
    sticker_assets: Any,
    capability_offer_source: Any,
    capability_config_base_dir: Any,
    memory_timeline_service: Any,
    context_libraries: Any,
    attachment_service: Any,
    image_material_resolver: Any,
    workspace_file_service: Any,
    attachment_ingest_service: Any,
    generated_file_service: Any,
    retrieve_fn: Any,
    memory_retrieval_enabled: bool = True,
    memory_note_manager: Any | None = None,
    goal_service: Any | None = None,
    goal_continuation: Any | None = None,
    question_service: Any | None = None,
    question_receiver_available: Any = lambda context: False,
    question_agent_delegation_active: Any = None,
    goal_owner_qq_provider: Any = lambda: "",
    memory_read_policy_provider: Any | None = None,
    skill_registry: Any | None = None,
    execution_provider: Any | None = None,
    approval_store: Any | None = None,
    project_workspace_service: Any | None = None,
    mcp_management_service: Any | None = None,
    extension_management_service: Any | None = None,
    executor_broker: Any | None = None,
    character_resource_service: Any | None = None,
    engine: Any | None = None,
    orchestration_workspace_store: Any | None = None,
) -> dict[str, BaseToolHandler]:
    """Construct every built-in handler from explicitly injected services.

    Optional image generation is supplied only through the plugin bridge.
    """
    handlers: dict[str, BaseToolHandler] = {
        "capability_exec": CapabilityExecToolHandler(
            engine=engine,
            workspace_store=orchestration_workspace_store,
        ),
        "manage_goal": ManageGoalToolHandler(service=goal_service,
            owner_qq_provider=goal_owner_qq_provider, continuation=goal_continuation),
        "manage_question": ManageQuestionToolHandler(service=question_service,
            owner_qq_provider=goal_owner_qq_provider,
            question_receiver_available=question_receiver_available,
            agent_delegation_active=question_agent_delegation_active),
        "remember_experience": RememberExperienceToolHandler(manager=memory_note_manager),
        "read_memory_timeline": ReadMemoryTimelineToolHandler(
            timeline_service=memory_timeline_service,
            read_policy_provider=memory_read_policy_provider,
        ),
        "browse_memory": BrowseMemoryToolHandler(
            timeline_service=memory_timeline_service,
            read_policy_provider=memory_read_policy_provider,
        ),
        "open_memory": OpenMemoryToolHandler(
            timeline_service=memory_timeline_service,
            read_policy_provider=memory_read_policy_provider,
        ),
        "list_memory_conversations": ListMemoryConversationsToolHandler(
            read_policy_provider=memory_read_policy_provider or (lambda: None),
        ),
        "load_character_context": LoadCharacterContextToolHandler(
            context_library_service=context_libraries,
        ),
        "inspect_attachment": InspectAttachmentToolHandler(attachment_service=attachment_service),
        "load_images": LoadMaterialToolHandler(image_material_resolver=image_material_resolver),
        "read_attachment_section": ReadAttachmentSectionToolHandler(
            attachment_service=attachment_service
        ),
        "clear_attachment_focus": ClearAttachmentFocusToolHandler(
            attachment_service=attachment_service,
        ),
        "list_material_directory": ListWorkspaceToolHandler(workspace_service=workspace_file_service),
        "read_material_files": ReadWorkspaceToolHandler(workspace_service=workspace_file_service),
        "register_material_files": RegisterWorkspaceItemsToolHandler(
            workspace_service=workspace_file_service,
            attachment_ingest_service=attachment_ingest_service,
        ),
        "retry_attachment": RetryAttachmentToolHandler(
            attachment_ingest_service=attachment_ingest_service
        ),
        "fetch_media_from_url": FetchMediaFromUrlToolHandler(
            attachment_ingest_service=attachment_ingest_service
        ),
        "inspect_media_info": InspectMediaInfoToolHandler(
            generated_file_service=generated_file_service
        ),
        "inspect_generated_file": InspectGeneratedFileToolHandler(
            generated_file_service=generated_file_service
        ),
        "render_card": RenderCardToolHandler(
            generated_file_service=generated_file_service,
            image_material_resolver=image_material_resolver,
            character_resource_service=character_resource_service,
        ),
        "initiative_rule": InitiativeRuleToolHandler(
            service=InitiativeRuleService(store=store, goal_service=goal_service),
        ),
        "send_file": SendFileToolHandler(generated_file_service=generated_file_service,
                                        project_workspace_service=project_workspace_service),
        "send_sticker": SendStickerToolHandler(
            sticker_service=sticker_assets,
        ),
        "send_music_card": SendMusicCardToolHandler(),
        "send_audio": SendAudioToolHandler(generated_file_service=generated_file_service),
        "onebot_action": OneBotActionToolHandler(),
        "manage_generated_file": ManageGeneratedFileToolHandler(
            generated_file_service=generated_file_service,
            project_workspace_service=project_workspace_service,
        ),
        "web_search": WebSearchToolHandler(
            config_base_dir=capability_config_base_dir,
        ),
        "open_browser": OpenBrowserToolHandler(offer_source=capability_offer_source),
        "computer_use": ComputerUseToolHandler(offer_source=capability_offer_source),
        "desktop_screenshot": DesktopSatelliteToolHandler(
            tool_id="desktop_screenshot",
            offer_source=capability_offer_source,
        ),
        "desktop_context_snapshot": DesktopSatelliteToolHandler(
            tool_id="desktop_context_snapshot",
            offer_source=capability_offer_source,
        ),
        "system_media_snapshot": DesktopSatelliteToolHandler(
            tool_id="system_media_snapshot",
            offer_source=capability_offer_source,
        ),
        "system_media_control": DesktopSatelliteToolHandler(
            tool_id="system_media_control",
            offer_source=capability_offer_source,
        ),
        "system_process_snapshot": DesktopSatelliteToolHandler(
            tool_id="system_process_snapshot",
            offer_source=capability_offer_source,
        ),
        "system_process_terminate": DesktopSatelliteToolHandler(
            tool_id="system_process_terminate",
            offer_source=capability_offer_source,
        ),
        "system_volume": DesktopSatelliteToolHandler(
            tool_id="system_volume",
            offer_source=capability_offer_source,
        ),
        "open_music_search": OpenMusicSearchToolHandler(
            offer_source=capability_offer_source,
            executor_broker=executor_broker,
        ),
        "browser_page": BrowserPageToolHandler(
            project_workspace_service=project_workspace_service,
            personal_offer_source=capability_offer_source,
            executor_broker=executor_broker,
            approval_store=approval_store,
            generated_file_service=generated_file_service,
            attachment_service=attachment_service,
            image_material_resolver=image_material_resolver,
            config_base_dir=capability_config_base_dir,
        ),
    }
    if skill_registry is not None:
        handlers["load_skill"] = LoadSkillToolHandler(registry=skill_registry)
    if mcp_management_service is not None:
        handlers["load_mcp"] = LoadMcpToolHandler(service=mcp_management_service)
        handlers["invoke_mcp"] = InvokeMcpToolHandler()
        handlers["mcp_manage"] = McpManageToolHandler(
            service=mcp_management_service,
            approval_store=approval_store,
            config_base_dir=capability_config_base_dir,
        )
    if extension_management_service is not None:
        handlers["manage_extension"] = ManageExtensionToolHandler(
            service=extension_management_service,
            approval_store=approval_store,
            config_base_dir=capability_config_base_dir,
        )
    if execution_provider is not None:
        resource_bridge = None
        workspace_root = getattr(execution_provider, "workspace_root", None)
        if generated_file_service is not None and workspace_root is not None:
            from companion_v01.execution.resources.bridge import ExecutionResourceBridge

            resource_bridge = ExecutionResourceBridge(
                generated_file_service=generated_file_service,
                workspace_root=workspace_root,
            )
        handlers["run_command"] = ExecRunToolHandler(
            execution_provider=execution_provider,
            config_base_dir=capability_config_base_dir,
            approval_store=approval_store,
            resource_bridge=resource_bridge,
            project_workspace_service=project_workspace_service,
        )
        handlers["read_task_output"] = ExecStatusToolHandler(
            execution_provider=execution_provider,
            config_base_dir=capability_config_base_dir,
            approval_store=approval_store,
            resource_bridge=resource_bridge,
        )
        handlers["cancel_task"] = ExecCancelToolHandler(
            execution_provider=execution_provider,
            config_base_dir=capability_config_base_dir,
            approval_store=approval_store,
            resource_bridge=resource_bridge,
        )
        handlers["write_command_input"] = ExecInputToolHandler(
            execution_provider=execution_provider,
            config_base_dir=capability_config_base_dir,
            approval_store=approval_store,
        )
        if skill_registry is not None:
            handlers["manage_skill"] = ManageSkillToolHandler(
                registry=skill_registry,
                approval_store=approval_store,
                config_base_dir=capability_config_base_dir,
            )
        if project_workspace_service is not None:
            handlers["manage_project_workspace"] = ManageProjectWorkspaceToolHandler(
                service=project_workspace_service
            )
            handlers["project_inspect"] = ProjectInspectToolHandler(
                service=project_workspace_service,
                execution_provider=execution_provider,
            )
            handlers["write_file"] = WorkspaceWriteToolHandler(
                service=project_workspace_service,
                execution_provider=execution_provider,
            )
            handlers["edit"] = WorkspaceEditToolHandler(
                service=project_workspace_service,
                execution_provider=execution_provider,
            )
            handlers["apply_patch"] = WorkspacePatchToolHandler(
                service=project_workspace_service,
                execution_provider=execution_provider,
            )
    if memory_retrieval_enabled:
        handlers["retrieve_memory"] = RetrieveMemoryToolHandler(retrieve_fn=retrieve_fn)
    if engine is not None:
        handlers["agent_room"] = AgentRoomToolHandler(engine=engine)
    return handlers
