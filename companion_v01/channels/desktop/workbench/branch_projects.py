"""Branch project inheritance. Jobs cwd and catalog selection are independent facts."""
from pathlib import Path

from companion_v01.project_workspaces.contracts import ProjectWorkspaceError


def capture_project(workbench, scope, agent_id):
    context = workbench.snapshot(scope, agent_id)['project_context']
    # The execution fallback root is not itself an explicit Jobs binding.
    return {'directory': context['working_directory'] if context.get('bound') else '',
            'project_id': context['project_id'] if context.get('selection_known') else None}


def initialize_project(workbench, scope, new_id, snapshot):
    project_id = snapshot.get('project_id')
    if project_id is None:
        return
    service, parent_scope = workbench.projects.service_scope(scope, working=True)
    target = parent_scope.for_agent(new_id)
    if project_id:
        # A role can select in a shared private catalog which the working Agent
        # cannot use. Do not import that grant or register an inferred project.
        try:
            record = service.resolve(scope=target, workspace_id=project_id)
        except ProjectWorkspaceError:
            return
        if Path(record['working_directory']) != Path(snapshot['directory']):
            return
    service.store.initialize_project_workspace_selections({target.selection_key: project_id})


def catalog_root(service, record):
    return (Path(record['host_root_path']) if record['root_kind'] == 'host_bound'
            else service.execution_workspace_root / record['root_relpath'])


def agent_selections(service, scope, parent_scope, bindings, *, records=None):
    """Metadata only; narrowly backfill old directory-only forks in the requested page."""
    keys = {agent: parent_scope.for_agent(agent).selection_key for agent in bindings}
    selections = service.store.get_project_workspace_selections(selection_keys=list(keys.values()))
    missing = [agent for agent, key in keys.items() if key not in selections and bindings[agent]]
    if missing:
        saved = service.store.legacy_fork_directories(profile_user_id=scope.profile, session_id=scope.session,
            character_pack_id=scope.character, agent_ids=missing)
        if saved:
            if records is None:
                records = service.store.list_project_workspaces(owner_kind=parent_scope.owner_kind,
                    owner_id=parent_scope.owner_id, actor_scope=parent_scope.actor_scope)
            by_root = {}
            for record in records:
                if record['state'] == 'active':
                    by_root.setdefault(catalog_root(service, record), []).append(record['workspace_id'])
            inherited = {}
            for agent, directory in saved.items():
                root = Path(directory)
                candidates = by_root.get(root, [])
                if root.is_absolute() and root == Path(bindings[agent]) and len(candidates) == 1:
                    inherited[keys[agent]] = candidates[0]
            if inherited:
                service.store.initialize_project_workspace_selections(inherited)
                # An explicit close/rebind may have won the insert race.
                selections.update(service.store.get_project_workspace_selections(selection_keys=list(inherited)))
    return {agent: selections[key] for agent, key in keys.items() if key in selections}
