from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.portable_windows import build, portable


class PackagingChecks(unittest.TestCase):
    def test_remote_split_closed_by_default(self):
        hashes = {'a.whl': 'a'*64, 'b.whl': 'b'*64}
        local = [{'file':'a.whl', 'sha256':'a'*64}]
        row = dict(wheel='b.whl', wheel_sha256='b'*64, wheel_url='https://files.pythonhosted.org/packages/xy/b.whl')
        bundled, urls = build.split_supply(hashes, local, [row])
        self.assertEqual(set(bundled), {'a.whl'})
        self.assertEqual(urls, row['wheel_url'] + ' --hash=sha256:' + 'b'*64 + '\n')
        for bad in (dict(row,wheel_url='https://example.org/b.whl'), dict(row,wheel_sha256='0'*64), dict(row,wheel='missing.whl')):
            with self.assertRaises(ValueError): build.split_supply(hashes, local, [bad])

    def test_declining_install_never_starts_pip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(portable,'ROOT',Path(tmp)), patch('subprocess.run') as run, patch('sys.stdin.isatty',return_value=True), patch('builtins.input',return_value='n'):
            wheels = Path(tmp)/'wheels'
            wheels.mkdir()
            for f in ('requirements.lock','upstream.lock'): (wheels/f).touch()
            with self.assertRaises(SystemExit): portable.install({})
            run.assert_not_called()

    def test_lock_binds_wheel_bytes_and_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / 'test_pkg-1.0-py3-none-any.whl'
            with zipfile.ZipFile(p, 'w') as z:
                z.writestr('test_pkg-1.0.dist-info/METADATA', 'Name: test-pkg\nVersion: 1.0\n')
            build.make_lock(root)
            self.assertEqual((root / 'requirements.lock').read_text('ascii'), f'test-pkg==1.0 --hash=sha256:{build.digest(p)}\n')
            (root / 'other.whl').write_bytes(p.read_bytes())
            with self.assertRaisesRegex(ValueError, 'ambiguous_wheel'):
                build.make_lock(root)

    def test_wrong_runtime_never_extracted(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'archive'
            p.write_bytes(b'not approved')
            with self.assertRaisesRegex(ValueError, 'digest_mismatch'):
                build.extract_runtime(p, Path(tmp) / 'new')
            self.assertFalse((Path(tmp) / 'new').exists())

    def test_configuration_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / '中文 空格' / 'marker'
            self.assertEqual(portable.create_once(path, 'first'), 'first')
            self.assertEqual(portable.create_once(path, 'replace'), 'first')
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_status_of_unstarted_instance_does_not_initialize_or_start_it(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(portable, 'ROOT', Path(tmp)), patch('sys.argv', ['portable', 'Status']), patch('subprocess.run') as run:
            self.assertEqual(portable.main(), 0)
            run.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_first_start_provisions_distinct_stable_local_credentials(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(portable,'ROOT',Path(tmp)), patch.object(portable,'install'), patch('sys.argv',['portable','Start']), patch('subprocess.run') as run:
            (Path(tmp)/'user-data/characters/akane_v1').mkdir(parents=True)
            run.return_value.returncode = 0
            with patch.dict('os.environ', {'AKANE_ADMIN_TOKEN':'not-the-portable-credential'}):
                self.assertEqual(portable.main(),0)
                first=run.call_args.kwargs['env']; self.assertGreaterEqual(len(first['AKANE_ADMIN_TOKEN']),48)
                self.assertNotIn(first['AKANE_ADMIN_TOKEN'], ('not-the-portable-credential',first['AKANE_DESKTOP_SATELLITE_TOKEN']))
                self.assertEqual(portable.main(),0); self.assertEqual(first['AKANE_ADMIN_TOKEN'],run.call_args.kwargs['env']['AKANE_ADMIN_TOKEN'])

    def test_instance_names_cannot_escape(self):
        self.assertTrue(portable.valid_id('portable-' + 'ac' * 16))
        for text in ('local-default', '../x', 'portable-' + 'ac' * 16 + '/..'):
            self.assertFalse(portable.valid_id(text))


if __name__ == '__main__':
    unittest.main()
