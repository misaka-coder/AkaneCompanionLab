"""Stable execution tool handlers and existing contracts.

Implementation lives in execution_runtime; provider, approval, resource and
project services remain shared by each handler instance.
"""

from __future__ import annotations

from dataclasses import (
    replace as replace,
)

from pathlib import (
    Path as Path,
)

from typing import (
    Any as Any,
)

import config as config

from capcore import (
    PermissionDecision as PermissionDecision,
)

from companion_v01.capabilities.authorization.permissions import (
    authorization_profile_user_id as authorization_profile_user_id,
    approval_required_event as approval_required_event,
    manual_permission_request as manual_permission_request,
    resolve_permission_for_profile as resolve_permission_for_profile,
)

from companion_v01.capabilities.authorization.requests import (
    build_approval_request_fingerprint as build_approval_request_fingerprint,
)

from companion_v01.execution.resources.bridge import ExecutionResourceBridge as ExecutionResourceBridge
from companion_v01.execution.resources.contracts import ExecutionResourceScope as ExecutionResourceScope

from companion_v01.execution.runs.models import ExecutionRunOwner as ExecutionRunOwner
from companion_v01.execution.runs.commands import (
    execute_exec_cancel as execute_exec_cancel,
    execute_exec_run as execute_exec_run,
    execute_exec_status as execute_exec_status,
)
from companion_v01.execution.runs.output import new_run_id as new_run_id

from companion_v01.execution.contracts import (
    ARTIFACT_STATUS_NOT_REQUESTED,
    ARTIFACT_STATUS_REGISTRATION_FAILED,
    EXEC_CWD_MAX_CHARS,
    EXEC_STATUS_CANCELLED,
    EXEC_STATUS_COMPLETED,
    EXEC_STATUS_FAILED,
    EXEC_STATUS_RUNNING,
    EXEC_STATUS_TIMED_OUT,
)
from ..definitions.execution import (
    EXEC_CANCEL_TOOL_SPEC,
    EXEC_INPUT_TOOL_SPEC,
    EXEC_RUN_TOOL_SPEC,
    EXEC_STATUS_TOOL_SPEC,
)

from ...project_workspaces.contracts import ProjectWorkspaceError as ProjectWorkspaceError
from ...project_workspaces.service import ProjectWorkspaceService as ProjectWorkspaceService

from ..contracts import (
    BaseToolHandler as BaseToolHandler,
    ToolExecutionContext as ToolExecutionContext,
    ToolExecutionResult as ToolExecutionResult,
    ToolFollowupEnvelope as ToolFollowupEnvelope,
)

from .execution_runtime.base import _ExecToolHandlerBase as _ExecToolHandlerBase

from .execution_runtime.run import ExecRunToolHandler as ExecRunToolHandler

from .execution_runtime.control import (
    ExecInputToolHandler as ExecInputToolHandler,
    ExecStatusToolHandler as ExecStatusToolHandler,
    ExecCancelToolHandler as ExecCancelToolHandler,
)
