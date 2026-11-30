"""Purpose-based guidance through the existing context and provider-message paths."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import json
import shutil
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import config
from companion_v01.agent.contracts import AgentSessionConfig, AgentSessionScope
from companion_v01.agent.subagents.preferences import SHARED_PROMPT_HEADER, QQ_REPLY_GUIDANCE
from companion_v01.channels.protocol import ClientMode, ClientProtocolContext
from companion_v01.characters.profiles import load_persona_config
from companion_v01.prompts import harness
from companion_v01.prompts.assembly import prepare_context
from companion_v01.prompts.builder import PromptBuilder, TOOL_CONTEXT_STABLE_RULES
from companion_v01.prompts.context.output_protocol import OUTPUT_PROTOCOL_MODE_KEY
from companion_v01.prompts.contracts import ContextRequest
from companion_v01.prompts.profiles import PromptProfileRegistry
from companion_v01.tools.exposure.models import CapabilitySelection
from tests.support.memcore import _PromptContextEngine, _PromptContextMemcoreManager


class HarnessPromptTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / 'harness'
        shutil.copytree(harness.PRESET_DIRECTORY, self.directory)
        self.preset = self.directory / 'preset.toml'
        self.preset.write_text(self.preset.read_text(encoding='utf-8').replace('variant = "legacy"', 'variant = "v0.2"'), encoding='utf-8')
        self.enterContext(patch.object(harness, 'PRESET_DIRECTORY', self.directory))
        self.enterContext(patch.object(config, 'MEMORY_BACKEND', 'memcore'))
        self.enterContext(patch.object(config, 'LLM_AUTO_COMPACT_TOKEN_LIMIT', 0))
        self.enterContext(patch.object(config, 'MEMCORE_COMPACTION_REQUEST_MODE', 'independent'))

    def request(self, mode=ClientMode.DESKTOP_PET, *, worker=False, **kwargs):
        values = dict(session_id='qq_group_123' if mode == ClientMode.QQ_TEXT else 'desktop',
            user_message='current request', current_user_source_id='current', recent_raw=[],
            confirmed_snippets=[], now_ts=100, profile_user_id='owner',
            current_actor_relation='owner', request_projection_state={},
            client_context=ClientProtocolContext(effective_mode=mode))
        if worker:
            scope = AgentSessionScope('child', 'Child', 'owner', values['session_id'], 'parent')
            agent = AgentSessionConfig(scope, None, None, SHARED_PROMPT_HEADER,
                identity_prompt='Host identity: Child, not the parent.', project_prompt='PROJECT-ONLY-CONVENTION')
            values['request_projection_state']['_agent_config'] = agent
        values.update(kwargs)
        return ContextRequest(**values)

    def engine(self, *, tools=(), allowlist=None, modes=None, current_message='current request'):
        records = [{'payload': {'role': 'user', 'content': 'channel: qq_private\nactor: owner\nold QQ message'}, 'source_ids': ['old']},
                   {'payload': {'role': 'user', 'content': f'channel: desktop\nactor: owner\n{current_message}'}, 'source_ids': ['current']}]
        manager = _PromptContextMemcoreManager({}, projection_payload={
            'ok': True, 'status': 'ok', 'provider_profile': 'openai_chat', 'messages': records})
        engine = _PromptContextEngine(memcore_manager=manager)
        engine.prompt_builder = PromptBuilder(load_persona_config())
        engine._get_prompt_profile_registry = lambda: PromptProfileRegistry()
        engine.care_feature_status = lambda: {'enabled': False}
        engine._build_current_visual_context = lambda **_: ''
        engine._resolve_capability_selection = lambda **_: CapabilitySelection((), tuple(tools), (),
            schema_tool_names=(), execution_allowlist=allowlist, exposure_modes=dict(modes or {}))
        engine.host_tool_jobs = NS(invoke=lambda: None)
        return engine

    def test_core_order_replaces_old_guidance_and_preserves_role_output(self):
        result = prepare_context(self.engine(), request=self.request())
        system = result['system_prompt']
        self.assertLess(system.index('[IDENTITY & PERSONA]'), system.index('[CURRENT REQUEST]'))
        self.assertLess(system.index('[CURRENT REQUEST]'), system.index('[REPLY]'))
        self.assertLess(system.index('[CURRENT REQUEST / CONTEXT INTERPRETATION]'), system.index('[REPLY]'))
        self.assertNotIn('[REPLY / CONTEXT SOURCES]', system)
        self.assertLess(system.index('[REPLY / CLIENT CONTRACT]'), system.index('[TOOL EXECUTION]'))
        self.assertIn('<line emotion="emotion_id">display text</line>', system)
        self.assertNotIn(TOOL_CONTEXT_STABLE_RULES, system)
        self.assertNotIn('[AUTONOMOUS GOALS & NON-BLOCKING QUESTIONS]', system)
        self.assertNotIn('[TOOL BATCHING]', system)
        self.assertEqual(system.count('Submit all independent tool calls'), 1)
        self.assertNotIn('[TOOL EXECUTION / GOAL MANAGEMENT]', system)
        from companion_v01.prompts.blocks import build_system_prompt
        self.assertNotIn(build_system_prompt('tool_execution_intent'), system)

    def test_worker_identity_project_and_qq_are_selected_by_current_channel(self):
        for mode in (ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT):
            with self.subTest(mode=mode):
                result = prepare_context(self.engine(), request=self.request(mode, worker=True))
                system = result['system_prompt']
                self.assertIn('Host identity: Child', system)
                self.assertNotIn(SHARED_PROMPT_HEADER, system)
                self.assertNotIn('<line emotion=', system)
                self.assertNotIn('tool_call', system)
                self.assertLess(system.index('Host identity: Child'), system.index('[CURRENT REQUEST]'))
                self.assertNotIn('[REPLY / IDENTITY]', system)
                self.assertLess(system.index('[TOOL EXECUTION]'), system.index('PROJECT-ONLY-CONVENTION'))
                self.assertEqual(system.count(QQ_REPLY_GUIDANCE), int(mode == ClientMode.QQ_TEXT))
                self.assertIn('old QQ message', str(result['history_turns']))

    def test_features_follow_executable_selection_not_schema_residency(self):
        names = ('manage_goal', 'manage_question', 'read_task_output', 'cancel_task')
        result = prepare_context(self.engine(tools=names), request=self.request())
        for section in ('GOAL MANAGEMENT', 'NON-BLOCKING QUESTIONS', 'ASYNC TASKS'):
            self.assertEqual(result['system_prompt'].count(f'[TOOL EXECUTION / {section}]'), 1)
        restricted = prepare_context(self.engine(tools=names, allowlist=frozenset({'manage_question'})), request=self.request())
        self.assertNotIn('[TOOL EXECUTION / GOAL MANAGEMENT]', restricted['system_prompt'])
        self.assertNotIn('[TOOL EXECUTION / ASYNC TASKS]', restricted['system_prompt'])
        self.assertIn('[TOOL EXECUTION / NON-BLOCKING QUESTIONS]', restricted['system_prompt'])

    def test_only_workers_with_goal_access_are_told_to_check_missing_goal_state(self):
        for worker, tools, visible in ((True, ('manage_goal',), True),
                                       (True, ('manage_question',), False),
                                       (False, ('manage_goal',), False)):
            with self.subTest(worker=worker, tools=tools):
                system = prepare_context(self.engine(tools=tools), request=self.request(worker=worker))['system_prompt']
                self.assertEqual("call `manage_goal(action='get')` before creating or resuming" in system, visible)

    def test_goal_harness_semantics_preserve_task_default_and_exempt_casual_chat(self):
        system = prepare_context(self.engine(tools=('manage_goal',)), request=self.request())['system_prompt']
        self.assertIn('[TOOL EXECUTION / GOAL MANAGEMENT]', system)
        for phrase in (
            'across turns and context compaction',
            'concrete actionable objective',
            'continue an applicable goal already visible in context; otherwise create one',
            "Keep the goal's progress, status, and next step aligned",
            "Mark the goal complete when the task's outcome has been achieved.",
            'Casual conversation without an actionable objective does not require a goal.',
        ):
            self.assertIn(phrase, system)
        self.assertNotIn('For long-running tasks, use goals', system)

    def test_async_requires_real_managed_runner(self):
        engine = self.engine(tools=('read_task_output', 'cancel_task'))
        engine.host_tool_jobs = None
        result = prepare_context(engine, request=self.request())
        self.assertNotIn('[TOOL EXECUTION / ASYNC TASKS]', result['system_prompt'])

    def test_async_guidance_needs_both_managed_entry_points(self):
        section = '[TOOL EXECUTION / ASYNC TASKS]'
        for tools in (('read_task_output',), ('cancel_task',)):
            result = prepare_context(self.engine(tools=tools), request=self.request())
            self.assertNotIn(section, result['system_prompt'], tools)
        both = prepare_context(self.engine(tools=('read_task_output', 'cancel_task')),
                               request=self.request())
        self.assertIn(section, both['system_prompt'])

    def test_retrieval_guidance_follows_any_single_available_source(self):
        section = '[TOOL EXECUTION / INFORMATION RETRIEVAL]'
        for tools in (('web_search', 'browse_memory', 'browser_page'),
                      ('web_search',), ('browse_memory',), ('browser_page',), ('retrieve_memory',)):
            result = prepare_context(self.engine(tools=tools), request=self.request())
            self.assertEqual(result['system_prompt'].count(section), 1, tools)
        absent = prepare_context(self.engine(tools=('manage_goal',)), request=self.request())
        self.assertNotIn(section, absent['system_prompt'])

    def test_retrieval_guidance_follows_what_the_model_can_see(self):
        # Hidden tools must not drag in guidance about themselves: catalog_only is
        # neither declared nor listed, so the model has nothing to act on.
        section = '[TOOL EXECUTION / INFORMATION RETRIEVAL]'
        hidden = prepare_context(
            self.engine(tools=('web_search', 'browse_memory'),
                        modes={'web_search': 'catalog_only', 'browse_memory': 'catalog_only'}),
            request=self.request())
        self.assertNotIn(section, hidden['system_prompt'])
        # on_demand stays visible through the directory, so its guidance still applies.
        on_demand = prepare_context(
            self.engine(tools=('web_search',), modes={'web_search': 'on_demand'}),
            request=self.request())
        self.assertIn(section, on_demand['system_prompt'])

    def test_visible_tools_stay_inside_the_host_execution_ceiling(self):
        # A narrowed subagent must not inherit guidance from the wider session just
        # because the tool exists elsewhere.
        selection = CapabilitySelection(
            (), ('web_search', 'browse_memory'), (), schema_tool_names=(),
            execution_allowlist=frozenset({'browse_memory'}),
            exposure_modes={'web_search': 'resident', 'browse_memory': 'resident'})
        self.assertEqual(harness.visible_tool_names(selection), frozenset({'browse_memory'}))
        self.assertEqual(harness.visible_tool_names(None), frozenset())

    def test_explicit_empty_requires_is_rejected_not_read_as_unconditional(self):
        # Omitted means unconditional; writing an empty list by mistake must not
        # silently produce the same thing as "no condition at all".
        directory = Path(tempfile.mkdtemp())
        try:
            for name in ('current_request.md', 'reply.md', 'tool_execution.md', 'g.md'):
                (directory / name).write_text('TEXT\n', encoding='utf-8')
            (directory / 'preset.toml').write_text(
                'variant = "v0.2"\n\n[[guidance]]\n'
                'path = "TOOL EXECUTION / EMPTY"\nfile = "g.md"\nrequires = []\n',
                encoding='utf-8')
            with self.assertRaises(ValueError) as caught:
                harness.load_harness_prompt(directory)
            self.assertEqual(str(caught.exception), 'invalid_harness_guidance_condition')
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_guidance_condition_reads_as_all_of_any_of(self):
        # One search tool of either kind, plus memory, plus a browser: the shape the
        # nested list exists for.
        item = harness.Guidance(
            'TOOL EXECUTION / COMPOSITE', 'TEXT',
            requires=(('web_search', 'anysearch'), ('browse_memory',), ('browser_page',)))
        for tools, expected in (
                (('web_search', 'browse_memory', 'browser_page'), True),
                (('anysearch', 'browse_memory', 'browser_page'), True),
                (('browse_memory', 'browser_page'), False),
                (('web_search', 'browser_page'), False),
                (('web_search', 'browse_memory'), False),
                ((), False)):
            self.assertIs(item.applies(tools=frozenset(tools), mode='desktop', async_available=False),
                          expected, tools)

    def test_agent_collaboration_follows_callable_capability_for_roles_and_workers(self):
        from companion_v01.agent.subagents.preferences import PARENT_MESSAGE_GUIDANCE
        guidance = (self.directory / 'agents.md').read_text(encoding='utf-8').strip()
        # The fixture publishes no native schemas: callable but tucked-away tools still apply.
        for worker in (False, True):
            for mode in (ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT):
                for tools, allowlist, expected in (
                    ((), None, False),
                    (('agent_message',), None, True),
                    (('agent_message', 'spawn_subagent', 'manage_subagents'), None, True),
                    (('agent_message', 'spawn_subagent'), frozenset({'spawn_subagent'}), False),
                ):
                    with self.subTest(worker=worker, mode=mode, tools=tools, allowlist=allowlist):
                        result = prepare_context(self.engine(tools=tools, allowlist=allowlist),
                                                 request=self.request(mode, worker=worker))
                        system = result['system_prompt']
                        self.assertEqual(system.count('[TOOL EXECUTION / AGENT COLLABORATION]'), int(expected))
                        self.assertEqual(system.count(guidance), int(expected))
                        self.assertNotIn(PARENT_MESSAGE_GUIDANCE, system)
                        self.assertNotIn('[TOOL EXECUTION / AGENT COMMUNICATION]', system)
                        if expected:
                            self.assertLess(system.index('[TOOL EXECUTION]'), system.index(guidance))

    def test_same_collaboration_guidance_leaves_assignment_role_in_current_context(self):
        prompts = []
        for message in ('The human is speaking directly in this working session: explain your findings here.',
                        'Coordinate the investigation and combine findings.',
                        'Agent A assigned you the parser investigation. Report findings to Agent A.',
                        'The parent character assigned you the parser investigation. Report findings to it.'):
            result = prepare_context(self.engine(tools=('agent_message', 'spawn_subagent'), current_message=message),
                                     request=self.request(worker=True, user_message=message))
            prompts.append(result['system_prompt'])
            self.assertIn(message, result['user_prompt'])
            self.assertIn('When a human speaks to you directly in a working session, answer them in that session.',
                          result['system_prompt'])
            self.assertIn('prefer other working agents; involve the parent character only when it is the task requester, '
                          'the human asks for its involvement, or its participation is needed.', result['system_prompt'])
            self.assertIn('to its actual requester through `agent_message`, not automatically to the parent character.',
                          result['system_prompt'])
        self.assertTrue(all(prompt == prompts[0] for prompt in prompts[1:]))

    def test_collaboration_text_is_frozen_in_turn_and_new_turn_reads_edit(self):
        engine = self.engine(tools=('agent_message',))
        request = self.request(worker=True)
        first = prepare_context(engine, request=request)['system_prompt']
        path = self.directory / 'agents.md'
        path.write_text(path.read_text(encoding='utf-8') + '\n\nEDITED-COLLABORATION\n', encoding='utf-8')
        self.assertEqual(prepare_context(engine, request=request)['system_prompt'], first)
        updated = prepare_context(engine, request=self.request(worker=True))['system_prompt']
        self.assertNotIn('EDITED-COLLABORATION', first)
        self.assertIn('EDITED-COLLABORATION', updated)

    def test_no_action_permission_does_not_inject_function_guidance(self):
        result = prepare_context(self.engine(tools=('manage_goal', 'manage_question', 'agent_message')),
                                 request=self.request(allow_tool_call=False))
        self.assertNotIn('[TOOL EXECUTION / GOAL MANAGEMENT]', result['system_prompt'])
        self.assertNotIn('[TOOL EXECUTION / NON-BLOCKING QUESTIONS]', result['system_prompt'])
        self.assertNotIn('[TOOL EXECUTION / AGENT COLLABORATION]', result['system_prompt'])

    def test_legacy_selection_is_preserved_in_same_turn_and_new_turn_reads_edit(self):
        self.preset.write_text('variant = "legacy"\n', encoding='utf-8')
        state = {}
        self.assertIsNone(harness.request_harness_prompt(state))
        self.preset.write_text('variant = "v0.2"\n', encoding='utf-8')
        self.assertIsNone(harness.request_harness_prompt(state))
        self.assertIsNotNone(harness.request_harness_prompt({}))

    def test_same_turn_retains_text_after_file_edits_and_reentry_updates(self):
        request = self.request()
        engine = self.engine()
        first = prepare_context(engine, request=request)
        path = self.directory / 'reply.md'
        path.write_text(path.read_text(encoding='utf-8') + '\n\nEDITED-REPLY-TEXT\n', encoding='utf-8')
        second = prepare_context(engine, request=request)
        self.assertEqual(first['system_prompt'], second['system_prompt'])
        third = prepare_context(engine, request=self.request())
        self.assertIn('EDITED-REPLY-TEXT', third['system_prompt'])
        self.assertNotIn('EDITED-REPLY-TEXT', first['system_prompt'])

    def test_unknown_variant_missing_text_and_path_escape_fail_explicitly(self):
        for content, error in [('variant = "unknown"\n', 'unknown_harness_prompt_variant'),
            ('variant = "v0.2"\n[[guidance]]\npath="REPLY / X"\nfile="../outside.md"\n', 'harness_prompt_path_outside_preset')]:
            with self.subTest(content=content):
                self.preset.write_text(content, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, error):
                    harness.load_harness_prompt()
        self.preset.write_text('variant = "v0.2"\n', encoding='utf-8')
        (self.directory / 'reply.md').write_text('', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'empty_harness_prompt_text'):
            harness.load_harness_prompt()

    def test_channel_extension_order_and_deduplication(self):
        prompt = harness.load_harness_prompt()
        custom = harness.Guidance('REPLY / QQ CUSTOM', 'QQ-ONLY', modes=('qq_text',))
        prompt = replace(prompt, guidance=(*prompt.guidance, custom))
        for mode in ('desktop_pet', 'qq_text'):
            rendered = prompt.render(tools=frozenset(), mode=mode, async_available=False,
                reply=(harness.Guidance('REPLY / STYLE', 'STYLE'), harness.Guidance('REPLY / STYLE', 'STYLE')))
            self.assertEqual(rendered.count('QQ-ONLY'), int(mode == 'qq_text'))
            self.assertEqual(rendered.count('[REPLY / STYLE]'), 1)
            self.assertLess(rendered.index('[REPLY / STYLE]'), rendered.index('[TOOL EXECUTION]'))

    def test_history_materials_and_current_input_remain_equal_to_legacy(self):
        request = self.request()
        engine = self.engine()
        experiment = prepare_context(engine, request=request)
        self.preset.write_text('variant = "legacy"\n', encoding='utf-8')
        legacy = prepare_context(engine, request=self.request())
        for key in ('user_prompt', 'ephemeral_turns', 'post_user_turns', 'native_tools'):
            self.assertEqual(experiment[key], legacy[key], key)
        # Only the former persona-expression wrapper moves; raw source records are unchanged.
        self.assertEqual(experiment['history_turns'][0], legacy['history_turns'][0])
        self.assertEqual(experiment['history_turns'][2:], legacy['history_turns'][2:])

    def test_role_persona_is_independent_and_current_state_is_not_duplicated(self):
        from charpack_core.character_resources import DesktopPetCharacterResourceService
        characters = self.directory.parent / 'characters'
        pack = characters / 'role'
        pack.mkdir(parents=True)
        (pack / 'character.json').write_text(json.dumps({
            'identity': {'id': 'role', 'name': 'CURRENT-ROLE-STATE'}}), encoding='utf-8')
        (pack / 'persona.md').write_text('FIXED-ROLE-PERSONA', encoding='utf-8')
        service = DesktopPetCharacterResourceService(characters_dir=characters)
        engine = self.engine()
        engine._build_desktop_pet_character_pack_prompt_context = service.build_persona_prompt_context
        result = prepare_context(engine, request=self.request(character_pack_id='role'))
        system = result['system_prompt']
        self.assertLess(system.index('FIXED-ROLE-PERSONA'), system.index('[CURRENT REQUEST]'))
        self.assertNotIn('CURRENT-ROLE-STATE', system)
        history = str(result['history_turns'])
        self.assertIn('CURRENT-ROLE-STATE', history)
        self.assertNotIn('FIXED-ROLE-PERSONA', history)
        self.assertEqual(system.count('FIXED-ROLE-PERSONA'), 1)

    def test_without_visible_cards_no_fixed_readback_workflow_and_keeps_stable_contribution(self):
        from companion_v01.prompts.context.composition import (
            COMPACT_ARGUMENT_READBACK_STABLE_HINT, COMPACT_READBACK_STABLE_HINT,
        )
        result = prepare_context(self.engine(), request=self.request(
            stable_system_context='PLUGIN-STABLE-CONTENT'))
        self.assertNotIn(COMPACT_ARGUMENT_READBACK_STABLE_HINT, str(result))
        self.assertNotIn(COMPACT_READBACK_STABLE_HINT, str(result))
        self.assertNotIn('[TOOL EXECUTION / RUNTIME GUIDANCE]', result['system_prompt'])
        self.assertIn('PLUGIN-STABLE-CONTENT', result['system_extra_blocks'])

    def test_provider_encoding_keeps_experiment_and_native_schema_separate(self):
        from companion_v01.model_runtime.runtime import LLMRuntime
        from companion_v01.model_runtime.contracts import ModelBundle
        from companion_v01.configuration.runtime import BotSettingsView
        runtime = object.__new__(LLMRuntime)
        runtime.settings = BotSettingsView()
        runtime._config_module = config
        bundle = ModelBundle(NS(_akane_protocol='openai', base_url='http://127.0.0.1:1'), 'isolated')
        result = prepare_context(self.engine(), request=self.request(worker=True))
        tool = {'type': 'function', 'function': {'name': 'probe', 'description': 'probe', 'parameters': {'type': 'object', 'properties': {}}}}
        kwargs = runtime._build_completion_kwargs(bundle=bundle, system_prompt=result['system_prompt'],
            user_prompt=result['user_prompt'], temperature=0, system_extra_blocks=result['system_extra_blocks'],
            history_turns=result['history_turns'], ephemeral_turns=result['ephemeral_turns'], native_tools=[tool],
            validate_budget=False, observe_request=False)
        self.assertIn('[CURRENT REQUEST]', kwargs['messages'][0]['content'])
        self.assertNotIn(SHARED_PROMPT_HEADER, kwargs['messages'][0]['content'])
        self.assertEqual(kwargs['tools'], [tool])
        self.assertTrue(any('old QQ message' in str(message['content']) for message in kwargs['messages']))

    def test_scene_contract_appended_to_registered_profile_is_preserved(self):
        from companion_v01.scene.presentation.model_contract import SCENE_INSTRUCTIONS
        client = ClientProtocolContext(effective_mode=ClientMode.DESKTOP_PET,
            capabilities=('scene_presentation_v1',))
        result = prepare_context(self.engine(), request=self.request(client_context=client))
        self.assertIn(SCENE_INSTRUCTIONS, result['system_prompt'])
        self.assertEqual(result['system_prompt'].count(SCENE_INSTRUCTIONS), 1)

    def test_final_client_contracts_do_not_advertise_body_tool_call(self):
        from charpack_core.character_resources import DesktopPetCharacterResourceService
        characters = self.directory.parent / 'characters'
        pack = characters / 'role'
        pack.mkdir(parents=True)
        (pack / 'character.json').write_text(json.dumps({
            'voice': {'provider': 'irodori'},
            'speech_output': {'enabled': True, 'language': '日语'}}), encoding='utf-8')
        preset = self.preset.read_text(encoding='utf-8')
        for variant in ('legacy', 'v0.2'):
            self.preset.write_text(preset.replace('variant = "v0.2"', f'variant = "{variant}"'),
                                   encoding='utf-8')
            for mode in (ClientMode.DESKTOP_PET, ClientMode.QQ_TEXT):
                for protocol, capabilities, voice_output in (
                        ('text', (), False),
                        ('speech', ('speech_units_v1',), True),
                        ('scene_presentation', ('scene_presentation_v1',), False)):
                    with self.subTest(variant=variant, mode=mode, protocol=protocol):
                        engine = self.engine()
                        engine.desktop_pet_character_resources = DesktopPetCharacterResourceService(
                            characters_dir=characters)
                        client = ClientProtocolContext(effective_mode=mode, capabilities=capabilities,
                            voice_output=voice_output)
                        request = self.request(mode, client_context=client, character_pack_id='role')
                        result = prepare_context(engine, request=request)
                        system = result['system_prompt']
                        tail = '\n'.join(str(turn.get('content', '')) for turn in result['ephemeral_turns'])
                        self.assertEqual(request.request_projection_state[OUTPUT_PROTOCOL_MODE_KEY], protocol)
                        self.assertNotIn('tool_call', system)
                        self.assertNotIn('tool_call', tail)
                        self.assertIn('<line emotion="emotion_id">display text</line>', system)
                        self.assertNotIn('state_request', system)
                        if protocol == 'text':
                            self.assertNotIn('[输出协议切换｜', tail)
                        elif protocol == 'speech':
                            self.assertIn('语音双文本模式', tail)
                            self.assertIn('</say></line>', tail)
                        else:
                            self.assertIn('沉浸场景节拍模式', tail)
                            self.assertIn('motion="nod" advance="click"', system)
                            self.assertIn('memory_metadata', system)
                            self.assertIn('工具调用使用既有工具通道', system)

    def test_qq_role_uses_verified_relation_and_not_mixed_history_channel(self):
        owner = prepare_context(self.engine(), request=self.request(ClientMode.QQ_TEXT,
            session_id='qq_pri_1', current_actor_relation='owner'))
        other = prepare_context(self.engine(), request=self.request(ClientMode.QQ_TEXT,
            session_id='qq_pri_2', current_actor_relation='participant'))
        from companion_v01.prompts.blocks import build_system_prompt
        self.assertNotIn(build_system_prompt('qq_non_owner_private_relation'), owner['system_prompt'])
        self.assertNotIn(build_system_prompt('qq_group_context'), owner['system_prompt'])
        self.assertIn(build_system_prompt('qq_non_owner_private_relation'), other['system_prompt'])
        for result in (owner, other):
            self.assertNotIn(build_system_prompt('tool_execution_intent'), result['system_prompt'])

    def test_explicit_worker_prompt_without_separate_identity_is_not_dropped(self):
        request = self.request(worker=True)
        request.request_projection_state['_agent_config'] = replace(request.agent_config,
            identity_prompt=None, system_prompt='EXPLICIT-CUSTOM-IDENTITY')
        result = prepare_context(self.engine(), request=request)
        self.assertIn('EXPLICIT-CUSTOM-IDENTITY', result['system_prompt'])


if __name__ == '__main__':
    unittest.main()
