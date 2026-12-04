"""Entry point for the unpacked Windows x64 distribution. Standard library only."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
APP = ROOT / 'app'
PYTHON = ROOT / 'python' / 'python.exe'

# Windows starts this script with -I. Load our one bundled sibling by exact path,
# never by adding the portable directory (or the caller's cwd) to Python's import path.
_spec = importlib.util.spec_from_file_location('akane_portable_qq', Path(__file__).with_name('portable_qq.py'))
qq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(qq)


def create_once(path: Path, content: str) -> str:
    """Publish a complete first-run value without replacing an existing configuration."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        temp.write_text(content, encoding='utf-8')
        try:
            temp.rename(path)  # Windows: destination exists -> FileExistsError.
        except FileExistsError:
            pass
        return path.read_text(encoding='utf-8')
    finally:
        temp.unlink(missing_ok=True)


def install(env: dict[str, str], *, accept_downloads: bool = False) -> None:
    lock = ROOT / 'wheels' / 'requirements.lock'
    upstream = lock.with_name('upstream.lock')
    digest = hashlib.sha256(lock.read_bytes() + b'\0' + upstream.read_bytes()).hexdigest()
    marker = ROOT / 'python' / '.akane-ready'
    if marker.exists() and marker.read_text(encoding='ascii') == digest:
        return
    if not accept_downloads:
        if not sys.stdin.isatty() or input('从 PyPI 官方文件服务下载固定版本依赖并核验 SHA-256？[y/N] ').strip().lower() != 'y':
            raise SystemExit('未同意联网，未安装依赖。')
    print('Downloading hash-locked wheels from PyPI; then installing locally.', flush=True)
    pip = [str(PYTHON), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check']
    options = ['--no-index', '--no-cache-dir', '--no-deps', '--only-binary=:all:', '--require-hashes']
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        subprocess.run([*pip, 'download', *options, '--dest', temp, '-r', str(upstream)], check=True, env=env)
        subprocess.run([*pip, 'install', *options, '--force-reinstall', '--find-links', temp,
                        '--find-links', str(lock.parent), '-r', str(lock)], check=True, env=env)
    subprocess.run([*pip, 'check'], check=True, env=env)
    marker.write_text(digest, encoding='ascii')


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('Start', 'Status', 'Stop', 'Prepare', 'Workbench', *qq.ACTIONS), nargs='?', default='Start')
    parser.add_argument('--instance-id', help=argparse.SUPPRESS)
    parser.add_argument('--port', type=int, default=18638)
    parser.add_argument('--accept-downloads', action='store_true', help='Consent to fetching the locked dependencies from their upstreams')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('invalid port')
    data = ROOT / 'user-data'
    if args.action in qq.ACTIONS:
        return qq.native_cli(data, args.instance_id, args.port, args.action)
    # Do not inherit another running Akane instance's secrets, runtime directories,
    # plugin sources, model endpoints or Python environment on the same PC.
    allowed = {'SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'COMSPEC', 'TEMP', 'TMP', 'APPDATA',
               'LOCALAPPDATA', 'USERPROFILE', 'USERNAME', 'USERDOMAIN', 'HOMEDRIVE', 'HOMEPATH',
               'PROGRAMDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432', 'COMMONPROGRAMFILES',
               'COMMONPROGRAMFILES(X86)', 'COMMONPROGRAMW6432', 'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS',
               'COMPUTERNAME', 'OS', 'SYSTEMDRIVE', 'PUBLIC', 'ALLUSERSPROFILE', 'HTTPS_PROXY', 'HTTP_PROXY',
               'NO_PROXY', 'SSL_CERT_FILE', 'REQUESTS_CA_BUNDLE', 'PSMODULEPATH', 'SESSIONNAME'}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(PATH=str(PYTHON.parent) + os.pathsep + env['PATH'], PYTHONNOUSERSITE='1', PYTHONUTF8='1',
               PYTHONIOENCODING='utf-8', PIP_CONFIG_FILE=os.devnull, COMPANION_HOST='127.0.0.1',
               AKANE_DOCUMENT_PYTHON=str(PYTHON), WEBVIEW2_USER_DATA_FOLDER=str(data / 'webview2'))
    if args.action not in ('Stop', 'Status'):
        install(env, accept_downloads=args.accept_downloads)
        if args.action == 'Prepare':
            return 0
        ident = create_once(data / 'instance-id', f'portable-{uuid.uuid4().hex}').strip()
        if not valid_id(ident):
            raise ValueError('invalid portable instance-id')
        create_once(data / 'instances' / ident / 'instance.toml', f'schema_version = 1\ninstance_id = "{ident}"\n'
                    f'character_pack_id = "akane_v1"\n[features]\ncare = true\n{qq.ONBOARDING}\n[channels.qq]\nenabled = false\nprofile_ref = ""\n')
        target = data / 'characters' / 'akane_v1'
        if not target.exists():
            shutil.copytree(APP / 'desktop_pet_creator_kit' / 'characters' / 'akane_v1', target)
        create_once(data / 'config' / 'desktop-satellite-token', secrets.token_urlsafe(48))
        # Desktop and backend share this instance's management credential, not
        # the lower-privilege satellite token or an inherited developer secret.
        env['AKANE_ADMIN_TOKEN'] = create_once(data / 'config' / 'admin-token', secrets.token_urlsafe(48)).strip()
    elif not (data / 'instance-id').is_file():
        print('No portable instance has been started here.')
        return 0
    ident = (data / 'instance-id').read_text(encoding='utf-8').strip()
    if not valid_id(ident):
        raise ValueError('invalid portable instance-id')
    token = (data / 'config' / 'desktop-satellite-token').read_text(encoding='utf-8').strip()
    env['AKANE_DESKTOP_SATELLITE_TOKEN'] = token
    revision = None
    if args.action in ('Start', 'Workbench'):
        env['AKANE_PORTABLE_ROOT'] = str(ROOT)
        profile = qq.Profile(data, ident, args.port)
        try:
            revision = profile.prepare_launch(env)
        except qq.ProfileError as error:
            print(f'QQ setup: {error}. Stop the portable instance before restarting, or check its deployment settings.', file=sys.stderr)
            return 1
    ps = Path(env['SYSTEMROOT']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    cmd = [str(ps), '-NoLogo', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(APP / 'start_akane_next.ps1'),
           '-Action', 'Start' if args.action == 'Workbench' else args.action, '-DataRoot', str(data),
           '-InstanceId', ident, '-BackendPort', str(args.port), '-NoBuild', '-ReuseBackend']
    if args.action == 'Workbench':
        cmd += ['-OpenWorkbench']
    result = subprocess.run(cmd, env=env, cwd=APP).returncode
    if result == 0 and revision is not None:
        qq.atomic(profile.receipt, revision.encode('ascii'))
    return result


def valid_id(value: str) -> bool:
    import re
    return bool(re.fullmatch(r'portable-[0-9a-f]{32}', value))


if __name__ == '__main__':
    raise SystemExit(main())
