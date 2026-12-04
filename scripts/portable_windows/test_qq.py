"""Isolated Windows portable QQ launch/CLI contract. No QQ or backend service is contacted."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from scripts.portable_windows import portable


@unittest.skipUnless(os.name == 'nt', 'Windows portable package uses DPAPI/current-user and OS file locks')
class QqProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / '便携包 空格'
        self.data = self.root / 'user-data'
        (self.data / 'characters/akane_v1').mkdir(parents=True)
        self.port = 19876
        self.env = {}
        self.launch()
        self.ident = (self.data / 'instance-id').read_text()
        self.profile = portable.qq.Profile(self.data, self.ident, self.port)
        self.req = {'botQq': '100001', 'masterQq': '100002', 'onebotPort': 3003}

    def launch(self, action='Start', occupied=False, expected=0):
        with (patch.object(portable, 'ROOT', self.root), patch.object(portable, 'install'),
              patch.object(portable.qq, 'listener_present', return_value=occupied),
              patch('sys.argv', ['portable', action, '--port', str(self.port)]), patch('subprocess.run') as run):
            run.return_value.returncode = 0
            self.assertEqual(portable.main(), expected)
            if run.called:
                self.env = run.call_args.kwargs['env']
            else:
                self.assertNotEqual(expected, 0)

    def call(self, action, request=None, ident=None):
        stdin = StringIO(json.dumps(request))
        with (patch.object(portable, 'ROOT', self.root), patch('sys.stdin', stdin),
              patch.dict('os.environ', self.env, clear=True), redirect_stdout(StringIO()) as output,
              patch('sys.argv', ['portable', 'QQProfile' + action, '--instance-id', ident or self.ident, '--port', str(self.port)])):
            code = portable.main()
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0 if result['ok'] else 1)
        self.assertLessEqual(set(result), {'ok', 'enabled', 'botQq', 'masterQq', 'onebotPort', 'requiresRestart', 'reason'})
        return result

    def check_bridge(self, enabled):
        manifest = tomllib.loads(self.profile.manifest.read_text('utf-8-sig'))
        self.assertEqual(manifest['channels']['qq'], {'enabled': enabled, 'profile_ref': 'portable-qq' if enabled else ''})
        self.assertEqual(self.env.get('QQ_BRIDGE_ENABLED') == 'true', enabled)
        self.assertEqual('QQ_WEBHOOK_SECRET' in self.env, enabled)

    def test_fresh_then_save_restart_repeat_disable_restore(self):
        self.check_bridge(False)
        self.assertEqual(self.call('Status'), dict(ok=True, enabled=True, botQq='', masterQq='', onebotPort=3003, requiresRestart=False))
        before = self.profile.manifest.read_bytes()
        self.assertTrue(self.call('Save', self.req)['requiresRestart'])
        self.assertTrue(self.call('Status')['requiresRestart'])
        self.assertEqual(self.profile.manifest.read_bytes(), before)
        self.launch(occupied=True, expected=1)  # No already-live stale renderer/backend pair reported current.
        self.launch()
        self.check_bridge(True)
        self.assertEqual((self.env['QQ_BOT_QQ'], self.env['MASTER_QQ'], self.env['QQ_ONEBOT_HTTP_URL']), ('100001', '100002', 'http://127.0.0.1:3003'))
        first = self.env.copy()
        self.assertNotEqual(first['QQ_ONEBOT_ACCESS_TOKEN'], first['QQ_WEBHOOK_SECRET'])
        for k in ('QQ_WEBHOOK_SECRET', 'QQ_ONEBOT_ACCESS_TOKEN'):
            self.assertNotIn(first[k], self.profile.path.read_text())
        stored = self.profile.path.read_bytes()
        self.assertFalse(self.call('Save', self.req)['requiresRestart'])
        self.assertEqual(self.profile.path.read_bytes(), stored)
        self.launch('Workbench', occupied=True)
        self.check_bridge(True)
        self.assertFalse(self.call('Status')['requiresRestart'])
        self.assertTrue(self.call('Disable')['requiresRestart'])
        self.launch()
        self.check_bridge(False)
        self.assertFalse(self.call('Status')['enabled'])
        self.assertFalse(self.call('Disable')['requiresRestart'])
        self.assertEqual(self.profile.manifest.read_bytes(), before)
        self.assertTrue(self.call('Save', self.req)['requiresRestart'])
        self.launch()
        self.check_bridge(True)
        self.assertEqual(self.env['QQ_WEBHOOK_SECRET'], first['QQ_WEBHOOK_SECRET'])
        self.assertEqual(self.env['QQ_ONEBOT_ACCESS_TOKEN'], first['QQ_ONEBOT_ACCESS_TOKEN'])
        self.call('Save', {**self.req, 'botQq': '100003'})
        self.launch()
        self.assertNotEqual(self.env['QQ_ONEBOT_ACCESS_TOKEN'], first['QQ_ONEBOT_ACCESS_TOKEN'])

    def test_validation_failure_never_touches_existing_profile(self):
        self.call('Save', self.req)
        before = self.profile.path.read_bytes()
        for patch_req in ({'botQq': '1234'}, {'botQq': '１２３４５'}, {'masterQq': self.req['botQq']},
                          {'onebotPort': self.port}, {'onebotPort': True}, {'onebotPort': 65536}, {'url': 'ignored?'}):
            self.assertFalse(self.call('Save', {**self.req, **patch_req})['ok'])
        self.assertFalse(self.call('Disable', ident='portable-'+'0'*32)['ok'])
        self.assertEqual(self.profile.path.read_bytes(), before)

    def test_legacy_defaults_and_external_manifest_preserved(self):
        raw = self.profile.manifest.read_bytes().replace(portable.qq.ONBOARDING.encode(), b'# original comment')
        self.profile.manifest.write_bytes(raw)
        self.assertFalse(self.call('Status')['enabled'])
        self.assertFalse(self.call('Disable')['requiresRestart'])
        self.assertFalse(self.profile.path.exists())
        self.launch()
        self.assertEqual(self.profile.manifest.read_bytes(), raw)
        other = raw.replace(b'enabled = false', b'enabled = true').replace(b'profile_ref = ""', b'profile_ref = "manual"')
        self.profile.manifest.write_bytes(other)
        self.assertEqual(self.call('Save', self.req)['reason'], 'portable_qq_external_manifest')
        self.launch()
        self.assertEqual(self.profile.manifest.read_bytes(), other)

    def test_unreadable_dpapi_does_not_break_chat_and_explicit_resave_recovers(self):
        self.call('Save', self.req)
        self.launch()
        original = self.env['QQ_ONEBOT_ACCESS_TOKEN']
        cfg = json.loads(self.profile.path.read_bytes())
        cfg['sealed'] = 'aW52YWxpZA=='
        self.profile.path.write_text(json.dumps(cfg))
        self.launch()
        self.check_bridge(False)
        self.assertTrue(self.call('Save', self.req)['requiresRestart'])
        self.launch()
        self.check_bridge(True)
        self.assertNotEqual(original, self.env['QQ_ONEBOT_ACCESS_TOKEN'])

    def test_isolated_cli_without_install_or_external_imports(self):
        for name in ('portable.py', 'portable_qq.py'):
            shutil.copyfile(Path(portable.__file__).with_name(name), self.root/name)
        proc = subprocess.run([sys.executable, '-I', '-B', str(self.root/'portable.py'), 'QQProfileSave',
                               '--instance-id', self.ident, '--port', str(self.port)], input=json.dumps(self.req),
                              cwd=self.root, capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)['requiresRestart'])
        self.assertEqual(proc.stderr, '')
