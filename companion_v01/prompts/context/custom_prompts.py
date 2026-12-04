"""Bind the desktop's actual active view; never trust delivery text or a model tool."""
from ...channels.protocol import ClientMode
from ...jobs.contracts import HostJobOwner
from ...memcore_integration.projection.custom_prompts import CustomPromptSelection, selection_key


def requested_preferences(engine, request):
    client = request.client_context
    if client is None or client.effective_mode != ClientMode.DESKTOP_PET:
        return None
    store = getattr(engine, 'job_store', None)
    if not callable(getattr(store, 'custom_prompt_scope_used', None)):
        return None
    parent = request.tool_coordinates
    agent = request.agent_config
    if agent and agent.scope.memory_coordinates != dict(profile_user_id=request.profile_user_id,
            session_id=request.session_id, character_pack_id=request.character_pack_id):
        return None
    agent_id = agent.scope.agent_id if agent else ''
    owner = HostJobOwner(parent['profile_user_id'], parent['session_id'])
    character = parent['character_pack_id']
    coords = dict(owner=owner, character_pack_id=character, channel='desktop_pet', agent_id=agent_id)
    if not store.custom_prompt_scope_used(**coords):
        return None
    return CustomPromptSelection(selection_key(owner.profile_user_id, owner.session_id, character, agent_id),
                                lambda generation: store.custom_prompt_active(**coords, generation=generation))
