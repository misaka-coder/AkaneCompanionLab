"""Shared authorized import for explicit registration and file handoff."""

from pathlib import Path

from ...project_workspaces.contracts import ProjectWorkspaceError
from ..contracts import ToolExecutionAdmission, ToolExecutionResult
from .project_location import default_project_location, project_scope


def _registration_location(*, service, path, cwd, context):
    if service is None:
        raise ProjectWorkspaceError("project_workspace_unconfigured")
    if not isinstance(path, str) or not path.strip() or not isinstance(cwd, str) or "\x00" in path + cwd:
        raise ProjectWorkspaceError("artifact_path_invalid")
    scope = project_scope(service, context)
    source = Path(path)
    if source.is_absolute():
        if cwd:
            raise ProjectWorkspaceError("cwd_and_absolute_path_conflict")
        cwd, source = str(source.parent), Path(source.name)
    if not cwd:
        cwd = default_project_location(service, context)["working_directory"] or str(service.execution_workspace_root)
    root = service.output_directory(scope=scope, cwd=cwd)
    _relative, source = service._inspection_target(root, str(source), allow_root=False)
    return root, source


def admit_file_registration(*, service, call, context, tool_type):
    """Pin a path-only handoff before queueing, without registering or sending."""
    if "path" not in call:
        return ToolExecutionAdmission.allow(call)
    try:
        root, source = _registration_location(service=service, path=call["path"], cwd=call.get("cwd", ""), context=context)
        return ToolExecutionAdmission.allow({**call, "cwd": str(root), "path": str(source.relative_to(root))})
    except Exception as exc:
        return ToolExecutionAdmission.stop(registration_failure(tool_type=tool_type, error=exc))


def register_file(*, service, generated_files, path, cwd, context, tool_type):
    root, source = _registration_location(service=service, path=path, cwd=cwd, context=context)
    generated = generated_files.register_workspace_artifact(
        source=source, root=root, profile_user_id=context.profile_user_id, session_id=context.session_id,
        created_by_tool=tool_type, timestamp=context.now_ts,
    )
    return {"status": "succeeded", "handle": generated["generated_handle"], "name": source.name,
            "size_bytes": generated["file_size"], "sha256": generated["sha256"]}


def registration_failure(*, tool_type, error):
    # Keep useful reasons without exposing exception messages or host paths.
    if isinstance(error, ProjectWorkspaceError):
        reason = error.reason
    elif isinstance(error, FileNotFoundError):
        reason = "source_missing"
    elif isinstance(error, ValueError) and str(error) in {
        "artifact_source_too_large", "artifact_source_changed", "artifact_source_not_regular",
        "artifact_source_empty", "artifact_source_extension_unsupported",
    }:
        reason = str(error)
    else:
        reason = "artifact_registration_failed"
    return ToolExecutionResult(
        tool_type=tool_type,
        followup_context=(f"<tool_use_error>File was not registered or queued: {reason}. "
            "Use the exact returned artifact handle or existing authorized path. Relative paths resolve from the calling task/project. "
            "Do not guess handles or recreate the file for delivery."
            "</tool_use_error>"),
        stream_events=[{"type": "tool_execution_failed", "status": "failed", "reason": reason}],
    )
