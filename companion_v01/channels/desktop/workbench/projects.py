"""Workbench project choices over the original catalog and Agent run bindings."""
from contextlib import nullcontext
from pathlib import Path

from .branch_projects import agent_selections


class WorkbenchProjects:
    def __init__(self, workbench):
        self.workbench = workbench
        self.engine = workbench.engine

    def service_scope(self, scope, *, working=False):
        service = self.engine._get_project_workspace_service()
        if service is None:
            raise ValueError("project_workspace_unavailable")
        policy = getattr(self.engine, "owner_private_policy", None)
        with policy.scope({"real_user_id": scope.profile, "user_id": scope.session, "client_mode": "desktop_pet",
                           "_memory_desktop_ref": scope.conversation_ref}, character=scope.character) if policy and not working else nullcontext():
            project_scope = service.scope_for(profile_user_id=scope.profile, session_id=scope.session,
                client_mode="desktop_pet", actor_stable_id=scope.actor, actor_profile_user_id=scope.profile,
                working_agent=working)
        return service, project_scope

    def snapshot(self, scope, agent_id, *, state):
        if self.engine._get_project_workspace_service() is None:
            return {"available": False}
        service, project_scope = self.service_scope(scope, working=bool(agent_id))
        error = ""
        selection_known = True
        if agent_id:
            binding = self.workbench.store.rebind_subagent_project_state(
                agent_id, owner=scope.owner, character_pack_id=scope.character, channel="desktop_pet")
            child_scope = project_scope.for_agent(agent_id)
            selections = agent_selections(service, scope, project_scope, {agent_id: binding.get('working_directory')})
            record = service.current(scope=child_scope)
            selection_known = agent_id in selections or record is not None
            project_id = record["workspace_id"] if record else ""
            if not selection_known:
                error = "project_selection_unknown"
            directory = record["working_directory"] if record else binding.get("working_directory") or str(service.execution_workspace_root)
            if not error and not Path(directory).is_dir():
                error = "workspace_missing"
            running = (state.get("project") or {}).get("working_directory") or str(service.execution_workspace_root)
        else:
            record = service.current(scope=project_scope)
            directory = record["working_directory"] if record else str(service.execution_workspace_root)
            project_id = record["workspace_id"] if record else ""
            event = self.workbench.store.agent_view_run_event(**scope.view_coordinates(),
                run_id=state.get("job_id", ""), kind="execution_context") if state.get("job_id") else None
            running = event.get("working_directory") if event else None
        active = state.get("status") in {"running", "queued", "paused"}
        return {"available": True, "selection_known": selection_known, "project_id": project_id, "name": record["display_name"] if record else Path(directory).name,
                "working_directory": directory, "bound": bool(project_id or (agent_id and binding.get("working_directory"))),
                "running_directory": running if active else None,
                "pending": bool(active and running and running != directory), "error": error}

    def list(self, scope, agent_id, *, working=False):
        self.workbench.sessions.require(scope, agent_id)
        service, project_scope = self.service_scope(scope, working=bool(agent_id) or working)
        return {"ok": True, **service.list(scope=project_scope)}

    def create_session(self, scope, *, name, request_id, project_id="", path=""):
        record = None
        if project_id or path:
            service, project_scope = self.service_scope(scope, working=True)
            record = (service.bind_existing(scope=project_scope, host_directory=path, select=False) if path else
                      service.resolve(scope=project_scope, workspace_id=project_id))
        result = self.workbench.sessions.create(scope, name=name, request_id=request_id,
                                               working_directory=record["working_directory"] if record else "")
        if result.get("ok") and record and not result.get("duplicate"):
            bound = self.engine.host_subagent_jobs.bind_project(result["agent_id"], owner=scope.owner,
                working_directory=record["working_directory"], project_id=record["workspace_id"], defer_if_busy=True)
            if not bound["ok"]:
                return bound
            service.select(scope=project_scope.for_agent(result["agent_id"]), workspace_id=record["workspace_id"])
        elif result.get("ok") and not result.get("duplicate") and self.engine._get_project_workspace_service() is not None:
            service, project_scope = self.service_scope(scope, working=True)
            service.close(scope=project_scope.for_agent(result["agent_id"]))
        return result

    def select(self, scope, agent_id, *, action, project_id="", path=""):
        self.workbench.sessions.require(scope, agent_id)
        service, project_scope = self.service_scope(scope, working=bool(agent_id))
        if action == "bind":
            # Opening a folder registers it in the shared catalog. Preserve the
            # parent's selection when the target is a working Agent.
            record = service.bind_existing(scope=project_scope, host_directory=path, select=False)
        elif action == "select":
            record = service.resolve(scope=project_scope, workspace_id=project_id)
        elif action == "clear":
            record = None
        else:
            raise ValueError("workbench_project_action_invalid")
        if agent_id:
            result = self.engine.host_subagent_jobs.bind_project(agent_id, owner=scope.owner,
                working_directory=record["working_directory"] if record else "",
                project_id=record["workspace_id"] if record else "", defer_if_busy=True)
            if result["ok"]:
                if record:
                    service.select(scope=project_scope.for_agent(agent_id), workspace_id=record["workspace_id"])
                else:
                    service.close(scope=project_scope.for_agent(agent_id))
            return result
        if record:
            service.select(scope=project_scope, workspace_id=record["workspace_id"])
        else:
            service.close(scope=project_scope)
        return {"ok": True, "status": "selected"}
