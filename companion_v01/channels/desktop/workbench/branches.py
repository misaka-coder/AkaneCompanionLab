"""Workbench branch intent, exact historical context and independent Agent admission."""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import uuid

from companion_v01.memcore_integration.branches import capture_branch_prefix, import_branch_prefix
from .branch_projects import capture_project, initialize_project


class WorkbenchBranches:
    def __init__(self, workbench):
        self.workbench = workbench
        self.engine = workbench.engine
        self._lock = threading.RLock()

    @staticmethod
    def coordinates(scope):
        return dict(profile_user_id=scope.profile, session_id=scope.session, character_pack_id=scope.character)

    def memory_coordinates(self, scope, agent_id):
        profile, session = (agent_id, agent_id) if agent_id else self.workbench.material_identity(scope)
        return dict(profile_user_id=profile, session_id=session, character_pack_id='' if agent_id else scope.character)

    @staticmethod
    def public(row):
        return {'branch_id': row['branch_id'], 'agent_id': row['agent_id'],
                'source_agent_id': row['source_agent_id'], 'event_id': row['event_id'],
                'mode': row['data'].get('mode', 'context_snapshot'), 'status': row['status'], 'created_at': row['created_at'],
                **row['data'], **({'prefix_history_available': True} if
                    row['status'] == 'ready' and row['data'].get('mode') == 'fork_after' else {})}

    def fork_prefix(self, scope, agent_id, *, before, limit):
        # The selected session has already been authorized. Do not resolve a parent
        # job/namespace, or decode a legacy branch's potentially large snapshot.
        rows = self.engine.store.list_conversation_branches(**self.coordinates(scope))
        row = next((r for r in rows if agent_id and r['agent_id'] == agent_id and
                    r['status'] == 'ready' and r['data'].get('mode') == 'fork_after'), None)
        if not row or not row['data'].get('source_id'):
            raise ValueError('branch_prefix_unavailable')
        from companion_v01.memcore_integration.fork_dialogue import read_fork_dialogue
        return read_fork_dialogue(self.engine.memcore_manager, agent_id=agent_id, actor=scope.actor,
                                  anchor=row['data']['source_id'], before=before, limit=limit)

    def lineage(self, scope, agent_id, *, with_proofs=False):
        """Visible event ranges, exclusive at every edited human input."""
        self.workbench.sessions.require(scope, agent_id)
        rows = {row['agent_id']: row for row in self.engine.store.list_conversation_branches(
            **self.coordinates(scope)) if row['agent_id'] and row['status'] in {'ready', 'submitted'}}
        result, seen, bound, proofs = [], set(), None, ()
        while True:
            if agent_id in seen:
                raise ValueError('branch_lineage_cycle')
            seen.add(agent_id)
            result.append((agent_id, bound, proofs) if with_proofs else (agent_id, bound))
            row = rows.get(agent_id)
            if row is None:
                return result
            cut = int(row['event_id'][6:]) if row['event_id'].startswith('event:') else 0
            if row['data'].get('mode') == 'fork_after':
                proofs += (agent_id,)
                if cut:
                    cut += 1
            bound = min(bound, cut) if bound is not None else cut
            agent_id = row['source_agent_id']

    def _inherited_dialogue(self, scope, origin, event, proofs):
        """Event sequence and memory commit order are different clocks. Prove every crossed fork."""
        if not proofs:
            return event
        manager = self.engine.memcore_manager
        data, kind = event['data'], event['type']
        if kind == 'input' and data.get('message_id'):
            system = manager._get_system(**self.memory_coordinates(scope, origin),warm_index=False)
            try:
                source_id = system.resolve_human_input(message_id=data['message_id'])['source_id']
            except manager._memcore_module.SchemaError:
                return None
            kinds = {'message.user','message.user.voice'}
        elif kind == 'final' and data.get('status')=='completed' and data.get('fork_after_source_id'):
            source_id = data['fork_after_source_id']
            kinds = {'message.assistant'}
        else:
            return None
        for target in proofs:
            system = manager._get_system(**self.memory_coordinates(scope,target),warm_index=False)
            entry = system.store.get_entry(namespace=system.namespace,source_id=source_id)
            if not entry or entry.kind not in kinds:
                return None
        # Display dialogue only. Debug/goal/attachment receipts can postdate the memory anchor.
        keys = ('speaker','message_id','text','status','fork_after_source_id')
        return {**event,'data':{key:data[key] for key in keys if key in data}}

    def event_owner(self, scope, agent_id, sequence):
        for source, bound, proofs in self.lineage(scope, agent_id, with_proofs=True):
            if bound is not None and sequence >= bound:
                continue
            page = self.workbench.store.agent_view_events(**scope.view_coordinates(source),
                after=sequence - 1, limit=1, before=sequence + 1)
            if page['events']:
                event = self._inherited_dialogue(scope,source,page['events'][0],proofs)
                if event:
                    return source,event
        raise ValueError('agent_view_content_unavailable')

    def events(self, scope, agent_id, *, after=0, limit=100, before=None, latest=False):
        limit = max(1, min(200, int(limit)))
        descending = latest or before is not None
        events, more = [], False
        for source, bound, proofs in self.lineage(scope, agent_id, with_proofs=True):
            end = min(before, bound) if before is not None and bound is not None else before if bound is None else bound
            if end is not None and end <= after:
                continue
            lo, hi = after, before
            visible = []
            while True:
                page = self.workbench.store.agent_view_events(**scope.view_coordinates(source),
                    after=lo, limit=max(32,limit) if proofs else limit, before=hi, latest=descending,
                    dialogue_only=bool(proofs),through=bound - 1 if bound is not None else None)
                visible.extend(verified for event in page['events'] if
                    (verified := self._inherited_dialogue(scope,source,event,proofs)) is not None)
                if not proofs or len(visible)>limit or not page['has_more'] or not page['events']:
                    break
                if descending:
                    hi=page['events'][0]['sequence']
                else:
                    lo=page['events'][-1]['sequence']
            events.extend(visible)
            more = more or page['has_more']
        events.sort(key=lambda event: event['sequence'])
        more = more or len(events) > limit
        events = events[-limit:] if descending else events[:limit]
        return {'ok': True, 'events': events, 'cursor': events[-1]['sequence'] if events else after,
                'has_more': more, 'previous_cursor': events[0]['sequence'] if events else None}

    def history_origin(self, scope, agent_id):
        """Legacy chat rows precede workbench events and follow the same cut."""
        rows = {row['agent_id']: row for row in self.engine.store.list_conversation_branches(
            **self.coordinates(scope)) if row['agent_id'] and row['status'] in {'ready', 'submitted'}}
        seen, bound = set(), None
        while agent_id in rows:
            if agent_id in seen:
                raise ValueError('branch_lineage_cycle')
            seen.add(agent_id)
            row = rows[agent_id]
            if row['event_id'].startswith('history:'):
                cut = int(row['event_id'][8:])
                if row['data'].get('mode') == 'fork_after':
                    cut += 1
                bound = min(bound, cut) if bound is not None else cut
            agent_id = row['source_agent_id']
        return agent_id, bound

    def list(self, scope, agent_id=''):
        self.workbench.sessions.require(scope, agent_id)
        rows = self.engine.store.list_conversation_branches(**self.coordinates(scope))
        return {'ok': True, 'branches': [self.public(row) for row in rows
            if not agent_id or row['source_agent_id'] == agent_id or row['agent_id'] == agent_id]}

    def _event(self, scope, agent_id, event_id):
        if not isinstance(event_id, str):
            raise ValueError('branch_event_id_required')
        if event_id.startswith('event:') and event_id[6:].isdigit():
            seq = int(event_id[6:])
            source, event = self.event_owner(scope, agent_id, seq)
            if event['type'] != 'input':
                raise ValueError('branch_human_input_not_found')
            checkpoint = self.workbench.store.agent_view_run_event(**scope.view_coordinates(source),
                run_id=event['run_id'], event_key='boundary', kind='goal_checkpoint')
            return {'message_id': event['data']['message_id']}, checkpoint or {'status': 'unavailable'}
        if event_id.startswith('history:') and event_id[8:].isdigit():
            seq = int(event_id[8:])
            page = self.workbench.history(scope, agent_id, before=seq + 1, limit=1)
            row = next((row for row in page['messages'] if row['seq_no'] == seq and row['role'] == 'user'), None)
            if row is None:
                raise ValueError('branch_human_input_not_found')
            return {'source_id': row['source_id']}, {'status': 'unavailable'}
        if event_id.startswith('message:') and event_id[8:]:
            # Namespace-safe raw lookup below validates ownership, kind and finality.
            return {'source_id': event_id[8:]}, {'status': 'unavailable'}
        raise ValueError('branch_event_id_invalid')

    @staticmethod
    def validate_input(text, request_id):
        if not isinstance(text, str) or not text.strip() or len(text) > 24000 or '\0' in text:
            raise ValueError('agent_message_body_invalid')
        if not isinstance(request_id, str) or not request_id or len(request_id) > 160 or '\0' in request_id:
            raise ValueError('workbench_request_id_required')

    @staticmethod
    def fingerprint(agent_id, event_id, text):
        return hashlib.sha256(json.dumps([agent_id, event_id, text], ensure_ascii=False).encode()).hexdigest()

    def prepare(self, scope, *, agent_id, event_id, text, request_id):
        self.validate_input(text, request_id)
        self.workbench.sessions.require(scope, agent_id)
        coords = self.coordinates(scope)
        fingerprint = self.fingerprint(agent_id, event_id, text)
        with self._lock:
            row = self.engine.store.get_conversation_branch(**coords, request_id=request_id)
            if row is None:
                identity, checkpoint = self._event(scope, agent_id, event_id)
                snapshot = capture_branch_prefix(getattr(self.engine, 'memcore_manager', None),
                    coordinates=self.memory_coordinates(scope, agent_id), **identity)
                snapshot['source_route'] = {'agent_id': agent_id, 'character_pack_id': scope.character}
                snapshot.update(capture_project(self.workbench, scope, agent_id))
                if isinstance(checkpoint.get('goal'), dict):
                    checkpoint = {**checkpoint, 'goal': {key: value for key, value in checkpoint['goal'].items()
                        if key not in {'profile_user_id', 'session_id', 'character_pack_id'}}}
                snapshot['goal_checkpoint'] = checkpoint
                row = self.engine.store.reserve_conversation_branch(**coords, request_id=request_id,
                    branch_id='branch_' + uuid.uuid4().hex, fingerprint=fingerprint,
                    source_agent_id=agent_id, event_id=event_id, snapshot=snapshot)
            if row['fingerprint'] != fingerprint:
                raise ValueError('branch_request_id_conflict')
            if row['status'] in {'ready', 'submitted'}:
                return row
            record = self.workbench.sessions.require(scope, agent_id)
            preferences = self.workbench.store.agent_view_preferences(owner=scope.owner,
                character_pack_id=scope.character, channel='desktop_pet')
            name = preferences.get(agent_id, {}).get('label') or (record['job'].payload.get('label') if record else None) or '工作会话'
            created = self.workbench.sessions.create(scope, name=name, request_id=row['branch_id'],
                working_directory=row['snapshot'].get('directory', ''))
            if not created.get('ok'):
                raise ValueError(created.get('reason', 'branch_agent_create_failed'))
            new_id = created['agent_id']
            initialize_project(self.workbench, scope, new_id, row['snapshot'])
            import_branch_prefix(self.engine.memcore_manager, agent_id=new_id,
                                 branch_id=row['branch_id'], snapshot=row['snapshot'])
            goal_copy = self._copy_goal(row, new_id)
            data = {'mode': 'native_prefix', 'source_id': row['snapshot']['source_id'], 'goal_copy': goal_copy}
            self.engine.store.update_conversation_branch(row['branch_id'], **coords,
                agent_id=new_id, status='ready', data=data)
            return {**row, 'agent_id': new_id, 'status': 'ready', 'data': data}

    def fork_after(self, scope, *, agent_id, event_id, request_id):
        """Copy an exact native checkpoint, then publish an idle session. No run/goal mutation."""
        if not isinstance(request_id, str) or not request_id or len(request_id) > 160 or "\0" in request_id:
            raise ValueError("workbench_request_id_required")
        if not isinstance(event_id, str) or not isinstance(agent_id, str):
            raise ValueError("branch_event_id_invalid")
        record = self.workbench.sessions.require(scope, agent_id)
        coords = self.coordinates(scope)
        fingerprint = hashlib.sha256(json.dumps(["fork_after", agent_id, event_id, 1]).encode()).hexdigest()
        manager = self.engine.memcore_manager
        with self._lock:
            row = self.engine.store.get_conversation_branch(**coords, request_id=request_id)
            if row is not None and row["fingerprint"] != fingerprint:
                raise ValueError("branch_request_id_conflict")
            if row and row["status"] == "ready":
                return {"ok": True, "duplicate": True, "agent_id": row["agent_id"], "branch": self.public(row)}
            if row is None:
                location = self.memory_coordinates(scope, agent_id)
                if event_id.startswith("event:") and event_id[6:].isdigit():
                    _, event = self.event_owner(scope, agent_id, int(event_id[6:]))
                    data = event["data"]
                    if event["type"] == "input" and data.get("message_id"):
                        identity = {"message_id": data["message_id"]}
                    elif (
                        event["type"] == "final"
                        and data.get("fork_after_source_id")
                        and data.get("status") == "completed"
                    ):
                        identity = {"source_id": data["fork_after_source_id"]}
                    else:
                        raise ValueError("branch_checkpoint_unavailable")
                elif event_id.startswith("history:") and event_id[8:].isdigit():
                    seq = int(event_id[8:])
                    messages = self.workbench.history(scope, agent_id, before=seq + 1, limit=1)["messages"]
                    item = next(
                        (r for r in messages if r["seq_no"] == seq and r["role"] in {"user", "assistant"}), None
                    )
                    if not item or not item.get("source_id"):
                        raise ValueError("branch_checkpoint_unavailable")
                    identity = {"source_id": item["source_id"]}
                else:
                    raise ValueError("branch_event_id_invalid")
                source = manager._get_system(**location, warm_index=False)
                if not callable(getattr(source,'resolve_message_checkpoint',None)):
                    raise ValueError('branch_checkpoint_unavailable')
                try:
                    cut = source.resolve_message_checkpoint(**identity)
                except manager._memcore_module.SchemaError as exc:
                    raise ValueError("branch_checkpoint_unavailable") from exc
                expected_role = (
                    ("user" if event["type"] == "input" else "assistant")
                    if event_id.startswith("event:")
                    else item["role"]
                )
                kinds = {"message.user", "message.user.voice"} if expected_role == "user" else {"message.assistant"}
                if cut["kind"] not in kinds:
                    raise ValueError("branch_checkpoint_unavailable")
                label = record["job"].payload.get("label") if record else "工作会话"
                prefs = self.workbench.store.agent_view_preferences(
                    owner=scope.owner, character_pack_id=scope.character, channel="desktop_pet"
                )
                snapshot = {
                    "mode": "fork_after",
                    "source_id": cut["source_id"],
                    "source_coordinates": location,
                    "label": prefs.get(agent_id, {}).get("label") or label or "工作会话",
                    **capture_project(self.workbench, scope, agent_id),
                }
                row = self.engine.store.reserve_conversation_branch(
                    **coords,
                    request_id=request_id,
                    branch_id="branch_" + uuid.uuid4().hex,
                    fingerprint=fingerprint,
                    source_agent_id=agent_id,
                    event_id=event_id,
                    snapshot=snapshot,
                )
            snap = row["snapshot"]
            key = row["branch_id"]

            def initialize(agent, duplicate):
                if duplicate:
                    return manager.verify_message_fork(agent_id=agent, source_id=snap["source_id"])
                manager.fork_memory_after_message(
                    source_coordinates=snap["source_coordinates"], agent_id=agent, source_id=snap["source_id"]
                )

            created = self.workbench.sessions.runtime.register(
                owner=scope.owner,
                label=snap["label"],
                character_pack_id=scope.character,
                channel="desktop_pet",
                actor_id=scope.actor,
                idempotency_key="workbench-node-fork:" + key,
                conversation_ref=scope.conversation_ref,
                working_directory=snap["directory"],
                snapshot_id=key,
                initialize_snapshot=initialize,
            )
            if not created.get("ok"):
                reason = created.get("reason", "branch_agent_create_failed")
                raise ValueError(
                    "branch_checkpoint_unavailable" if reason == "subagent_snapshot_unavailable" else reason
                )
            new_id = created["agent_id"]
            initialize_project(self.workbench, scope, new_id, snap)
            data = {"mode": "fork_after", "source_id": snap["source_id"], "goal_copy": {"status": "unavailable"}}
            self.engine.store.update_conversation_branch(key, **coords, agent_id=new_id, status="ready", data=data)
            return {
                "ok": True,
                "duplicate": False,
                "agent_id": new_id,
                "branch": self.public({**row, "agent_id": new_id, "status": "ready", "data": data}),
            }

    def _copy_goal(self, row, new_id):
        checkpoint = row['snapshot'].get('goal_checkpoint') or {'status': 'unavailable'}
        goal = checkpoint.get('goal')
        if checkpoint.get('status') != 'captured':
            return {'status': 'unavailable', 'reason': 'historical_goal_checkpoint_unavailable'}
        if goal is None:
            return {'status': 'none'}
        service = self.engine.goal_service
        coords = dict(profile_user_id=new_id, session_id=new_id, character_pack_id='')
        copied = service.get_current(**coords)
        if copied is None:
            result = service.create(**{key: goal.get(key) for key in
                ('objective', 'completion_criteria', 'progress', 'next_step', 'checklist')}, **coords)
            if not result.get('ok'):
                raise ValueError(result.get('reason', 'branch_goal_copy_failed'))
            copied = result['goal']
        status = goal['status'] if goal['status'] in {'complete', 'cancelled'} else 'paused'
        if copied['status'] != status:
            result = service.update(copied['goal_id'], copied['revision'],
                {'status': status, 'blocker': goal.get('blocker', '')}, **coords)
            if not result.get('ok'):
                raise ValueError(result.get('reason', 'branch_goal_copy_failed'))
            copied = result['goal']
        return {'status': 'copied_terminal' if status in {'complete', 'cancelled'} else 'copied_paused',
                'source_goal_id': goal['goal_id'], 'source_revision': goal['revision'], 'goal_id': copied['goal_id']}

    async def create(self, scope, *, agent_id, event_id, text, request_id):
        self.validate_input(text, request_id)
        existing = await asyncio.to_thread(self.engine.store.get_conversation_branch,
            **self.coordinates(scope), request_id=request_id)
        if existing is not None and existing['fingerprint'] != self.fingerprint(agent_id, event_id, text):
            raise ValueError('branch_request_id_conflict')
        if existing is None or existing['status'] != 'submitted':
            identity, _ = await asyncio.to_thread(self._event, scope, agent_id, event_id)
            await asyncio.to_thread(capture_branch_prefix, self.engine.memcore_manager,
                coordinates=self.memory_coordinates(scope, agent_id), **identity)
            # Stop the original route before admitting a replacement. Completed
            # external effects are retained; editing cannot undo a file/write.
            self.workbench.sessions.require(scope, agent_id)
            self.workbench.goals.disarm(scope, agent_id, reason='message_edited')
            deadline = asyncio.get_running_loop().time() + 10
            while True:
                claimed = 0
                if not agent_id:
                    pending = await self.workbench.queue.cancel_queued_workbench_inputs(
                        profile_user_id=scope.profile, session_id=scope.session, character_pack_id=scope.character)
                    claimed = pending['claimed']
                    for item in pending['cancelled']:
                        self.workbench.record(scope, '', item.item_id, 'superseded', 'run_end', {'status': 'stopped'})
                state = await asyncio.to_thread(self.workbench.snapshot, scope, agent_id)
                running = state.get('status') in {'queued', 'running', 'paused'}
                if not running and not claimed:
                    break
                if running:
                    result = await self.workbench.stop(scope, agent_id=agent_id, run_id=state['job_id'],
                        expected_execution_epoch=state['execution_epoch'], expected_revision=state['state_revision'])
                    if not result.get('ok') and result.get('reason') != 'task_not_running' and result.get('status') != 'stale':
                        raise ValueError(result.get('reason', 'branch_source_stop_failed'))
                if asyncio.get_running_loop().time() >= deadline:
                    raise ValueError('branch_source_still_stopping')
                await asyncio.sleep(.05)
        row = await asyncio.to_thread(self.prepare, scope, agent_id=agent_id,
            event_id=event_id, text=text, request_id=request_id)
        if row['status'] == 'submitted':
            return {'ok': True, 'duplicate': True, 'agent_id': row['agent_id'], 'branch': self.public(row),
                    'run_id': row['data'].get('run_id', '')}
        receipt = await self.workbench.submit(scope, agent_id=row['agent_id'], text=text,
            request_id='branch-input:' + row['branch_id'], attachment_ids=row['snapshot'].get('input_attachment_ids'),
            requested_skills=row['snapshot'].get('input_requested_skills'),
            requested_memories=row['snapshot'].get('input_requested_memories'))
        if receipt.get('ok'):
            row['status'] = 'submitted'
            row['data']['run_id'] = receipt.get('run_id', '')
            await asyncio.to_thread(self.engine.store.update_conversation_branch, row['branch_id'],
                **self.coordinates(scope), agent_id=row['agent_id'], status=row['status'], data=row['data'])
            if agent_id:
                await asyncio.to_thread(self.workbench.sessions.action, scope, agent_id, action='archive')
        return {**receipt, 'agent_id': row['agent_id'], 'branch': self.public(row)}
