"""Named session views over the actual role, Jobs and Agent message services."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from companion_v01.jobs.contracts import HostJobOwner


@dataclass(frozen=True)
class WorkbenchScope:
    profile: str
    session: str
    character: str
    conversation_ref: str

    @property
    def owner(self):
        return HostJobOwner(self.profile, self.session)

    @property
    def actor(self):
        return f"desktop:{self.profile}"

    def view_coordinates(self, agent_id=""):
        return dict(owner=self.owner, character_pack_id=self.character, channel="desktop_pet", agent_id=agent_id)


class WorkbenchSessions:
    def __init__(self, engine):
        self.engine = engine
        self.runtime = engine.host_subagent_jobs
        self.store = engine.job_store

    def require(self, scope, agent_id):
        if not isinstance(agent_id, str):
            raise ValueError("subagent_id_invalid")
        if not agent_id:
            return None
        record = self.store.subagent_record(agent_id, owner=scope.owner,
            character_pack_id=scope.character, channel="desktop_pet")
        if record is None or record["deleted"] or record["deleting"]:
            raise ValueError("subagent_not_found")
        return record

    def list(self, scope, *, cursor=0):
        page = self.store.list_subagents(owner=scope.owner, character_pack_id=scope.character,
                                         channel="desktop_pet", cursor=cursor, limit=50, include_project_binding=True,
                                         include_archived=True)
        self._project_summaries(scope, page["agents"])
        preferences = self.store.agent_view_preferences(owner=scope.owner, character_pack_id=scope.character,
                                                        channel="desktop_pet")
        client = self.engine._resolve_client_protocol_context({"client_mode": "desktop_pet"})
        name = self.engine._resolve_turn_speaker_identity(client, scope.character)["assistant_name"]
        return {"ok": True, "character": {"id": "", "name": name, "kind": "character"},
                "sessions": [{**item, "kind": "agent", "archived": preferences.get(item["agent_id"], {}).get("archived", False)}
                             for item in page["agents"]], "next_cursor": page["next_cursor"]}

    def _project_summaries(self, scope, agents):
        """List metadata only; selected /state remains the directory verifier.

        The catalog belongs to the physical parent (not the role's private alias).
        Two batched metadata reads avoid per-Agent history and filesystem probes.
        """
        if not agents:
            return
        service = self.engine._get_project_workspace_service()
        if service is None:
            for item in agents:
                item.pop("project_binding", None)
                item["project_summary"] = {"available": False, "error": "project_workspace_unavailable"}
            return
        project_scope = service.scope_for(profile_user_id=scope.profile, session_id=scope.session,
            client_mode="desktop_pet", actor_stable_id=scope.actor, actor_profile_user_id=scope.profile,
            working_agent=True)
        keys = {item["agent_id"]: project_scope.for_agent(item["agent_id"]).selection_key for item in agents}
        selections = service.store.get_project_workspace_selections(selection_keys=list(keys.values()))
        records = {row["workspace_id"]: row for row in service.store.list_project_workspaces(
            owner_kind=project_scope.owner_kind, owner_id=project_scope.owner_id,
            actor_scope=project_scope.actor_scope, include_archived=True)}
        for item in agents:
            binding = item.pop("project_binding")
            selection_known = keys[item["agent_id"]] in selections
            # No row is legacy/unknown, not proof of an explicit close. An empty
            # row is authoritative and must never revive a Jobs project ID.
            project_id = selections.get(keys[item["agent_id"]], "")
            record = records.get(project_id)
            directory = binding["working_directory"]
            if record:
                directory = (str(record["host_root_path"]) if record["root_kind"] == "host_bound"
                    else str(Path(service.execution_workspace_root) / record["root_relpath"]))
            running = binding["running_directory"]
            item["project_summary"] = {
                "available": selection_known and (not project_id or bool(record and record["state"] == "active")),
                "selection_known": selection_known,
                "project_id": project_id,
                "name": record["display_name"] if record else Path(directory).name if directory else "",
                "working_directory": directory,
                "bound": bool(project_id or directory),
                "pending": running is not None and (running or str(service.execution_workspace_root))
                    != (directory or str(service.execution_workspace_root)),
                "error": ("project_selection_unknown" if not selection_known else
                    "project_catalog_unavailable" if project_id and (not record or record["state"] != "active") else ""),
            }

    def create(self, scope, *, name, request_id, working_directory=""):
        return self.runtime.register(owner=scope.owner, label=name, character_pack_id=scope.character,
            channel="desktop_pet", actor_id=scope.actor, idempotency_key="workbench-create:" + request_id,
            conversation_ref=scope.conversation_ref, working_directory=working_directory)

    def action(self, scope, agent_id, *, action, name=""):
        self.require(scope, agent_id)
        if action == "rename":
            if not isinstance(name, str) or not name.strip() or len(name) > 80 or "\0" in name:
                raise ValueError("subagent_label_invalid")
            options = {"label": name.strip()}
        elif action in ("archive", "restore"):
            options = {"archived": action == "archive"}
        else:
            raise ValueError("workbench_session_action_invalid")
        self.store.set_agent_view_preference(**scope.view_coordinates(agent_id), **options)
        return {"ok": True, "agent_id": agent_id, "status": action}
