"""Bounded desktop prompt libraries and independent live-session selections."""
from __future__ import annotations

import json
import uuid


class PromptConflict(ValueError):
    pass


TEMPLATE_ACTIONS = frozenset({'save_template', 'delete_template'})
ACTIVE_ACTIONS = frozenset({'apply', 'update', 'end'})
MAX_REVISION = 2**53 - 1


def _integer(value):
    return type(value) is int and 0 <= value < MAX_REVISION


def _content(fields):
    result = {}
    for name, limit in [('title', 80), ('text', 4000)]:
        value = fields.get(name)
        if not isinstance(value, str) or not value.strip() or len(value) > limit or '\0' in value:
            raise ValueError(f'custom_prompt_{name}_invalid')
        try:
            value.encode('utf-8')
        except UnicodeEncodeError:
            raise ValueError(f'custom_prompt_{name}_invalid') from None
        result[name] = value
    keep = fields.get('keep_on_compaction')
    if type(keep) is not bool:
        raise ValueError('custom_prompt_keep_invalid')
    return {**result, 'keep_on_compaction': keep}


def _key(owner, character_pack_id, channel, agent_id, templates=False):
    return (owner.profile_user_id, '' if templates else owner.session_id, character_pack_id,
            channel, '' if templates else agent_id, 'templates' if templates else 'active')


_WHERE = 'profile=? AND session=? AND character=? AND channel=? AND agent=? AND kind=?'


def _load(conn, key):
    row = conn.execute(f'SELECT revision,items FROM desktop_prompt_sets WHERE {_WHERE}', key).fetchone()
    return (row['revision'], json.loads(row['items'])) if row else (0, [])


def _visible(items, generation):
    if not _integer(generation):
        raise ValueError('custom_prompt_generation_invalid')
    return [item for item in items if item['generation'] == generation or
            (item['generation'] < generation and item['keep_on_compaction'])]


def _public(items):
    return [{key: value for key, value in item.items() if key != 'generation'} for item in items]


class CustomPromptSetsMixin:
    def _ensure_custom_prompt_schema(self):
        # DOCUMENT sizes and cardinality are bounded; one index lookup/CAS for a
        # whole selection including its ordering. Empty active rows retain CAS.
        with self._connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS desktop_prompt_sets (
                profile TEXT NOT NULL, session TEXT NOT NULL, character TEXT NOT NULL,
                channel TEXT NOT NULL, agent TEXT NOT NULL, kind TEXT NOT NULL,
                revision INTEGER NOT NULL, items TEXT NOT NULL,
                PRIMARY KEY(profile,session,character,channel,agent,kind)
            ) WITHOUT ROWID''')

    def custom_prompt_scope_used(self, *, owner, character_pack_id, channel, agent_id):
        key = _key(owner, character_pack_id, channel, agent_id)
        with self._read_connect() as conn:
            return conn.execute(f'SELECT 1 FROM desktop_prompt_sets WHERE {_WHERE}', key).fetchone() is not None

    def custom_prompt_active(self, *, owner, character_pack_id, channel, agent_id, generation):
        with self._read_connect() as conn:
            _, items = _load(conn, _key(owner, character_pack_id, channel, agent_id))
        return _public(_visible(items, generation))

    def custom_prompt_snapshot(self, *, owner, character_pack_id, channel, agent_id, read_generation):
        with self._connect() as conn:
            conn.execute('BEGIN')
            library_rev, library = _load(conn, _key(owner, character_pack_id, channel, agent_id, True))
            active_rev, active = _load(conn, _key(owner, character_pack_id, channel, agent_id))
        return {'ok': True, 'templates_revision': library_rev, 'templates': library,
                'active_revision': active_rev, 'active': _public(_visible(active, read_generation())) if active else []}

    def change_custom_prompts(self, *, owner, character_pack_id, channel, agent_id, generation, action,
                              expected_revision, fields):
        """One caller-authorized, optimistic write. No side effects outside this selection."""
        if action not in TEMPLATE_ACTIONS | ACTIVE_ACTIONS:
            raise ValueError('custom_prompt_action_invalid')
        if not _integer(expected_revision):
            raise ValueError('custom_prompt_revision_invalid')
        templates = action in TEMPLATE_ACTIONS
        editing = action in {'save_template', 'apply', 'update'}
        allowed = {'title', 'text', 'keep_on_compaction'} if editing else set()
        if action != 'apply':
            allowed.add('id')
        if fields.keys() - allowed:
            raise ValueError('custom_prompt_fields_invalid')
        adding = action == 'apply' or (action == 'save_template' and 'id' not in fields)
        ident = uuid.uuid4().hex if adding else fields.get('id')
        if not isinstance(ident, str) or len(ident) != 32:
            raise ValueError('custom_prompt_id_invalid')
        content = _content(fields) if editing else {}
        key = _key(owner, character_pack_id, channel, agent_id, templates)
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            revision, items = _load(conn, key)
            if revision != expected_revision:
                raise PromptConflict('custom_prompt_revision_conflict')
            if not templates:
                if not _integer(generation):
                    raise ValueError('custom_prompt_generation_invalid')
                if any(item['generation'] > generation for item in items):
                    raise PromptConflict('custom_prompt_generation_changed')
                items = _visible(items, generation)
            index = len(items) if adding else next((i for i, item in enumerate(items) if item['id'] == ident), -1)
            if index < 0:
                raise PromptConflict('custom_prompt_not_current')
            if editing:
                replacement = {'id': ident, **content, 'revision': revision + 1}
                if not templates:
                    replacement['generation'] = generation
                items[index:index + 1] = [replacement]
            else:
                del items[index]
            if len(items) > (32 if templates else 8) or (not templates and sum(len(i['text']) for i in items) > 8000):
                raise ValueError('custom_prompt_limit_exceeded')
            conn.execute('''INSERT INTO desktop_prompt_sets VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(profile,session,character,channel,agent,kind) DO UPDATE SET
                    revision=excluded.revision,items=excluded.items''',
                (*key, revision + 1, json.dumps(items, ensure_ascii=False, separators=(',', ':'))))
        return {'ok': True}
