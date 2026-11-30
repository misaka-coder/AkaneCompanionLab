"""Real temporary MCP catalog: persistence must not oscillate public contracts."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

from companion_v01.capabilities.configuration.approval import save_capability_approval_mode
from companion_v01.mcp.management import McpManagementService
from companion_v01.mcp.runtime import McpHostManager
from companion_v01.tools.execution.dispatch import execute_tool_invocation
from companion_v01.tools.exposure.projection import catalog_state, route_invocation
from companion_v01.tools.exposure.resolution import resolve_capability_selection
from companion_v01.tools.protocol.parsing import normalize_tool_invocation
from tests.test_tool_exposure_mcp import SERVER


class McpCatalogNoiseTests(unittest.TestCase):
    def test_long_description_stays_confirmed_across_refresh_call_and_saved_projection(self):
        self._check_description_stays_confirmed(
            'Use this controlled tool for amount conversion.\n\n'
            + 'Detailed public guidance. ' * 30
            + '\nFinal requirement: preserve the amount unit.')

    def test_whitespace_at_truncation_boundary_stays_confirmed_after_config_reload(self):
        self._check_description_stays_confirmed('A' * 239 + ' ' + 'Complete public contract after the boundary.')

    def _check_description_stays_confirmed(self, description):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            server, state, log = root / 'server.py', root / 'state.json', root / 'calls.jsonl'
            server.write_text(SERVER.replace('"Amount unit: " + state["unit"]', 'state["description"]'), encoding='utf-8')
            state.write_text(json.dumps({'unit': 'yuan', 'description': description}), encoding='utf-8')
            manager = McpHostManager(timeout_seconds=8)
            try:
                service = McpManagementService(base_dir=root, manager=manager)
                result = service.configure(profile_user_id='alice', server_id='demo', payload={
                    'enabled': True, 'transport': 'stdio', 'command': sys.executable,
                    'args': [str(server), str(state), str(log)]})
                self.assertTrue(result['ok'], result)
                for name in ('mcp.family', 'mcp.demo.resident'):
                    self.assertTrue(save_capability_approval_mode(base_dir=root, profile_user_id='alice',
                        capability_id=name, mode='trusted_auto_allow')['ok'])
                engine = SimpleNamespace(tool_handlers={}, capability_config_base_dir=root, mcp_host_manager=manager)
                engine._resolve_tool_handlers = lambda capability_selection=None, **_: dict(capability_selection.resolved_handlers)
                def select(refresh=False):
                    return resolve_capability_selection(engine, profile_user_id='alice', session_id='s', refresh_mcp_tools=refresh)
                fingerprints = []
                for _ in range(5):
                    chosen = select()
                    call, chosen = route_invocation({'type': 'capability_invoke', 'capability_id': 'mcp.demo.resident',
                        'arguments': {'amount': 10}}, chosen)
                    invocation = normalize_tool_invocation(engine, call, profile_user_id='alice', session_id='s', capability_selection=chosen)
                    executed = execute_tool_invocation(engine, invocation=invocation, profile_user_id='alice', session_id='s', visual_payload={}, now_ts=1)[0]
                    self.assertFalse(executed.capability_result.is_error, executed.followup_context)
                    after = select()
                    fingerprints.append(catalog_state(after)['tools']['mcp.demo.resident']['fingerprint'])
                    self.assertEqual(after.capability_catalog.snapshot('mcp.demo.resident')['spec']['description'], description)
                initial = fingerprints[0]
                self.assertEqual(fingerprints, [initial] * len(fingerprints))
                # Genuine semantics still invalidate the public fingerprint, including suffix-only edits.
                state.write_text(json.dumps({'unit': 'yuan', 'description': description + '\nChanged requirement.'}), encoding='utf-8')
                changed = select(True)
                self.assertNotEqual(catalog_state(changed)['tools']['mcp.demo.resident']['fingerprint'], initial)
            finally:
                self.assertTrue(manager.close())
