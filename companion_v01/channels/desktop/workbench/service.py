"""Submit desktop input to existing owners; viewing never owns execution."""
from __future__ import annotations

import hashlib
import asyncio
import json
import logging
import threading

from companion_v01.channels.protocol import ClientMode, default_capabilities_for_mode, normalize_voice_output
from companion_v01.conversation.agent_messages import AgentMessageRequest, AgentMessageScope
from companion_v01.conversation.inbox.contracts import SessionInboxItem
from companion_v01.jobs.observations import observation_scope
from companion_v01.skills.requested import WORKBENCH_REQUESTED_SKILLS, normalize_requested_skills, stored_requested_skills
from akane_plugin import PluginInvocationContext
from ..delivery.events import DesktopTurnEventRelay
from ..delivery.mirror import DesktopEventMirror, desktop_frame_presentation
from ..turns import process_background_desktop_turn
from .sessions import WorkbenchScope, WorkbenchSessions
from .resources import WorkbenchResources
from .memory_requests import WORKBENCH_REQUESTED_MEMORIES, resolve_requested_memories, stored_requested_memories


class DesktopWorkbench:
    def __init__(self, *, engine, queue, references, turn_requests,
                 desktop_event_delivery=None, desktop_event_available=None):
        self.engine = engine
        self.queue = queue
        self.references = references
        self.turn_requests = turn_requests
        self.desktop_event_delivery = desktop_event_delivery
        self.desktop_event_available = desktop_event_available
        self.sessions = WorkbenchSessions(engine)
        self.store = engine.job_store
        self.resources = WorkbenchResources(self)
        from .models import WorkbenchModels
        self.models = WorkbenchModels(self)
        from .projects import WorkbenchProjects
        self.projects = WorkbenchProjects(self)
        from .branches import WorkbenchBranches
        from companion_v01.goals.desktop import GoalDesktopAdapter
        self.branches = WorkbenchBranches(self)
        self.goals = GoalDesktopAdapter(engine=engine, workbench=self)
        from .recovery import WorkbenchRecovery
        self.recovery = WorkbenchRecovery(self)
        self._history_lock = threading.RLock()
        queue.register_handler("desktop_workbench", self._run_role, on_error=self._run_error)

    def scope(self, payload):
        profile = payload.get("real_user_id")
        session = payload.get("user_id")
        character = self.engine._resolve_payload_character_pack_id(payload)
        if not all(isinstance(value, str) and value.strip() and len(value) <= 256 and "\0" not in value
                   for value in (profile, session, character)):
            raise ValueError("workbench_scope_required")
        return WorkbenchScope(profile.strip(), session.strip(), character,
            self.references.issue_desktop(profile_user_id=profile.strip(), session_id=session.strip(),
                                           character_pack_id=character, owner_private=profile.strip() == "master"))

    def material_identity(self, scope, agent_id=""):
        # The shared Agent core executes tools/media with its parent coordinates;
        # the role's private companionship alias applies only to role turns.
        if agent_id:
            return scope.profile, scope.session
        policy = getattr(self.engine, "owner_private_policy", None)
        if policy is None:
            return scope.profile, scope.session
        return policy.resolve({"real_user_id": scope.profile, "user_id": scope.session, "client_mode": "desktop_pet",
            "_memory_desktop_ref": scope.conversation_ref}, character=scope.character).memory_identity

    def record(self, scope, agent_id, run_id, key, kind, data, content="", *, expected_job_attempt=None):
        if kind == "run_start":
            data = {key: value for key, value in data.items() if key != "control_id"}
        result = self.store.append_agent_view_event(**scope.view_coordinates(agent_id), run_id=run_id,
            event_key=key, kind=kind, data=data, content=content, expected_job_attempt=expected_job_attempt)
        if not result["ok"]:
            raise RuntimeError(result["reason"])
        return result

    def observer(self, scope, agent_id, run_id, *, epoch, execution_epoch=None):
        counter, lock = 0, threading.Lock()

        def sink(kind, data, content):
            nonlocal counter
            guarded_delta = execution_epoch is not None and kind == "model_delta"
            if execution_epoch is not None and not guarded_delta:
                job = self.store.get(run_id, owner=scope.owner)
                if job is None or job.attempts != execution_epoch:
                    return  # A replaced worker cannot publish as the new claim.
            if kind == "room_wake_final":
                self.record_room_wake_final(scope, agent_id, run_id, content, source_id=data.get('fork_after_source_id'))
                return
            with lock:
                index, counter = counter, counter + 1
            if execution_epoch is not None and execution_epoch > 1:
                data = {**data, "execution_epoch": execution_epoch}
            if kind == "model_retry":
                if execution_epoch is None:
                    item = self.engine.session_inbox_store.get_desktop_input(run_id, **self.recovery.coordinates(scope))
                    if item is None or item.attempts != epoch or not self.queue.active_turn_token(item):
                        return  # A retired role claim cannot replace the current wait observation.
                data = {**data, "execution_epoch": execution_epoch if execution_epoch is not None else epoch}
            self.record(scope, agent_id, run_id, f"observation:{epoch}:{index}", kind, data, content,
                expected_job_attempt=execution_epoch if guarded_delta else None)
        return sink

    def record_room_wake_final(self, scope, agent_id, run_id, speech, *, source_id=None):
        # One natural answer per original run, independent of model deltas,
        # delivery sequence, wake retries and whether a window is connected.
        self.record(scope, agent_id, run_id, "room_wake:final", "final",
            {"status": "completed", "text": speech[:1000], **({'fork_after_source_id':source_id} if source_id else {})}, speech)

    def agent_observer(self, request, agent_scope):
        if request.execution_context["client_mode"] != "desktop_pet" or not request.run_id:
            return None
        scope = WorkbenchScope(agent_scope.parent_profile_user_id, agent_scope.parent_session_id,
            agent_scope.parent_character_pack_id, agent_scope.conversation_ref)
        job = self.store.get(request.run_id, owner=scope.owner)
        if job is None or request.execution_epoch != job.attempts:
            return None
        self.history_boundary(scope, agent_scope.agent_id)
        self.goal_checkpoint(scope, agent_scope.agent_id, request.run_id)
        epoch = f"v2:{job.attempts}" if job.attempts > 1 else job.recovery_epoch
        return self.observer(scope, agent_scope.agent_id, request.run_id, epoch=epoch,
            execution_epoch=job.attempts)

    def events(self, scope, agent_id, *, after=0, limit=100, before=None, latest=False, view='lineage'):
        if view == 'local':
            self.sessions.require(scope, agent_id)
            page = self.store.agent_view_events(**scope.view_coordinates(agent_id), after=after, limit=limit,
                                                before=before, latest=latest)
        elif view == 'lineage':
            page = self.branches.events(scope, agent_id, after=after, limit=limit, before=before, latest=latest)
        else:
            raise ValueError('workbench_events_view_invalid')
        # Historical rows may still contain an old private coordinator token.
        page["events"] = [{**event, "data": {key: value for key, value in event["data"].items()
            if key != "control_id"}} if event["type"] == "run_start" else event for event in page["events"]]
        from .checkpoints import attest_events
        attest_events(self, scope, agent_id, page['events'])
        return page

    def content(self, scope, agent_id, sequence, *, offset=0, limit=8000):
        source, _ = self.branches.event_owner(scope, agent_id, sequence)
        return self.store.agent_view_content(sequence, **scope.view_coordinates(source), offset=offset, limit=limit)

    def list_sessions(self, scope, *, cursor=0):
        # Viewing this desktop conversation opts its later desktop notifications
        # into durable display, including while every workbench window is closed.
        self.store.set_agent_view_preference(**scope.view_coordinates())
        page = self.sessions.list(scope, cursor=cursor)
        page["character"].update(self._role_state(scope))
        for agent_id in [""] + [item["agent_id"] for item in page["sessions"]]:
            self.history_boundary(scope, agent_id)
        branches = self.branches.list(scope)["branches"]
        for item in page["sessions"]:
            item["branch"] = next((branch for branch in branches if branch["agent_id"] == item["agent_id"]), None)
        return page

    def history_boundary(self, scope, agent_id):
        with self._history_lock:
            saved = self.store.agent_view_run_event(**scope.view_coordinates(agent_id), run_id="history", kind="history_boundary")
            if saved is not None:
                return saved["seq"]
            profile, session = (agent_id, agent_id) if agent_id else self.material_identity(scope)
            character = "" if agent_id else scope.character
            rows = self.engine.store.get_session_messages(profile_user_id=profile, session_id=session,
                character_pack_id=character, limit=1)
            boundary = int(rows[-1]["seq_no"]) if rows else 0
            self.record(scope, agent_id, "history", "origin", "history_boundary", {"seq": boundary})
            return boundary

    def queued_delivery(self, item, payload):
        candidate = dict(payload)
        if not candidate.get("user_id") and candidate.get("session_id"):
            candidate["user_id"] = candidate["session_id"]
        if not candidate.get("real_user_id") and candidate.get("user_id"):
            candidate["real_user_id"] = candidate["user_id"]
        try:
            scope = self.scope(candidate)
        except ValueError:
            return None
        preferences = self.store.agent_view_preferences(owner=scope.owner,
            character_pack_id=scope.character, channel="desktop_pet")
        if "" not in preferences:
            return None
        return self.role_delivery(scope, item.item_id, item.attempts)

    @staticmethod
    def final_data(final):
        content = str(final.get("speech") or "")
        refs = list(final.get("artifacts") or [])
        for effect in final.get("tool_events") or []:
            generated = effect.get("generated_file") or effect.get("file")
            if isinstance(generated, dict):
                handle = generated.get("generated_handle") or generated.get("attachment_handle") or generated.get("handle")
                if handle and not any(ref.get("handle") == handle for ref in refs):
                    refs.append({"handle": handle})
        return {"text": content[:1000], "status": "stopped" if final.get("status") == "stopped" else
                "failed" if final.get("_transient_final_failure") else "completed", "artifacts": refs,
                **({'fork_after_source_id': final['_workbench_final_source']} if content and final.get('_workbench_final_source') else {})}

    def role_delivery(self, scope, run_id, epoch):
        def deliver(frame):
            envelope = frame.get("_desktop_turn_event")
            events = envelope["events"] if envelope else [{"type": "final", "payload": frame}]
            sequence = envelope["sequence"] if envelope else hashlib.sha256(
                json.dumps(frame, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            for index, event in enumerate(events):
                kind = event["type"]
                if kind in {"stream_start", "stream_end", "speech_chunk", "voice_segment", "voice_unit_end", "speech_unit_text"}:
                    continue  # Sentences are the durable text projection; no per-token SQLite writes.
                if kind == "final":
                    final = event["payload"]
                    content = str(final.get("speech") or "")
                    data = self.final_data(final)
                else:
                    content = str(event.get("text") or "")
                    data = dict(event)
                    if content:
                        data["text"] = content[:1000]
                self.record(scope, "", run_id, f"attempt:{epoch}:stream:{sequence}:{index}", kind, data, content)
            return {"ok": True, "status": "stored_for_display"}
        return deliver

    def snapshot(self, scope, agent_id):
        self.sessions.require(scope, agent_id)
        if agent_id:
            state = {**self.engine.host_subagent_jobs.session(agent_id, owner=scope.owner,
                character_pack_id=scope.character, channel="desktop_pet"),
                "usage": self.store.agent_view_usage(**scope.view_coordinates(agent_id))}
            state["run_id"] = state.get("job_id", "")
            self.recovery.short_retry(scope, agent_id, state)
            state["maintenance"] = self.recovery.maintenance(scope, agent_id)
            state["project_context"] = self.projects.snapshot(scope, agent_id, state=state)
            return state
        state = {**self._role_state(scope), "usage": self.store.agent_view_usage(**scope.view_coordinates())}
        self.recovery.short_retry(scope, "", state)
        state["maintenance"] = self.recovery.maintenance(scope, "")
        state["project_context"] = self.projects.snapshot(scope, "", state=state)
        return state

    def _role_state(self, scope):
        """Read physical inbox ownership, not a private-memory alias or event page."""
        return self.recovery.role_state(scope)

    def bootstrap(self, scope):
        """Restore the role through the same memory identity used by its turns."""
        profile, session_id = self.material_identity(scope)
        # UI session metadata belongs to the physical desktop conversation. The
        # private memory alias can be shared by several characters and must not
        # be mistaken for a desktop session's character binding.
        existing = self.engine.store.get_session(scope.profile, scope.session)
        if existing and existing.get("character_pack_id") not in (None, "", scope.character):
            raise ValueError("session_character_mismatch")
        session = self.engine.store.ensure_session(profile_user_id=scope.profile, session_id=scope.session,
            character_pack_id=scope.character)
        latest = self.engine.store.get_latest_eval_turn_for_session(profile_user_id=profile,
            session_id=session_id, character_pack_id=scope.character)
        final = latest.get("final_json") if latest else None
        return {"ok": True, "session": {key: session[key] for key in ("session_id", "character_pack_id", "display_title")},
                "latest_final_json": final if isinstance(final, dict) else None,
                "history": self.history(scope, "", limit=120, view="conversation")}

    def history(self, scope, agent_id, *, before=None, limit=60, view="preceding"):
        self.sessions.require(scope, agent_id)
        if view == 'fork_prefix':
            return self.branches.fork_prefix(scope, agent_id, before=before, limit=limit)
        selected = agent_id
        if view not in {"preceding", "conversation"} or (view == "conversation" and agent_id):
            raise ValueError("workbench_history_view_invalid")
        if view == "preceding":
            agent_id, inherited_cut = self.branches.history_origin(scope, agent_id)
            boundary = self.history_boundary(scope, agent_id)
            if inherited_cut is not None:
                boundary = min(boundary, inherited_cut - 1)
            before = min(before, boundary + 1) if before else boundary + 1
        profile, session = (agent_id, agent_id) if agent_id else self.material_identity(scope)
        character = "" if agent_id else scope.character
        from .checkpoints import attest_history
        # Inherited host rows must pass membership before counting a page: a block of
        # invisible rows is neither an empty transcript nor proof of a next page.
        rows = []
        while len(rows) <= limit:
            page = self.engine.store.get_session_messages(profile_user_id=profile, session_id=session,
                character_pack_id=character, limit=limit + 1, before_seq=before)
            if not page:
                break
            before = int(page[0]['seq_no'])
            exhausted = len(page) <= limit
            attest_history(self, scope, selected, page, inherited=selected != agent_id)
            rows[:0] = page
            if exhausted:
                break
        more = len(rows) > limit
        rows = rows[-limit:]
        cursor = int(rows[0]['seq_no']) if more else None
        from ..inbound.attachments import desktop_message_attachment_cards
        material_profile, material_session = self.material_identity(scope, selected)
        for row in rows:
            row["attachments"] = [] if selected != agent_id else desktop_message_attachment_cards(self.engine, message=row,
                profile_user_id=material_profile, session_id=material_session, character_pack_id=scope.character)
            if row["role"] == "user":
                metadata = dict(row.get("memory_metadata") or {})
                row["requested_skills"] = stored_requested_skills(metadata)
                row["requested_memories"] = stored_requested_memories(metadata)
                metadata.pop(WORKBENCH_REQUESTED_SKILLS, None)
                metadata.pop(WORKBENCH_REQUESTED_MEMORIES, None)
                row["memory_metadata"] = metadata
        return {"ok": True, "messages": rows, "source": "conversation_store", "has_more": more,
                "next_before_seq": cursor}

    async def submit(self, scope, *, agent_id, text, request_id, attachment_ids=None, input_content=None, prefer_steer=False,
                     input_display=None, requested_skills=None, requested_memories=None,
                     voice_output_enabled=None, current_visual=None, desktop_activity=None):
        if not isinstance(text, str) or not text.strip() or len(text) > 24000 or "\0" in text:
            raise ValueError("agent_message_body_invalid")
        if not isinstance(request_id, str) or not request_id or len(request_id) > 160 or "\0" in request_id:
            raise ValueError("workbench_request_id_required")
        requested_skills = normalize_requested_skills(requested_skills)
        self.sessions.require(scope, agent_id)
        self.history_boundary(scope, agent_id)
        import asyncio
        requested_memories = await asyncio.to_thread(resolve_requested_memories, self, scope, agent_id, requested_memories) if requested_memories else []
        separate_turn = bool(requested_skills or requested_memories)
        prefer_steer = prefer_steer and not separate_turn
        attachment = {}
        if attachment_ids:
            from ..inbound.attachments import resolve_desktop_attachment_refs
            profile, session = self.material_identity(scope, agent_id)
            items, skipped = await asyncio.to_thread(resolve_desktop_attachment_refs, self.engine,
                profile_user_id=profile, session_id=session, character_pack_id=scope.character,
                attachment_ids=attachment_ids)
            if skipped or not items:
                raise ValueError("workbench_attachment_unavailable")
            attachment = {"attachment_ids": [item["attachment_id"] for item in items],
                          "artifacts": [{"handle": item["attachment_handle"]} for item in items]}
        input_record = {"actor_stable_id": scope.actor, "actor_display_name": "我", "source_message_id": request_id}
        if requested_skills:
            input_record[WORKBENCH_REQUESTED_SKILLS] = requested_skills
        if requested_memories:
            input_record[WORKBENCH_REQUESTED_MEMORIES] = requested_memories
        if input_content is not None:
            # Only internal question integration sets this, never HTTP messages.
            input_record.update(content=input_content, memory_message=input_content)
        if attachment:
            input_record.update(current_attachment_ids=attachment["attachment_ids"],
                memory_metadata={"current_attachment_ids": attachment["attachment_ids"]})
        if agent_id:
            request = AgentMessageRequest(message_id=request_id, sender="human", sender_id=scope.actor,
                recipient="subagent", recipient_agent_id=agent_id, body=text,
                scope=AgentMessageScope(profile_user_id=scope.profile, session_id=scope.session,
                    character_pack_id=scope.character, channel="desktop_pet", actor_stable_id=scope.actor,
                    actor_profile_user_id=scope.profile, authorization_profile_user_id=scope.profile,
                    conversation_ref=scope.conversation_ref),
                reply_delivery={"channel": "desktop_workbench", "context": {
                    "profile": scope.profile, "session": scope.session, "character": scope.character,
                    "agent_id": agent_id}},
                input_record=input_record)
            receipt = await asyncio.to_thread(self.engine.agent_messages.send, request, separate_turn=separate_turn)
            run_id = str(receipt.get("job_id") or "")
        else:
            capabilities = list(dict.fromkeys([*default_capabilities_for_mode(ClientMode.DESKTOP_PET), "speech_units_v1"]))
            payload = {"user_id": scope.session, "real_user_id": scope.profile,
                "character_pack_id": scope.character, "message": text, "source_message_id": request_id,
                "actor_stable_id": scope.actor, "actor_profile_user_id": scope.profile,
                "authorization_profile_user_id": scope.profile, "actor_display_name": "我",
                "client_mode": "desktop_pet", "client_capabilities": capabilities,
                "voice_output_enabled": normalize_voice_output(voice_output_enabled)}
            if isinstance(current_visual, dict) and current_visual:
                payload["current_visual"] = dict(current_visual)
            if isinstance(desktop_activity, dict) and desktop_activity:
                payload["desktop_activity"] = dict(desktop_activity)
            payload.update(input_record)
            policy = getattr(self.engine, "owner_private_policy", None)
            coordinates = (scope.profile, scope.session)
            if policy is not None:
                policy.stamp_desktop(payload, owner_authenticated=True, character=scope.character)
                coordinates = policy.resolve(payload, character=scope.character).memory_identity
            source_id = "workbench:" + hashlib.sha256(json.dumps(
                [scope.profile, scope.session, scope.character, request_id], ensure_ascii=False).encode()).hexdigest()
            receipt = await self.queue.enqueue(session_key="\0".join(coordinates), profile_user_id=scope.profile,
                session_id=scope.session, kind="turn", payload={"turn_payload": payload},
                source="desktop_workbench", source_event_id=source_id, schedule=not prefer_steer)
            run_id = str(receipt.get("item_id") or "")
            if prefer_steer and receipt.get("ok") and run_id:
                item = receipt.get("item")
                if receipt.get("status") == "queued" or getattr(item, "status", "") == "queued":
                    key = "\0".join(coordinates)
                    claim = await self.queue.claim_for_active_turn(key, run_id)
                    if claim.get("ok"):
                        accepted = self.queue.offer_steer(self.engine.turn_coordinator, item=claim["item"],
                            profile_user_id=coordinates[0], session_id=coordinates[1],
                            actor_id=scope.actor, content=input_content or text,
                            actor_display_name="我", channel="desktop_pet", memory_domain=scope.character,
                            source_id="steer_" + run_id)
                        if accepted.get("ok"):
                            receipt = {**accepted, "item_id": run_id}
                        else:
                            requeued = await self.queue.requeue_claim(run_id, claim_token=claim["claim_token"],
                                error=accepted.get("reason", "steer_not_accepted"))
                            if not requeued.get("ok"):
                                return requeued
                            await self.queue.schedule_session(key)
                    else:
                        await self.queue.schedule_session(key)
        if receipt.get("ok") and run_id:
            display_text = input_display['text'] if input_display is not None else text
            self.record(scope, agent_id, run_id, "input:" + request_id, "input",
                {"message_id": request_id, "speaker": "我", "text": display_text[:1000],
                 **({key: value for key, value in input_display.items() if key != 'text'} if input_display is not None else {}),
                 **({"requested_skills": requested_skills} if requested_skills else {}),
                 **({"requested_memories": requested_memories} if requested_memories else {}),
                 "artifacts": attachment.get("artifacts", [])}, display_text)
        return {key: value for key, value in {**receipt, "run_id": run_id}.items() if key != "item"}

    async def _run_role(self, _key: str, items: list[SessionInboxItem]):
        item = items[0]
        payload = dict(item.payload["turn_payload"])
        scope = self.scope(payload)
        payload["memory_idempotency_key"] = "session-inbox:" + item.item_id
        policy = getattr(self.engine, "owner_private_policy", None)
        coordinates = policy.resolve(payload, character=scope.character).memory_identity if policy else (scope.profile, scope.session)
        context = PluginInvocationContext(scope.profile, scope.session, "desktop_pet",
            character_pack_id=scope.character, conversation_ref=scope.conversation_ref)

        role_deliver = self.role_delivery(scope, item.item_id, item.attempts)
        mirror = DesktopEventMirror(self.desktop_event_delivery, available=self.desktop_event_available)

        def _dual_deliver(envelope):
            result = role_deliver(envelope)
            mirror.enqueue(envelope)
            return result

        relay = DesktopTurnEventRelay(payload, _dual_deliver)
        with self.turn_requests.inbound(context) as inbound:
            try:
                async with self.engine.turn_coordinator.hold(*coordinates, actor_id=scope.actor,
                        channel="desktop_pet", memory_domain=scope.character) as token:
                    with self.queue.active_turn(items, token):
                        from companion_v01.agent.turns.media import gate_pending_turn
                        await asyncio.to_thread(gate_pending_turn, self.engine, payload,
                            profile_user_id=coordinates[0], session_id=coordinates[1], character_pack_id=scope.character)
                        # Like QQ, fencing is before run_start/input/model/tool work.
                        await self.queue.begin_processing(items)
                        self.record(scope, "", item.item_id, f"start:{item.attempts}", "run_start",
                            {"attempt": item.attempts, "execution_epoch": item.attempts})
                        payload["_turn_control_id"] = token
                        async with relay:
                            # This accepted input is owned by the queue, not a viewing HTTP
                            # request. Explicit stop still revokes this exact coordinator token.
                            with self.engine.turn_coordinator.execution_scope(token, cancelled=lambda: False):
                                with self.turn_requests.processing_inbound(inbound, token):
                                    self.goal_checkpoint(scope, "", item.item_id)
                                    with observation_scope(self.observer(scope, "", item.item_id, epoch=item.attempts)):
                                        frame = await process_background_desktop_turn(self.engine, payload, relay)
                            stopped = frame.get("status") == "stopped"
                            failed = bool(frame.get("_transient_final_failure"))
                            speech = str(frame.get("speech") or "")
                            self.record(scope, "", item.item_id, f"final:{item.attempts}", "final",
                                self.final_data(frame), speech)
                            if not stopped and not failed:
                                if mirror.enabled:
                                    mirror.enqueue(relay.final_presentation(desktop_frame_presentation(frame)))
                                relay.closed = True
                            elif stopped:
                                if mirror.enabled and relay.started and not relay.closed:
                                    mirror.enqueue(relay.envelope([
                                        {"type": "turn_stopped"},
                                        {"type": "stream_end", "status": "stopped"},
                                    ]))
                                relay.closed = True
                            elif failed:
                                if mirror.enabled and relay.started and not relay.closed:
                                    mirror.enqueue(relay.envelope([
                                        {"type": "stream_error", "error": "desktop_session_turn_incomplete",
                                         "message": "后台任务未能完成。", "retryable": True},
                                        {"type": "stream_end", "status": "error"},
                                    ]))
                                relay.closed = True
                        self.turn_requests.finish_inbound(inbound, model_status="stopped" if stopped else "failed" if failed else "completed",
                            delivery_status="stored_for_display", reason=str(frame.get("reason") or ""))
            finally:
                await mirror.close()


    def _run_error(self, _key, items, exc):
        from ....agent.turns.media import PendingTurnCooldown
        if isinstance(exc, PendingTurnCooldown):
            return  # Original queue owns the real waiting deadline; no failed run began.
        logging.getLogger("akane.workbench").error("workbench turn failed",
            exc_info=(type(exc), exc, exc.__traceback__))
        for item in items:
            scope = self.scope(item.payload["turn_payload"])
            self.record(scope, "", item.item_id, f"failed:{item.attempts}", "run_error",
                {"reason": str(getattr(exc, "reason", "") or type(exc).__name__)})

    async def stop(self, scope, *, agent_id, run_id, expected_execution_epoch=None, expected_revision=None):
        return await self.recovery.stop(scope, agent_id=agent_id, run_id=run_id,
            expected_execution_epoch=expected_execution_epoch, expected_revision=expected_revision)

    def continue_run(self, scope, **control):
        return self.recovery.continue_run(scope, **control)

    def goal_checkpoint(self, scope, agent_id, run_id):
        """Freeze goal state at admitted execution boundary, never enqueue time."""
        with self._history_lock:
            saved = self.store.agent_view_run_event(**scope.view_coordinates(agent_id),
                run_id=run_id, event_key="boundary", kind="goal_checkpoint")
            if saved is not None:
                return saved
            service = getattr(self.engine, "goal_service", None)
            if service is None:
                checkpoint = {"status": "unavailable"}
            else:
                checkpoint = {"status": "captured", "goal": service.get_current(
                    **self.branches.memory_coordinates(scope, agent_id))}
            self.record(scope, agent_id, run_id, "boundary", "goal_checkpoint", checkpoint)
            return checkpoint

    def questions(self, scope, agent_id, *, offset=0, limit=50):
        self.sessions.require(scope, agent_id)
        rows = self.engine.question_service.list_questions(
            **self.branches.memory_coordinates(scope, agent_id), attention_only=True, offset=offset, limit=limit)
        private = {"profile_user_id", "session_id", "character_pack_id"}
        return {"ok": True, "next_offset": offset + limit if len(rows) == limit else None,
            "questions": [{key: value for key, value in row.items()
            if key not in private} for row in rows]}

    async def answer_question(self, scope, agent_id, *, question_id, expected_revision, selected, custom, answer_id):
        import asyncio
        self.sessions.require(scope, agent_id)
        result = await asyncio.to_thread(self.engine.question_service.answer, question_id,
            expected_revision=expected_revision, selected=selected, custom=custom,
            answer_id=answer_id, actor_id=scope.actor,
            **self.branches.memory_coordinates(scope, agent_id))
        if not result.get("ok"):
            return result
        if result["answer"].get("delivery_status") == "accepted":
            return {**result, "delivery": result["answer"]["delivery_receipt"]}
        compact = ("人类对已登记问题的回答（仅表示回答，不构成额外工具授权）：\n问题ID：" + question_id +
            "\n题目：" + result["question"]["prompt"] + "\n选项ID：" + ", ".join(result["answer"]["selected"]) +
            "\n自定义回答：" + result["answer"]["custom"])
        try:
            question, answer = result['question'], result['answer']
            labels = [option['label'] for option in question['options'] if option['option_id'] in answer['selected']]
            display = {'input_kind': 'question_answer', 'question_id': question_id,
                'question_prompt': question['prompt'],
                'text': '\n'.join([*labels, *([answer['custom']] if answer['custom'] else [])])}
            receipt = await self.submit(scope, agent_id=agent_id, text=compact,
                input_content=result["event_text"], request_id=result["source_id"], prefer_steer=True,
                input_display=display)
        except ValueError as exc:
            receipt = {"ok": False, "status": "failed", "reason": str(exc)}
        except Exception as exc:
            # The answer is durable; an interrupted submit may already have
            # accepted its stable source ID. Preserve unknown, never invent failure.
            logging.getLogger("akane.workbench").error("question answer handoff failed type=%s", type(exc).__name__)
            receipt = {"status": "unknown", "reason": type(exc).__name__}
        updated = await asyncio.to_thread(self.engine.question_service.mark_answer_delivery,
            question_id, answer_id, receipt=receipt, **self.branches.memory_coordinates(scope, agent_id))
        return {**updated, "duplicate": result.get("duplicate", False), "delivery": receipt}
