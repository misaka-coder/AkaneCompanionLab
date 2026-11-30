from __future__ import annotations

import ast
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
ORIGINALS = (
    'tests.test_memcore_integration', 'tests.test_plugin_resources',
    'tests.test_plugin_engine_bridge', 'tests.test_plugin_host',
)
SUPPORT = ('memcore', 'plugin_resources', 'plugin_engine', 'plugin_host')


class SharedTestSupportTests(unittest.TestCase):
    def test_support_has_no_test_case_or_reverse_test_import(self):
        for path in sorted((ROOT / 'tests' / 'support').glob('*.py')):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                modules = ([node.module] if isinstance(node, ast.ImportFrom)
                           else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                for module in modules:
                    self.assertFalse(str(module).startswith('tests.test_'), (path.name, module))
            if path.stem == '__init__':
                continue
            module = importlib.import_module('tests.support.' + path.stem)
            self.assertEqual(unittest.defaultTestLoader.loadTestsFromModule(module).countTestCases(), 0)

    def test_consumers_import_shared_fixtures_directly(self):
        for path in sorted((ROOT / 'tests').glob('*.py')):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn(node.module, ORIGINALS, path.name)
                elif isinstance(node, ast.Import):
                    self.assertTrue(all(alias.name not in ORIGINALS for alias in node.names), path.name)

    def test_original_cases_use_the_same_fixture_objects(self):
        symbols = (
            ('_FakeLLM', '_FakeEmbeddingProvider', '_PromptContextEngine', '_PromptContextMemcoreManager'),
            ('services', 'add_attachment'),
            ('EngineFacade', 'RecordingAdapter'),
            ('FakeDistribution', 'FakeEntryPoint', 'FakeAdapter', 'FakePlugin', '_descriptor', '_entry_point_for', '_host'),
        )
        for original, support, names in zip(ORIGINALS, SUPPORT, symbols):
            owner = importlib.import_module(original)
            shared = importlib.import_module('tests.support.' + support)
            for name in names:
                self.assertIs(getattr(owner, name), getattr(shared, name), (original, name))

    def test_fresh_import_starts_no_network_worker_store_or_test_module(self):
        code = textwrap.dedent('''
            import importlib, json, pathlib, sqlite3, subprocess, socket, threading
            from contextlib import ExitStack
            from unittest.mock import patch
            import sys
            with ExitStack() as stack:
                guards = [stack.enter_context(patch(target, side_effect=AssertionError('fixture import side effect')))
                          for target in ('socket.socket.connect', 'socket.socket.connect_ex',
                                         'subprocess.Popen', 'threading.Thread.start', 'sqlite3.connect')]
                for name in ('memcore', 'plugin_resources', 'plugin_engine', 'plugin_host'):
                    importlib.import_module('tests.support.' + name)
                assert not any(guard.called for guard in guards)
                assert not any(name.startswith('tests.test_') for name in sys.modules)
            print(json.dumps({'imported': 4, 'side_effects': 0}))
        ''')
        with tempfile.TemporaryDirectory(prefix='akane_support_import_') as directory:
            root = Path(directory)
            (root / 'empty.env').write_text('', encoding='utf-8')
            environment = dict(os.environ, AKANE_ENV_FILE=str(root / 'empty.env'),
                               AKANE_DATA_ROOT=str(root / 'data'), AKANE_INSTANCE_ID='local-default',
                               PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1')
            result = subprocess.run([sys.executable, '-B', '-c', code], cwd=ROOT, env=environment,
                                    capture_output=True, text=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]), {'imported': 4, 'side_effects': 0})
            # Existing config import may prepare empty directories; fixture imports
            # must not create a Store, a generated file, or any private data bytes.
            self.assertEqual([str(path.relative_to(root)) for path in (root / 'data').rglob('*')
                              if path.is_file()], [], 'fixture import wrote persistent data')


if __name__ == '__main__':
    unittest.main()
