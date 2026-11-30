"""Project ownership/selection identity and the existing private QQ catalog upgrade."""
from __future__ import annotations

from .contracts import ProjectWorkspaceError, ProjectWorkspaceScope


class ProjectScopesMixin:
    def scope_for(
        self,
        *,
        profile_user_id: str,
        session_id: str,
        client_mode: str,
        actor_stable_id: str = "",
        actor_profile_user_id: str = "",
        working_agent: bool = False,
    ) -> ProjectWorkspaceScope:
        profile = str(profile_user_id or "").strip()
        session = str(session_id or "").strip()
        actor = str(actor_stable_id or "").strip()
        actor_profile = str(actor_profile_user_id or "").strip()
        mode = str(client_mode or "").strip().lower()
        if not profile:
            raise ProjectWorkspaceError("workspace_owner_required")
        from ..conversation.private.scope import current_private_store_scope
        shared = current_private_store_scope(self.store)
        # A working Agent retains its actual parent's grants/catalog even if
        # its message was admitted inside the character's private alias scope.
        if not working_agent and shared and (profile, session) == (shared.profile, shared.session):
            return ProjectWorkspaceScope("qq_user", "master", "", "master")
        if mode.startswith("qq"):
            if session.startswith("qq_group_shared_"):
                if not actor:
                    raise ProjectWorkspaceError("group_actor_required")
                if not actor_profile:
                    raise ProjectWorkspaceError("group_actor_profile_required")
                return ProjectWorkspaceScope("qq_user", actor_profile, "", session)
            return ProjectWorkspaceScope("qq_user", actor_profile or profile, "", session)
        if session.startswith("qq_group_shared_"):
            if not actor:
                raise ProjectWorkspaceError("group_actor_required")
            return ProjectWorkspaceScope("group", session, actor)
        if mode == "desktop_pet":
            return ProjectWorkspaceScope("desktop", profile, "")
        return ProjectWorkspaceScope("private", profile, "")

    def _prepare_scope(self, scope: ProjectWorkspaceScope) -> None:
        if scope.owner_kind != "qq_user":
            return
        # Early Project Workspace releases stored private QQ catalogs as
        # ``private/<profile>``. That identity is unambiguous and can be moved
        # safely. Group-wide legacy catalogs are deliberately not guessed:
        # their original creator was not stored by the broken runtime path.
        self.store.reassign_project_workspaces(
            from_owner_kind="private",
            from_owner_id=scope.owner_id,
            from_actor_scope="",
            to_owner_kind=scope.owner_kind,
            to_owner_id=scope.owner_id,
            to_actor_scope=scope.actor_scope,
        )
