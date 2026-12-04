"""Native dispatch snapshots: a trusted batch-local cut, published before registration."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ..conversation.targets import is_service_domain
from ..tools.protocol.invocation import (NATIVE_OPENAI, NATIVE_ANTHROPIC, TOOL_SOURCE_FIELD,
                                         TOOL_INVOCATION_ID_FIELD)


@dataclass(frozen=True)
class DispatchSnapshot:
    identity: str
    boundary: object = field(compare=False, repr=False)


@dataclass(frozen=True)
class UnavailableSnapshot:
    reason: str


def prepare_dispatch_snapshots(engine, calls, *, client_mode, coordinates, request_context,
                               agent_session, input_source_id, turn_id):
    selected = [c for c in calls if c.get('type') == 'spawn_subagent' and c.get('inherit_context') is True
                and c.get(TOOL_SOURCE_FIELD) in (NATIVE_OPENAI, NATIVE_ANTHROPIC) and c.get(TOOL_INVOCATION_ID_FIELD)]
    if not selected:
        return {}
    origin = agent_session.conversation_ref if agent_session else request_context.get('_memory_desktop_ref')
    policy = getattr(engine, 'owner_private_policy', None)
    proof = policy.references.resolve(origin) if policy and isinstance(origin, str) else None
    parent = agent_session.parent_coordinates if agent_session else coordinates
    from ..conversation.private.scope import current_private_scope
    private = current_private_scope(engine)
    reason = 'subagent_snapshot_scope_unsupported'
    boundary = None
    if (client_mode == 'desktop_pet' and proof and proof.get('channel') == 'desktop_pet'
            and (not agent_session or coordinates == agent_session.memory_coordinates)
            and all(proof.get(k) == parent[v] and parent[v] for k,v in (
                ('session','session_id'),('profile','profile_user_id'),('character','character_pack_id')))
            and not is_service_domain(parent['character_pack_id'])
            and not any(parent[k].startswith(('qq_', 'subagent_')) for k in ('profile_user_id', 'session_id'))
            and (agent_session or (not (private and private.shared)
                and (parent['profile_user_id'],parent['session_id']) != ('master','master')))):
        reason = 'subagent_snapshot_boundary_unavailable'
        try:
            from memcore.dispatch_snapshot import capture_dispatch_boundary
            source = engine.memcore_manager._get_system(**coordinates, warm_index=False)
            if (source.namespace.user_id, source.namespace.conversation_id, source.namespace.domain_id) == (
                coordinates['profile_user_id'], coordinates['session_id'], coordinates['character_pack_id']):
                boundary = capture_dispatch_boundary(store=source.store, namespace=source.namespace,
                                                     turn_id=turn_id, input_source_id=input_source_id)
        except Exception:
            pass  # Missing kernel capability, unreadable database or unverifiable turn: never use empty memory.
    cuts = {}
    for c in selected:
        invocation = c[TOOL_INVOCATION_ID_FIELD]
        wire = json.dumps([coordinates, turn_id, input_source_id, invocation], sort_keys=True).encode()
        cuts[invocation] = (DispatchSnapshot('dispatch:' + hashlib.sha256(wire).hexdigest(), boundary)
                            if boundary is not None else UnavailableSnapshot(reason))
    return cuts


def publish_dispatch_snapshot(manager, *, agent_id, snapshot, existing):
    """Publish an immutable receipt; never initialize/overwrite an existing namespace.

    A crash between store and manifest can leave a private orphan, never a registered
    empty child. Atomic hard links prohibit replacing earlier generations on retry.
    """
    from memcore.dispatch_snapshot import copy_dispatch_boundary
    key = (agent_id, agent_id, '')
    manifest, database = manager._branch_paths(key)
    metadata = {'version': 1, 'namespace': list(key), 'dispatch_snapshot': snapshot.identity,
                'input_source_id': snapshot.boundary.input_source_id}
    with manager._lock:
        if manifest.exists():
            verify_dispatch_snapshot(manager, agent_id, snapshot.identity)
            return
        if existing or key in manager._systems or database.exists():
            raise ValueError('subagent_snapshot_destination_conflict')
        database.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=database.parent) as tmp:
            staged = Path(tmp) / 'memory.db'
            store = manager._memcore_module.SQLiteMemoryStore(str(staged))
            try:
                copy_dispatch_boundary(snapshot.boundary, destination=store,
                    target_namespace=manager._memcore_module.Namespace(user_id=agent_id, conversation_id=agent_id))
            finally:
                store.close()
            receipt = Path(tmp) / 'receipt.json'
            receipt.write_text(json.dumps(metadata), encoding='utf-8')
            os.link(staged, database)
            try:
                os.link(receipt, manifest)
            except BaseException:
                database.unlink()
                raise


def verify_dispatch_snapshot(manager, agent_id, identity):
    """A missing published file must never cause fallback to the default store."""
    key = (agent_id, agent_id, '')
    with manager._lock:
        manifest, database = manager._branch_paths(key)
        metadata = json.loads(manifest.read_text(encoding='utf-8'))
        if (not database.is_file() or metadata.get('dispatch_snapshot') != identity
                or metadata.get('version') != 1 or metadata.get('namespace') != list(key)):
            raise ValueError('subagent_snapshot_receipt_conflict')
        store = manager._store_for_namespace(key)
        ns = manager._memcore_module.Namespace(user_id=agent_id, conversation_id=agent_id)
        if not store.get_entry(namespace=ns, source_id=metadata['input_source_id']):
            raise ValueError('subagent_snapshot_receipt_conflict')
