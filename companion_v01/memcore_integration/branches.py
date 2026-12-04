"""Native conversation-prefix inheritance and its managed namespace storage."""
from __future__ import annotations

import hashlib
import json
import os
import uuid

from companion_v01.skills.requested import stored_requested_skills
from companion_v01.channels.desktop.workbench.memory_requests import stored_requested_memories


class MemcoreBranchStorageMixin:
    def _projection_namespaces(self):
        """Pre-traffic migrations include persisted branches after a restart."""
        root = self.storage_path.parent / "memory_branches"
        with self._lock:
            for manifest in root.glob('*.json'):
                metadata = json.loads(manifest.read_text(encoding='utf-8'))
                key = tuple(metadata['namespace'])
                if len(key) != 3 or not all(isinstance(value, str) for value in key):
                    raise RuntimeError('branch_memory_manifest_invalid')
                expected, _ = self._branch_paths(key)
                if manifest != expected:
                    raise RuntimeError('branch_memory_manifest_invalid')
                self._store_for_namespace(key)
            stores = [self._store, *self._branch_stores.values()]
        return [(store, coordinates) for store in stores for coordinates in store.list_projection_namespaces()]

    def _branch_paths(self, key):
        name = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()
        root = self.storage_path.parent / "memory_branches"
        return root / (name + ".json"), root / (name + ".sqlite3")

    def _store_for_namespace(self, key):
        cached = self._branch_stores.get(key)
        if cached is not None:
            return cached
        manifest, database = self._branch_paths(key)
        if not manifest.exists():
            return self._store
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        if metadata.get("version") != 1 or metadata.get("namespace") != list(key):
            raise RuntimeError("branch_memory_manifest_invalid")
        if not database.is_file():
            raise RuntimeError("branch_memory_storage_missing")
        store = self._memcore_module.SQLiteMemoryStore(str(database))
        self._branch_stores[key] = store
        return store

    def fork_memory_before_input(self, *, source_coordinates, agent_id, source_id):
        return self._fork_memory(source_coordinates=source_coordinates, agent_id=agent_id, source_id=source_id, inclusive=False)

    def fork_memory_after_message(self, *, source_coordinates, agent_id, source_id):
        return self._fork_memory(source_coordinates=source_coordinates, agent_id=agent_id, source_id=source_id, inclusive=True)

    def verify_message_fork(self, *, agent_id, source_id):
        """Crash retry after registration may verify, never initialize an existing agent."""
        key = (agent_id,agent_id,'')
        manifest,database = self._branch_paths(key)
        with self._lock:
            if not manifest.is_file() or not database.is_file():
                raise ValueError('branch_checkpoint_unavailable')
            saved = json.loads(manifest.read_text(encoding='utf-8'))
            if saved.get('namespace')!=list(key) or saved.get('source_id')!=source_id or not saved.get('through_seq'):
                raise ValueError('branch_checkpoint_unavailable')
            system=self._get_system(profile_user_id=agent_id,session_id=agent_id,character_pack_id='',warm_index=False)
            entry=system.store.get_entry(namespace=system.namespace,source_id=source_id)
            if entry is None or entry.seq_no!=saved['through_seq']:
                raise ValueError('branch_checkpoint_unavailable')

    def _fork_memory(self, *, source_coordinates, agent_id, source_id, inclusive):
        source = self._get_system(**source_coordinates, warm_index=False)
        key = (agent_id, agent_id, "")
        manifest, database = self._branch_paths(key)
        with self._lock:
            if key in self._systems:
                if key not in self._branch_stores:
                    raise RuntimeError("branch_memory_destination_initialized")
            database.parent.mkdir(parents=True, exist_ok=True)
            destination = self._branch_stores.get(key)
            fresh = destination is None
            if fresh:
                destination = self._memcore_module.SQLiteMemoryStore(str(database))
            try:
                method = source.fork_after_message if inclusive else source.fork_before_input
                result = method(destination=destination,
                    target_namespace=self._memcore_module.Namespace(user_id=agent_id, conversation_id=agent_id),
                    source_id=source_id)
                if not inclusive and self.reference_store is not None and not manifest.exists():
                    from companion_v01.tools.protocol.references import memory_reference_scope
                    self.reference_store.copy_memory_references(
                        source_scope=memory_reference_scope(**source_coordinates),
                        target_scope=memory_reference_scope(profile_user_id=agent_id,session_id=agent_id,character_pack_id=''))
                boundary = 'through_seq' if inclusive else 'before_seq'
                metadata = {"version":1,"namespace":list(key),"source_id":source_id,boundary:result[boundary]}
                temporary = manifest.with_name(manifest.name + "." + uuid.uuid4().hex + ".tmp")
                try:
                    temporary.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
                    os.replace(temporary, manifest)
                finally:
                    temporary.unlink(missing_ok=True)
            except BaseException:
                if fresh:
                    destination.close()
                raise
            self._branch_stores[key] = destination
            return result


def capture_branch_prefix(manager, *, coordinates, message_id="", source_id=""):
    """Resolve an exact human input; no raw transcript serialization or summary."""
    if manager is None:
        raise ValueError("branch_memory_unavailable")
    source = manager._get_system(**coordinates, warm_index=False)
    try:
        boundary = source.resolve_human_input(message_id=message_id, source_id=source_id)
    except manager._memcore_module.SchemaError as error:
        raise ValueError("branch_persisted_input_unavailable") from error
    entry = source.store.get_entry(namespace=source.namespace, source_id=boundary['source_id'])
    requested_skills = stored_requested_skills(entry.trace_metadata)
    requested_memories = stored_requested_memories(entry.trace_metadata)
    return {"mode":"native_prefix","source_coordinates":dict(coordinates),
        "source_id":boundary["source_id"],"source_turn_id":boundary["turn_id"],
        "before_seq":boundary["seq_no"],
        **({"input_requested_skills": requested_skills} if requested_skills else {}),
        **({"input_requested_memories": requested_memories} if requested_memories else {}),
        "input_attachment_ids":list(entry.memory_metadata.get('current_attachment_ids') or [])}


def import_branch_prefix(manager, *, agent_id, branch_id, snapshot):
    """Create native memory for the new route, retaining original authors and IDs."""
    if snapshot.get("mode") != "native_prefix":
        raise ValueError("branch_legacy_snapshot_requires_recreate")
    return manager.fork_memory_before_input(source_coordinates=snapshot["source_coordinates"],
        agent_id=agent_id, source_id=snapshot["source_id"])
