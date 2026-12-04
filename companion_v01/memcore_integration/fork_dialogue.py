"""Read-only desktop dialogue from a published inclusive fork, never from a live parent.

The kernel's general timeline reader materializes complete entries (including tool and
provider payloads). This narrow SQLite projection uses the fork storage v1 receipt
and scope/sequence index; no runtime or writer is opened just to display a page.
"""
from contextlib import closing
import json
import sqlite3

from .projection.renderers import _QUESTION_ANSWER_PREFIX

# The stored semantic content of these rows is a human utterance / delivered final,
# not the provider envelope. Host/agent wakeups can also produce assistant finals:
# require a real desktop human stimulus in that exact owned turn, or the single
# final explicitly selected and attested by the desktop at branch creation.
_HUMAN = """{a}.kind='message.user' AND {a}.role='user' AND {a}.origin='user'
    AND {a}.actor_id=:actor AND {a}.prompt_visible=1
    AND json_extract({a}.payload_json,'$.channel')='desktop'
    AND json_extract({a}.trace_metadata_json,'$.question_answer_reference') IS NULL
    AND {a}.content NOT LIKE :question_record"""
_SCOPE = "{a}.tenant_id='' AND {a}.user_id=:agent AND {a}.domain_id='' AND {a}.conversation_id=:agent"
_PAGE = f"""WITH invalid(source_id) AS MATERIALIZED (
    SELECT json_extract(c.key,'$[0]') FROM fork_changes c
    WHERE c.scope=json_array('',:agent,'',:agent) AND c.tab='messages' AND (
      c.op IN ('x','d') OR (c.op='u' AND json_type(c.old_fields,'$.turn_role') IS NOT NULL AND EXISTS (
        SELECT 1 FROM messages r WHERE r.source_id=json_extract(c.key,'$[0]') AND
        (r.turn_role IS NOT json_extract(c.old_fields,'$.turn_role') OR
         r.turn_id IS NOT json_extract(c.old_fields,'$.turn_id'))))))
    SELECT m.seq_no,m.role,m.content,m.timestamp FROM messages m
    WHERE {_SCOPE.format(a='m')} AND m.seq_no<=:upper AND m.prompt_visible=1 AND (
      (m.turn_role IN ('stimulus','intermediate') AND {_HUMAN.format(a='m')}) OR
      (m.kind='message.assistant' AND m.origin='assistant' AND m.role='assistant'
       AND m.turn_role='final' AND (m.source_id=:anchor OR (m.turn_id!='' AND EXISTS (
          SELECT 1 FROM messages h WHERE {_SCOPE.format(a='h')} AND h.turn_id=m.turn_id
          AND h.seq_no<=m.seq_no AND h.turn_role='stimulus' AND {_HUMAN.format(a='h')}
          AND h.source_id NOT IN (SELECT source_id FROM invalid))))))
    AND m.source_id NOT IN (SELECT source_id FROM invalid)
    AND length(trim(m.content))>0 ORDER BY m.seq_no DESC LIMIT :count"""


def read_fork_dialogue(manager, *, agent_id, actor, anchor, before=None, limit=60):
    if not agent_id or not anchor or not getattr(manager, 'available', False):
        raise ValueError('branch_prefix_unavailable')
    key = (agent_id, agent_id, '')
    manifest, database = manager._branch_paths(key)
    limit = max(1, min(120, int(limit)))
    try:
        saved = json.loads(manifest.read_text(encoding='utf-8'))
        cut = saved['through_seq']
        if (saved['version'] != 1 or saved['namespace'] != list(key) or saved['source_id'] != anchor
                or type(cut) is not int or cut < 1):
            raise ValueError('branch_prefix_unavailable')
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')  # validate the receipt and read the page from the same snapshot
            receipt = db.execute('SELECT identity_json,result_json FROM conversation_forks LIMIT 1').fetchone()
            if receipt is None:
                raise ValueError('branch_prefix_unavailable')
            identity, result = (json.loads(value) for value in receipt)
            if (len(identity) != 6 or identity[0] != 'after_v1' or identity[3] != anchor
                    or identity[-1] != ['', agent_id, '', agent_id] or result['source_id'] != anchor
                    or result['through_seq'] != cut):
                raise ValueError('branch_prefix_unavailable')
            upper = min(cut, before - 1) if before is not None else cut
            rows = db.execute(_PAGE, dict(agent=agent_id, actor=actor, anchor=anchor,
                                          upper=upper, count=limit+1,
                                          question_record=_QUESTION_ANSWER_PREFIX+'%')).fetchall()
    except (OSError, sqlite3.Error, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('branch_prefix_unavailable') from exc
    more = len(rows) > limit
    messages = [dict(row) for row in reversed(rows[:limit])]
    return {'ok': True, 'source': 'fork_prefix', 'messages': messages, 'has_more': more,
            'next_before_seq': messages[0]['seq_no'] if more else None}
