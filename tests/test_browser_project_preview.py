"""Managed browser project preview: real navigation, scoped resources and rejected calls."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.browser.managed.runner import ManagedBrowserPageRunner
from companion_v01.project_workspaces.service import ProjectWorkspaceService
from companion_v01.store import MemoryStore
from companion_v01.tools.contracts import TaskExecutionScope
from companion_v01.tools.handlers.project_location import project_scope
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler
from companion_v01.tools.handlers.web_browser_runtime.project_preview import prepare_preview
from tests.test_browser_page_paged_snapshots import _context
from tests.test_orchestration_host import _build_real_engine, _desktop_client, _dispatch_model_call


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.service = ProjectWorkspaceService(store=MemoryStore(self.base / 'store'),
                                               execution_workspace_root=self.base / 'exec')
        self.ctx = _context()
        self.scope = project_scope(self.service, self.ctx)
        self.site = self.base / 'site'
        self.site.mkdir()
        self.entry = self.site / 'index.html'
        self.entry.write_text('<p>Home</p>', encoding='utf8')
        self.handler = BrowserPageToolHandler(browser_runner=object(), project_workspace_service=self.service)

    def bind(self):
        return self.service.bind_existing(scope=self.scope, host_directory=self.site)

    def test_input_is_managed_navigate_only(self):
        base = {'type':'browser_page', 'action':'navigate', 'project_path':'index.html'}
        self.assertEqual(self.handler.normalize_call(base)['project_path'], 'index.html')
        for extra in ({'project_path':'C:/site/index.html'}, {'project_path':'../x.html'},
                      {'project_path':'priv:ate.html'}, {'project_path':'.hidden/index.html'},
                      {'project_path':'CON.html'}, {'project_path':'app.js'}, {'open_for_user':True},
                      {'session_source':'personal_chrome'}, {'action':'snapshot'}, {'cursor':'foo'},
                      {'url':'https://example.com'}):
            with self.subTest(extra=extra):
                self.assertIsNone(self.handler.normalize_call({**base, **extra}))
        self.assertIsNone(self.handler.normalize_call({**base, 'url':self.entry.as_uri()}))
        self.assertIsNone(self.handler.normalize_call({k:v for k,v in {**base, 'url':self.entry.as_uri()}.items() if k != 'project_path'}))

    def test_project_and_stale_selection_failure(self):
        call = {'type':'browser_page', 'action':'navigate', 'project_path':'index.html'}
        unselected = self.handler.execute(call=call, context=self.ctx)
        self.assertTrue(unselected.capability_result.is_error)
        self.assertEqual(unselected.stream_events[0]['reason'], 'workspace_not_selected')
        self.bind()
        missing = self.handler.execute(call={**call, 'project_path':'missing.html'}, context=self.ctx)
        self.assertEqual(missing.stream_events[0]['reason'], 'source_missing')
        self.assertEqual(missing.stream_events[0]['action_state'], 'not_started')
        preview = prepare_preview(self.service, self.ctx, 'index.html')
        self.service.create(scope=self.scope, display_name='Other')
        self.assertEqual(self.serve(preview, '/index.html')['status'], 404)
        frozen = replace(self.ctx, execution_scope=TaskExecutionScope(str(self.site)))
        self.assertIn(b'Home', self.serve(prepare_preview(self.service, frozen, 'index.html'), '/index.html')['body'])
        with self.assertRaisesRegex(ValueError, 'workspace_not_selected'):
            prepare_preview(self.service, replace(self.ctx, execution_scope=TaskExecutionScope(str(self.base))), 'index.html')

    @staticmethod
    def serve(preview, path, *, method='GET'):
        response = {}
        route = SimpleNamespace(fulfill=lambda **kwargs: response.update(kwargs),
            request=SimpleNamespace(url=preview.url.rsplit('/', 1)[0]+path, method=method))
        preview.serve(route)
        return response

    def test_read_only_static_files_no_hidden_or_encoded_traversal(self):
        self.bind()
        preview = prepare_preview(self.service, self.ctx, 'index.html')
        (self.site / '.private.js').write_text('private')
        (self.site / 'private.py').write_text('private')
        for path in ('/%2Eprivate.js', '/private.py', '/%2e%2e%2findex.html', '/%5c%5cshare/index.html', '/folder/CON.js'):
            self.assertEqual(self.serve(preview, path)['status'], 404, path)
        self.assertEqual(self.serve(preview, '/index.html', method='POST')['status'], 404)
        self.assertEqual(self.serve(preview, '/index.html')['body'], b'<p>Home</p>')

    def test_linked_asset_outside_project_is_not_served(self):
        self.bind()
        outside = self.base / 'outside'
        outside.mkdir()
        (outside / 'code.js').write_text('outside')
        link = self.site / 'linked'
        if os.name == 'nt':
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(outside)], capture_output=True, check=True)
        else:
            link.symlink_to(outside, target_is_directory=True)
        preview = prepare_preview(self.service, self.ctx, 'index.html')
        self.assertEqual(self.serve(preview, '/linked/code.js')['status'], 404)

    def test_real_host_dispatch_and_headless_assets(self):
        js = self.site / 'app.mjs'
        js.write_text("document.querySelector('output').textContent = 'loaded-' + getComputedStyle(document.body).color", encoding='utf8')
        (self.site / 'style.css').write_text('body {color: rgb(1, 2, 3)}')
        (self.site / 'worker.js').write_text("postMessage('worker-ready')")
        (self.site / 'frame.html').write_text('<p>frame-ready</p>')
        (self.site / 'code.wasm').write_bytes(bytes.fromhex('0061736d01000000'))
        (self.site / '页面').mkdir()
        (self.site / '页面' / 'start.html').write_text('<meta charset=utf-8><link rel=stylesheet href="../style.css">'
             '<output>pending</output><script type=module src="../app.mjs"></script>'
             '<iframe src="../frame.html"></iframe>'
             '<script>new Worker("../worker.js").onmessage = e => document.body.dataset.worker = e.data;'
             'WebAssembly.instantiateStreaming(fetch("../code.wasm")).then(() => document.body.dataset.wasm = "ready");</script>', encoding='utf8')
        # Optional local acceptance against a real, read-only project. Even its
        # selection is stored in the temporary engine, not the running host.
        real = os.environ.get('AKANE_PREVIEW_TEST_SITE')
        root, entry = (Path(real), 'index.html') if real else (self.site, '页面/start.html')
        with patch('config.DATA_DIR', self.base / 'data'):
            engine = _build_real_engine(str(self.base / 'host'))
            self.addCleanup(engine.close)
            handler = engine.tool_handlers['browser_page']
            service = handler.project_workspace_service
            self.assertIsNotNone(service)
            service.bind_existing(scope=project_scope(service, self.ctx), host_directory=root)
            runner = ManagedBrowserPageRunner(headless=True, timeout_ms=6000, allow_private_network_urls=False)
            self.addCleanup(runner.shutdown)
            if not runner.is_available():
                self.skipTest('Playwright unavailable')
            handler.browser_runner = runner
            result, _ = _dispatch_model_call(engine, {'type':'capability_invoke', 'capability_id':'browser_page',
                'arguments':{'action':'navigate','project_path':entry}}, profile_user_id=self.ctx.profile_user_id,
                session_id=self.ctx.session_id, now_ts=self.ctx.now_ts, client_context=_desktop_client())
            cap = result.capability_result
            self.assertIsNotNone(cap, result.followup_context)
            self.assertFalse(cap.is_error, result.followup_context)
            data = cap.value
            self.assertEqual(data['action_state'], 'executed', data)
            self.assertEqual(data['observation_state'], 'complete', data)
            self.assertIn('.akane-preview.invalid/', data['url'])
            self.assertTrue(data['observation_id'])
            if real:
                print('Local preview:', data['title'], 'visual_status=', data.get('visual_status'), 'observation=', data['observation_state'])
            else:
                self.assertIn('loaded-rgb(1, 2, 3)', data['text'])
                def evidence():
                    page = runner._page
                    page.wait_for_selector('body[data-worker="worker-ready"][data-wasm="ready"]', timeout=4000)
                    self.assertEqual(page.frame_locator('iframe').locator('p').inner_text(), 'frame-ready')
                    self.assertFalse(page.evaluate('"serviceWorker" in navigator'))
                runner._submit(evidence)
                fresh = handler.execute(call={'action':'navigate', 'project_path':'index.html'}, context=self.ctx)
                self.assertFalse(fresh.capability_result.is_error, fresh.followup_context)
                self.assertNotEqual(fresh.capability_result.value['url'].split('/')[2], data['url'].split('/')[2])
                self.assertIn('Home', fresh.capability_result.value['text'])
