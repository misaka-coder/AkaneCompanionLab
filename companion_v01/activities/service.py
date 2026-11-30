"""Prepare Bilibili sources and wake the character's existing conversation."""
from __future__ import annotations

import time

from ..initiative.activities import InitiativeActivities
from ..initiative.targets import ActivityTargets, normalize_activity_options
from ..jobs.contracts import HostJobOwner
from ..tools.contracts import ToolExecutionContext
from .targets import bilibili_targets


DEFAULT_SETTINGS = {"wrap_up_after_minutes": 5, "read_only": False}


def normalize_management_call(value):
    """Validate the local diagnostic API; scheduling belongs to initiative_rule."""
    from ..initiative.rules import InitiativeRuleError
    if (not isinstance(value, dict) or set(value) - {"action", "task", *DEFAULT_SETTINGS}
            or value.get("action") not in {"run", "status", "stop", "configure"}):
        return None
    if "task" in value and (not isinstance(value["task"], str) or len(value["task"]) > 4000):
        return None
    try:
        normalize_activity_options({key: value[key] for key in DEFAULT_SETTINGS if key in value})
    except InitiativeRuleError:
        return None
    return dict(value)


class RoleActivityService:
    def __init__(self, *, engine, caller, store, runtime, reference_issuer, extra_targets=()):
        self.engine, self.store, self.runtime = engine, store, runtime
        self.caller = caller
        self.reference_issuer = reference_issuer
        self.job_control = None  # Only needed to stop historical activity Jobs.
        from .rules import ActivityRuleAdapter
        self.rule_adapter = ActivityRuleAdapter(self)
        self.targets = ActivityTargets((*bilibili_targets(self), *extra_targets))
        self.execution = InitiativeActivities(engine=engine, targets=self.targets, reference_issuer=reference_issuer)

    def context(self, character, *, invocation_id="", cancelled=None):
        master = self.engine.owner_private_policy.master_qq
        if not master or not master.isdigit():
            raise ValueError("activity_owner_qq_unavailable")
        return ToolExecutionContext("master", "master", int(time.time()), {}, character_pack_id=character,
            client_mode="qq_text", invocation_id=invocation_id, cancel_requested=cancelled, result_consumer="program",
            request_context={"actor_stable_id": "qq:" + master, "actor_profile_user_id": "master",
                "authorization_profile_user_id": "master", "qq_delivery_context": {
                    "is_group": False, "user_id": int(master), "group_id": 0}})

    def check_available(self, scope):
        if not self.caller.available("akane.bilibili.bilibili_account",
                context=self.context(scope["character_pack_id"]), intent_text="B站角色活动"):
            raise ValueError("activity_bilibili_unavailable")

    def call_plugin(self, character, name, arguments, *, invocation_id="", cancelled=None):
        context = self.context(character, invocation_id=invocation_id, cancelled=cancelled)
        capability_id = "akane.bilibili." + name
        execution = self.caller.call(capability_id, arguments, context=context, intent_text="B站角色活动")
        if execution.reason == "program_capability_unavailable":
            raise ValueError("activity_bilibili_unavailable")
        if execution.status != "succeeded" or execution.result is None:
            raise ValueError(execution.reason or "activity_capability_rejected")
        result = execution.result
        canonical = result.capability_result
        if canonical is None:
            raise ValueError("activity_capability_rejected")
        if canonical.is_error:
            reason = canonical.reason or (canonical.content or {}).get("reason") or "activity_plugin_failed"
            raise ValueError(reason)
        return canonical.content

    def ensure(self, character):
        """Keep account/cursor metadata; registering an Agent is no longer needed."""
        if not isinstance(character, str) or not character.strip():
            raise ValueError("activity_character_required")
        context = self.context(character)
        owner = HostJobOwner(context.profile_user_id, context.session_id)
        current = self.store.role_activity(owner=owner, character_pack_id=character)
        if current:
            return current
        account = self.call_plugin(character, "bilibili_account", {"action": "status"})
        if account.get("status") != "authenticated":
            raise ValueError("activity_account_not_bound")
        reference = self.reference_issuer(context)
        if not reference:
            raise ValueError("activity_conversation_unavailable")
        return self.store.register_role_activity(owner=owner, character_pack_id=character, kind="bilibili",
            agent_id="", account_uid=str(account["uid"]), conversation_ref=reference, settings=DEFAULT_SETTINGS)

    def start(self, character, *, trigger="manual", request_id="", task="", read_only=None,
              wrap_up_after_minutes=None):
        """Queue one ordinary character wake; never create an activity Agent."""
        if not isinstance(character, str) or not character.strip():
            raise ValueError("activity_character_required")
        if trigger not in {"manual", "browse", "notifications"}:
            raise ValueError("activity_trigger_invalid")
        context = self.context(character)
        options = {}
        if read_only is not None:
            options["read_only"] = read_only
        if wrap_up_after_minutes is not None:
            options["wrap_up_after_minutes"] = wrap_up_after_minutes
        target = "bilibili_notifications" if trigger == "notifications" else "bilibili_browse"
        return self.execution.start(context=context, target=target, options=options, request_id=request_id, task=task)

    def execution_defaults(self, scope):
        row = self.store.role_activity(owner=HostJobOwner("master", "master"), character_pack_id=scope["character_pack_id"])
        return {key: (row["settings"] if row else DEFAULT_SETTINGS)[key] for key in DEFAULT_SETTINGS}

    def status(self, character):
        row = self.store.role_activity(owner=HostJobOwner("master", "master"), character_pack_id=character)
        active = self.store.active_role_activity_jobs(row) if row and row["agent_id"] else []
        return {"ok": True, "status": "ready", "scheduling": "initiative_rule", "execution_mode": "conversation",
                "settings": {key: (row["settings"] if row else DEFAULT_SETTINGS)[key] for key in DEFAULT_SETTINGS},
                "legacy_background_jobs": [{"job_id": job.job_id, "status": job.status} for job in active],
                **({"history": {"agent_id": row["agent_id"], "last_job_id": row["job_id"]}}
                   if row and row["agent_id"] else {})}

    def configure(self, character, *, settings):
        _, settings = self.targets.normalize_execution("bilibili_browse", settings)
        self.store.configure_activity_execution(self.ensure(character), settings=settings)
        return self.status(character)

    def manage(self, character, *, action, request_id="", **options):
        if action == "run":
            return self.start(character, request_id=request_id, task=options.get("task", ""),
                read_only=options.get("read_only"), wrap_up_after_minutes=options.get("wrap_up_after_minutes"))
        if action == "status":
            return self.status(character)
        if action == "stop":
            return self.stop(character)
        if action == "configure":
            return self.configure(character, settings=options)
        raise ValueError("activity_action_invalid")

    def stop(self, character, *, decision_id=""):
        owner = HostJobOwner("master", "master")
        row = self.store.role_activity(owner=owner, character_pack_id=character)
        active = self.store.active_role_activity_jobs(row, include_pending=True) if row and row["agent_id"] else []
        if decision_id:
            active = [job for job in active if decision_id in (
                job.payload.get("execution_context", {}).get("initiative_decision_id"),
                job.payload.get("agent_session", {}).get("initiative_decision_id"))]
        current = self.store.get(row["job_id"], owner=owner) if row and row["job_id"] else None
        if row and (not decision_id or (current and current.payload["execution_context"].get("initiative_decision_id") == decision_id)):
            self.store.withdraw_role_activity(row)
        for token in {job.payload.get("parent_turn_token") for job in active if job.payload.get("parent_turn_token")}:
            self.store.revoke_turn(owner=HostJobOwner(row["agent_id"], row["agent_id"]), turn_token=token)
        results = []
        for job in active:
            current = self.store.get(job.job_id, owner=owner)
            if current.status not in {"queued", "running", "paused"}:
                results.append({"ok": True, "job_id": job.job_id, "status": current.status,
                                "reason": "activity_followup_withdrawn"})
                continue
            control = self.runtime.control if job.capability_source == "subagent" else self.job_control
            if control is None:
                results.append({"ok": False, "job_id": job.job_id, "reason": "activity_job_control_unavailable"})
            else:
                results.append({"job_id": job.job_id, **control(job.job_id, owner=owner, action="stop")})
        failure = next((item for item in results if not item.get("ok")), None)
        return {"ok": failure is None, "status": "cancelling" if active else "not_running", "jobs": results,
                **({"reason": failure["reason"]} if failure else {})}
