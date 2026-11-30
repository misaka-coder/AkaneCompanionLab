"""Model-free desktop goal operations over the same service and grants as tools."""
from __future__ import annotations

from ..agent.contracts import AgentSessionScope
from ..tools.contracts import ToolExecutionContext
from ..tools.handlers.goals import ManageGoalToolHandler


class _DesktopGoalHandler(ManageGoalToolHandler):
    def _result(self, payload):
        result = dict(payload)
        if isinstance(result.get("goal"), dict):
            result["goal"] = self._public_goal(result["goal"])
        return result


class GoalDesktopAdapter:
    def __init__(self, *, engine, workbench):
        self.engine = engine
        self.workbench = workbench

    def _context(self, scope, agent_id):
        self.workbench.sessions.require(scope, agent_id)
        agent = None
        if agent_id:
            from ..jobs.contracts import HostJobOwner
            record = self.engine.host_subagent_jobs.store.subagent_record(agent_id,
                owner=HostJobOwner(scope.profile, scope.session),
                character_pack_id=scope.character, channel="desktop_pet")
            if record is None:
                raise ValueError("subagent_not_found")
            agent = AgentSessionScope(agent_id, str(record["job"].payload.get("label") or "工作 Agent"),
                scope.profile, scope.session, scope.character, conversation_ref=scope.conversation_ref)
        profile, session = self.workbench.material_identity(scope)
        request = {"user_id": scope.session, "real_user_id": scope.profile,
            "character_pack_id": scope.character, "client_mode": "desktop_pet",
            "actor_stable_id": scope.actor, "actor_profile_user_id": scope.profile,
            "authorization_profile_user_id": scope.profile, "_memory_desktop_ref": scope.conversation_ref}
        import time
        return ToolExecutionContext(profile_user_id=profile, session_id=session,
            now_ts=int(time.time()), visual_payload={}, character_pack_id=scope.character,
            client_mode="desktop_pet", request_context=request, agent_session=agent, result_consumer="desktop_goal")

    def snapshot(self, scope, agent_id=""):
        context = self._context(scope, agent_id)
        continuation = getattr(self.engine, "goal_continuation", None)
        service = getattr(self.engine, "goal_service", None)
        if service is None:
            return {"ok": False, "reason": "goal_service_unavailable"}
        return {"ok": True, "goal": ManageGoalToolHandler._public_goal(goal) if (
            goal := service.get_current(**context.memory_coordinates)) else None,
            "execution": continuation.execution_state(**context.memory_coordinates) if continuation else {
                "available": False, "armed": False, "status": "disarmed", "reason": "continuation_port_unavailable"}}

    def mutate(self, scope, agent_id="", *, action, goal_id="", expected_revision=None,
               objective="", changes=None):
        context = self._context(scope, agent_id)
        continuation = getattr(self.engine, "goal_continuation", None)
        handler = _DesktopGoalHandler(service=getattr(self.engine, "goal_service", None), continuation=continuation)
        turn_token = continuation.goal_turn_token(goal_id, **context.memory_coordinates) if continuation and goal_id else ""
        if action == "create" and changes is not None:
            if not isinstance(changes, dict) or changes.keys() - {"completion_criteria", "progress", "next_step", "checklist"}:
                return {"ok": False, "status": "invalid", "reason": "goal_arguments_invalid"}
            if handler.service is None:
                return {"ok": False, "status": "unavailable", "reason": "goal_service_unavailable"}
            result = handler.service.create(objective=objective, **changes, **context.memory_coordinates)
            if result.get("ok") and continuation is not None:
                result["execution"] = continuation.arm(context=context, goal=result["goal"])
            return handler._result(result)
        call = {"type": "manage_goal", "action": action}
        if action == "create":
            call["objective"] = objective
        elif action not in {"get", "list"}:
            call.update(goal_id=goal_id, expected_revision=expected_revision)
            if action == "update":
                call["changes"] = changes
        elif goal_id:
            call["goal_id"] = goal_id
        result = handler.execute(call=call, context=context)
        if (result.get("ok") and (result.get("goal") or {}).get("status") != "active" and turn_token):
            self.engine.turn_coordinator.request_stop_token(turn_token)
        return result

    async def progress(self, scope, agent_id=""):
        """HTTP caller awaits this after a successful explicit active mutation."""
        continuation = getattr(self.engine, "goal_continuation", None)
        if continuation is not None:
            context = self._context(scope, agent_id)
            await continuation.request_progress(**context.memory_coordinates)

    def disarm(self, scope, agent_id="", *, reason="user_stop"):
        context = self._context(scope, agent_id)
        continuation = getattr(self.engine, "goal_continuation", None)
        if continuation is None:
            return {"ok": True, "armed": False, "reason": "continuation_port_unavailable"}
        return continuation.disarm(reason=reason, **context.memory_coordinates)
