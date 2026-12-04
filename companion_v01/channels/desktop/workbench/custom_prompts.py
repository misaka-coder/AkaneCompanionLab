"""Owner-authored prompt preferences: physical desktop selection, not memory identity."""
from __future__ import annotations

import re
import sqlite3

from companion_v01.conversation.targets import is_service_domain
from companion_v01.jobs.store.custom_prompts import ACTIVE_ACTIONS, TEMPLATE_ACTIONS
from companion_v01.store.contracts import normalize_character_pack_id


class PromptAccessError(ValueError):
    def __init__(self, status_code, reason):
        super().__init__(reason)
        self.status_code = status_code


_IDENTITY = {'user_id', 'character_pack_id', 'real_user_id', 'agent_id'}
_SELECTOR = re.compile(r'[\w-][\w.-]{0,255}\Z')


def _selection(workbench, data):
    if data.get('real_user_id', 'master') != 'master':
        raise PromptAccessError(403, 'desktop_owner_required')
    session, character = data.get('user_id'), data.get('character_pack_id')
    if (not all(isinstance(v, str) and _SELECTOR.fullmatch(v) for v in (session, character))
            or session.startswith(('qq_', 'subagent_')) or is_service_domain(character)
            or normalize_character_pack_id(character) != character):
        raise ValueError('workbench_scope_required')
    scope = workbench.scope(dict(real_user_id='master', user_id=session, character_pack_id=character))
    agent_id = data.get('agent_id', '')
    if not isinstance(agent_id, str) or len(agent_id) > 200:
        raise ValueError('subagent_id_invalid')
    existing = workbench.engine.store.get_session(scope.profile, scope.session)
    if existing and existing.get('character_pack_id') not in (None, '', scope.character):
        raise PromptAccessError(404, 'session_character_mismatch')
    try:
        workbench.sessions.require(scope, agent_id)
    except ValueError:
        raise PromptAccessError(404, 'subagent_not_found') from None
    return scope, agent_id


def _generation(workbench, scope, agent_id):
    # Private companionship may use a different memory generation from its
    # physical desk. Working sessions have their own, even for a branch.
    manager = getattr(workbench.engine, 'memcore_manager', None)
    if manager is not None:
        profile, session = (agent_id, agent_id) if agent_id else workbench.material_identity(scope)
        try:
            value = manager.custom_prompt_generation(profile_user_id=profile, session_id=session,
                character_pack_id='' if agent_id else scope.character)
        except (RuntimeError, ValueError, OSError, sqlite3.Error):
            pass
        else:
            if type(value) is int and value >= 0:
                return value
    raise PromptAccessError(503, 'custom_prompt_generation_unavailable')


def read_custom_prompts(workbench, data):
    if data.keys() - _IDENTITY:
        raise ValueError('custom_prompt_fields_invalid')
    scope, agent_id = _selection(workbench, data)
    return workbench.store.custom_prompt_snapshot(**scope.view_coordinates(agent_id),
        read_generation=lambda: _generation(workbench, scope, agent_id))


def write_custom_prompts(workbench, data):
    scope, agent_id = _selection(workbench, data)
    action = data.get('action')
    if not isinstance(action, str) or action not in TEMPLATE_ACTIONS | ACTIVE_ACTIONS:
        raise ValueError('custom_prompt_action_invalid')
    fields = {k: v for k, v in data.items() if k not in _IDENTITY and k not in ('action', 'expected_revision')}
    generation = None if action in TEMPLATE_ACTIONS else _generation(workbench, scope, agent_id)
    return workbench.store.change_custom_prompts(**scope.view_coordinates(agent_id), action=action,
        generation=generation, expected_revision=data.get('expected_revision'), fields=fields)
