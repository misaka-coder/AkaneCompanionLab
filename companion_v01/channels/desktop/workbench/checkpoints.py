"""Attest displayed message identities in the selected memory namespace, never by display text."""
from contextlib import contextmanager


@contextmanager
def checkpoint_reader(workbench, scope, agent_id):
    manager = getattr(workbench.engine, 'memcore_manager', None)
    if not getattr(manager, 'available', False):
        yield lambda *a, **kw: False
        return
    loc = workbench.branches.memory_coordinates(scope, agent_id)
    key = (loc['profile_user_id'], loc['session_id'], loc['character_pack_id'])
    ns = manager._memcore_module.Namespace(user_id=key[0], conversation_id=key[1], domain_id=key[2])
    with manager._lock:
        if manager._closing or manager._closed or key in manager._deleting_namespaces:
            yield lambda *a, **kw: False
            return
        store = manager._store_for_namespace(key)  # read; never initialize a working runtime
        def contains(role, *, membership_only=False, **ident):
            if membership_only:
                entry = store.get_entry(namespace=ns, source_id=ident.get('source_id') or '')
                return bool(entry and entry.kind in ({'message.user', 'message.user.voice'} if role == 'user' else {'message.assistant'}))
            if not any(ident.values()) or not hasattr(store, 'resolve_message_checkpoint'):
                return False
            try:
                cut = store.resolve_message_checkpoint(namespace=ns, **ident)
            except manager._memcore_module.SchemaError:
                return False
            return cut['kind'] in ({'message.user', 'message.user.voice'} if role == 'user' else {'message.assistant'})
        yield contains


def attest_events(workbench, scope, agent_id, events):
    nodes = [e for e in events if e['type'] in ('input','final')]
    if not nodes:
        return
    with checkpoint_reader(workbench, scope, agent_id) as contains:
        for event in nodes:
            data = event['data']; data.pop('fork_after_available', None)
            valid = (contains('user', message_id=data.get('message_id')) if event['type'] == 'input'
                     else data.get('status') == 'completed' and contains('assistant', source_id=data.get('fork_after_source_id')))
            if valid:
                data['fork_after_available'] = True


def attest_history(workbench, scope, agent_id, rows, *, inherited):
    if not rows:
        return
    with checkpoint_reader(workbench, scope, agent_id) as contains:
        if inherited:
            rows[:] = [r for r in rows if r['role'] in ('user','assistant') and
                       contains(r['role'], membership_only=True, source_id=r.get('source_id'))]
        for row in rows:
            if inherited:
                # Mutable host annotations describe the parent *now*, not the branch at its cutoff.
                row.update(memory_metadata={}, semantic_tags=[], summary_id='', is_summarized=0)
            if row['role'] in ('user','assistant') and contains(row['role'], source_id=row.get('source_id')):
                row['fork_after_available'] = True
