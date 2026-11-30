"""Structured browser values, immutable paging and real host/V8 composition."""
import dataclasses
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from capcore import validate_tool_spec_result
from companion_v01.browser.managed.models import BrowserPageResult
from companion_v01.browser.personal.backend import PersonalBrowserBackend
from companion_v01.tools.definitions.browser import BROWSER_PAGE_TOOL_SPEC
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler
from companion_v01.tools.orchestration.host import OrchestrationHostExecutor
from tests.test_browser_page_paged_snapshots import FakePagedRunner, _context
from tests.test_orchestration_host import _build_real_engine, _desktop_client, _dispatch_model_call


class EvidenceRunner(FakePagedRunner):
    def run(self, **kwargs):
        result = super().run(**kwargs)
        self._cache[result.snapshot_id]['observation_id'] = 'observed-1'
        self._cache[result.snapshot_id]['observation_state'] = 'partial'
        return dataclasses.replace(result, observation_id='observed-1', observation_state='partial')


def program_outcome(result):
    return OrchestrationHostExecutor._normalize_dispatch_outcome(result, None, spec=BROWSER_PAGE_TOOL_SPEC)


class BrowserProgramResultTests(unittest.TestCase):
    def test_isolated_real_browser_capture_retains_observation_and_candidates(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        from companion_v01.browser.managed.runner import ManagedBrowserPageRunner
        runner = ManagedBrowserPageRunner(headless=True, timeout_ms=4000, allow_private_network_urls=True)
        self.addCleanup(runner.shutdown)
        if not runner.is_available():
            self.skipTest('Playwright browser unavailable')
        html = '<a href="https://example.com/reference">Reference</a><main>' + ''.join(
            f'<p>row {i} 中文正文 ' + '字' * 25 + '</p>' for i in range(1800)) + '</main>'
        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type','text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(html.encode('utf-8'))
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1',0),Page)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join,3)
        self.addCleanup(server.shutdown)
        handler = BrowserPageToolHandler(browser_runner=runner,allow_private_network_urls=True)
        loaded = handler.execute(call={'type':'browser_page','action':'navigate',
            'url':f'http://127.0.0.1:{server.server_port}/','observation_mode':'text'},context=_context())
        self.assertFalse(loaded.capability_result.is_error, loaded.followup_context)
        candidates = handler.execute(call={'type':'browser_page','action':'elements','observation_mode':'text'},context=_context())
        self.assertFalse(candidates.capability_result.is_error, candidates.followup_context)
        self.assertTrue(candidates.capability_result.value['candidates'])
        self.assertNotIn('target_binding', json.dumps(candidates.capability_result.value['candidates']))
        self.assertNotIn('source_index', json.dumps(candidates.capability_result.value['candidates']))
        first = handler.execute(call={'type':'browser_page','action':'read_text','scope_selector':'main','observation_mode':'text'}, context=_context())
        self.assertFalse(first.capability_result.is_error, first.followup_context)
        data = first.capability_result.value
        capture, observation = data['snapshot_id'], data['observation_id']
        self.assertTrue(observation)
        self.assertFalse(data['complete'])
        parts = [data['text']]
        while not data['complete']:
            data = handler.execute(call=data['continuation'],context=_context()).capability_result.value
            self.assertEqual(data['observation_id'], observation)
            self.assertEqual(data['snapshot_id'], capture)
            parts.append(data['text'])
        self.assertEqual(''.join(parts), runner.read_snapshot(capture)['text'])

    def test_frozen_pages_are_clean_lossless_and_do_not_repeat_scroll(self):
        text = ''.join(f'{i}: 中文正文 ' + '字' * 30 + '\n' for i in range(3500))
        runner = EvidenceRunner(text)
        handler = BrowserPageToolHandler(browser_runner=runner)
        first = handler.execute(call={'type':'browser_page', 'action':'scroll', 'scroll_delta':800}, context=_context())
        data = first.capability_result.value
        capture, observation = data['snapshot_id'], data['observation_id']
        parts = [data['text']]
        while not data['complete']:
            self.assertTrue(validate_tool_spec_result(BROWSER_PAGE_TOOL_SPEC, data).ok)
            result = handler.execute(call=data['continuation'], context=_context())
            data = result.capability_result.value
            parts.append(data['text'])
            self.assertEqual(data['snapshot_id'], capture)
            self.assertEqual(data['observation_id'], observation)
            self.assertEqual(data['observation_state'], 'partial')
        self.assertEqual(''.join(parts), text)
        self.assertEqual(len(runner.run_calls), 1)
        self.assertEqual(runner.run_calls[0]['action'], 'scroll')
        self.assertNotIn('【Akane', ''.join(parts))
        rejected = handler.execute(call=first.capability_result.value['continuation'], context=_context(session_id='other'))
        self.assertTrue(rejected.capability_result.is_error)
        self.assertEqual(rejected.capability_result.reason, 'cursor_invalid')

    def test_documented_program_stops_on_repeated_cursor_or_page_budget(self):
        import asyncio
        from companion_v01.tools.orchestration.runtime import execute
        reference = (Path(__file__).parents[1] / 'skills/browser-automation/references/orchestration.md').read_text(encoding='utf-8')
        template = reference.split('```js\n',1)[1].split('```',1)[0].replace('FIRST_ARGS', "{action:'snapshot'}")
        for limit, expected in [(30,'missing_or_repeated_cursor'),(1,'page_budget')]:
            body = template.replace('const maxPages = 30,','const maxPages = '+str(limit)+',')
            code = "const run=async(tools)=>{"+body+"}; return await run({call:async()=>({kind:'ok',data:{backend:'managed',snapshot_id:'same',text:'a',complete:false,continuation:{action:'snapshot',cursor:'same-cursor'}}})});"
            result = asyncio.run(execute(code))
            self.assertTrue(result.ok,result.error)
            self.assertFalse(result.value['complete'])
            self.assertEqual(result.value['reason'],expected)

    def test_capabilities_and_unknown_or_post_action_failure_keep_separate_facts(self):
        handler = BrowserPageToolHandler(browser_runner=SimpleNamespace())
        for backend in ('managed', 'personal_chrome'):
            result = handler.execute(call={'action':'capabilities', 'session_source':backend}, context=_context())
            outcome = program_outcome(result)
            self.assertEqual(outcome.status, 'succeeded', outcome)
            self.assertEqual(outcome.data['backend'], backend)
            self.assertIn('capabilities', outcome.data)
        for action_state in ('unknown', 'executed'):
            result = handler._failure(BrowserPageResult(ok=False, status='stale_target', action='click',
                action_state=action_state, observation_state='failed', reason='observation_lost',
                step_results=({'action':'click', 'action_state':action_state},)))
            outcome = program_outcome(result)
            self.assertEqual(outcome.status, 'execution_unknown' if action_state == 'unknown' else 'failed')
            self.assertEqual(outcome.data['action_state'], action_state)
            self.assertEqual(outcome.data['step_results'][0]['action_state'], action_state)
            self.assertEqual(outcome.data['next_action'], 'current')

    def test_personal_rows_and_exact_continuation_are_not_display_text(self):
        call = {'browser_session_id':'session', 'device_epoch':'epoch'}
        source = {'ok':True, 'view':'elements', 'complete':False, 'next_cursor':'cursor',
                  'elements':[{'ref':'1_1', 'name':'Read', 'value':None}], 'authorization':{'secret':'private'}}
        result = PersonalBrowserBackend._result(source, call=call, status='succeeded')
        outcome = program_outcome(result)
        self.assertEqual(outcome.status, 'succeeded', outcome)
        self.assertIsNone(outcome.data['elements'][0]['value'])
        self.assertNotIn('authorization', outcome.data)
        self.assertEqual(outcome.data['continuation'], {'type':'browser_page', 'session_source':'personal_chrome',
            'action':'elements', 'browser_session_id':'session', 'device_epoch':'epoch', 'cursor':'cursor'})
        source['elements'][0]['name'] = 'mutated'
        self.assertEqual(outcome.data['elements'][0]['name'], 'Read')
        for status in ('execution_unknown', 'unavailable_before_dispatch', 'succeeded'):
            failed = PersonalBrowserBackend._result({'ok':False, 'reason':'unconfirmed',
                'action_state':'unknown', 'observation_state':'failed'}, status=status)
            self.assertTrue(failed.capability_result.is_error)
            self.assertEqual(program_outcome(failed).status, 'failed' if status == 'succeeded' else status)

    def test_real_host_v8_collects_capture_and_returns_filtered_rows(self):
        text = ''.join(f'{i} '+('wanted' if i % 200 == 0 else 'other')+' 中文' * 10+'\n' for i in range(2500))
        runner = EvidenceRunner(text)
        reference = (Path(__file__).parents[1] / 'skills/browser-automation/references/orchestration.md').read_text(encoding='utf-8')
        code = reference.split('```js\n',1)[1].split('```',1)[0].replace('FIRST_ARGS', "{action:'snapshot'}")
        # Exercise the documented control flow unchanged, then filter its business value.
        code = 'const collected = await (async()=>{'+code+'})();\n' + """
if (!collected.ok) return collected;
return {complete:collected.complete,pages:collected.pages.length,
        lines:collected.pages.flatMap(p=>p.text.split('\\n')).filter(s=>s.includes('wanted'))};
"""
        with tempfile.TemporaryDirectory() as tmp, patch('config.DATA_DIR', tmp):
            engine = _build_real_engine(tmp)
            engine.tool_handlers['browser_page'].browser_runner = runner
            try:
                result, _ = _dispatch_model_call(engine, {'type':'capability_invoke', 'capability_id':'capability_exec',
                    'arguments':{'code':code, 'timeout_seconds':40}}, profile_user_id='alice',session_id='browser-pages',
                    now_ts=1712400000,client_context=_desktop_client())
                cap = result.capability_result
                payload = cap.value if cap.has_value else cap.content
                self.assertEqual(payload['status'], 'completed', payload)
                value = payload['value']
                self.assertTrue(value['complete'], value)
                self.assertGreater(value['pages'], 1)
                self.assertEqual(value['lines'], [line for line in text.splitlines() if 'wanted' in line])
                self.assertEqual(len(runner.run_calls), 1)
            finally:
                engine.close()
