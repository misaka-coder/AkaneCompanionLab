"""Bind the browser's relative entry to this invocation's registered project."""
from pathlib import Path

from companion_v01.browser.managed.project_preview import ProjectPreview, valid_path
from companion_v01.project_workspaces.contracts import ProjectWorkspaceError
from ..project_location import default_project_location, project_scope


def prepare_preview(service, context, entry):
    if not valid_path(entry, entry=True):
        raise ProjectWorkspaceError('project_preview_html_path_required')
    if service is None:
        raise ProjectWorkspaceError('project_preview_service_unavailable')
    scope = project_scope(service, context)
    location = default_project_location(service, context, allow_missing_actor=False)
    selected = location['workspace_id']
    workspace_id = selected
    if not selected and location['working_directory']:
        # Frozen task/Agent coordinates are NOT a grant. Match only the exact root
        # of an active project visible to the real caller; never use execution cwd.
        for record in service.list(scope=scope)['workspaces']:
            if record['available']:
                item = service.resolve(scope=scope, workspace_id=record['workspace_id'])
                if Path(item['working_directory']) == Path(location['working_directory']):
                    workspace_id = item['workspace_id']
                    break
    if not workspace_id:
        raise ProjectWorkspaceError('workspace_not_selected')

    frozen = context.execution_scope is not None
    def resolve(path):
        if not frozen and (service.current(scope=scope) or {}).get('workspace_id') != (selected or None):
            raise ProjectWorkspaceError('project_preview_selection_changed')
        return service.project_source_file(scope=scope, workspace_id=workspace_id, relative=path)

    return ProjectPreview(entry, resolve)
