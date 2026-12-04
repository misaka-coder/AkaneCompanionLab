"""Assemble a Windows x64 first-run-online package from reviewed release inputs."""
from __future__ import annotations

import argparse
import email
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from urllib.parse import urlsplit, unquote

PYTHON_ARCHIVE = 'cpython-3.11.18+20261124-x86_64-pc-windows-msvc-install_only.tar.gz'
PYTHON_SHA256 = '3e4a35e3c238e5090d36bf95c041d9052bc82d6e298cb912ba7f70f6c66cf81a'
PYTHON_URL = 'https://github.com/astral-sh/python-build-standalone/releases/download/20261124/' + PYTHON_ARCHIVE.replace('+', '%2B')
ROOT_FILES = ('akane_paths.py', 'config.py', 'launch_akane_memory_v01.py', 'start_akane_next.ps1',
              'LICENSE', 'NOTICE', 'ASSETS_LICENSE.md', 'THIRD_PARTY_NOTICES.md', 'requirements.txt',
              'requirements-runtime.txt', 'requirements-packages.txt', 'pyproject.toml', 'MANIFEST.in',
              'desktop_pet_next/package.json', 'deploy/capability_requirements.json',
              'scripts/akane_data_root.ps1', 'scripts/akane_instance_launcher.ps1', 'scripts/launch_akane_backend.py',
              'scripts/package_release_versions.py', 'scripts/check_packaged_dependencies.py')
TREES = ('akane_plugin', 'companion_v01', 'services', 'skills', 'plugins', 'web/assets',
         'desktop_pet_creator_kit/characters/akane_v1')
DENY = {'__pycache__', '_local', '.git', '.venv', 'dist', 'build', 'target', 'node_modules', 'tests', 'users_data', 'runtime_logs'}


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check_regular(path: Path) -> None:
    if path.is_symlink() or path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f'link in release inputs: {path.name}')


def copy_app(source: Path, app: Path) -> None:
    def copy(path: Path) -> None:
        rel = path.relative_to(source)
        if any(p.startswith('.') or p.lower() in DENY or p.endswith('.egg-info') for p in rel.parts):
            return
        if path.suffix.lower() in {'.log', '.db', '.sqlite', '.sqlite3', '.pyc', '.zip', '.exe', '.dll', '.whl'}:
            raise ValueError(f'unexpected runtime input: {rel}')
        dest = app / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == '.ps1':  # Windows PowerShell 5.1 requires BOM for UTF-8 source.
            dest.write_text(path.read_text(encoding='utf-8-sig'), encoding='utf-8-sig')
        else:
            shutil.copyfile(path, dest)
    for rel in ROOT_FILES:
        path = source / rel
        check_regular(path)
        copy(path)
    for rel in TREES:
        base = source / rel
        check_regular(base)
        for path in base.rglob('*'):
            check_regular(path)
            if path.is_file():
                copy(path)


def extract_runtime(archive: Path, dest: Path) -> None:
    if digest(archive) != PYTHON_SHA256:
        raise ValueError('standalone_python_digest_mismatch')
    with tarfile.open(archive) as tar:
        for item in tar:
            parts = PurePosixPath(item.name).parts
            if not parts or parts[0] != 'python' or any(x in ('.', '..') or ':' in x or '\\' in x for x in parts):
                raise ValueError('invalid_runtime_archive_entry')
            if item.isdir():
                continue
            if not item.isfile():
                raise ValueError('non_regular_runtime_archive_entry')
            if item.name.endswith(('.pdb', '.pyc')):
                continue
            path = dest.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as out:
                shutil.copyfileobj(tar.extractfile(item), out)


def app_wheels(app: Path, dest: Path, python: Path, scratch: Path) -> None:
    # setuptools writes egg-info/build next to the source. Only ever build scratch copies.
    build = scratch / 'sdk'
    build.mkdir()
    for f in ('pyproject.toml', 'MANIFEST.in', 'LICENSE', 'NOTICE'):
        shutil.copyfile(app / f, build / f)
    shutil.copytree(app / 'akane_plugin', build / 'akane_plugin')
    plugin = scratch / 'lyrics'
    shutil.copytree(app / 'plugins/akane_lyrics_syncedlyrics', plugin)
    env = dict(os.environ, PIP_NO_INDEX='1', PIP_CONFIG_FILE=os.devnull, PYTHONNOUSERSITE='1', SOURCE_DATE_EPOCH='315532800')
    subprocess.run([str(python), '-I', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'wheel',
                    '--no-cache-dir', '--no-index', '--no-deps', '--no-build-isolation', '--wheel-dir', str(dest),
                    str(build), str(plugin)], check=True, env=env)


def make_lock(wheels: Path) -> list[dict]:
    records = []
    seen = set()
    for p in sorted(wheels.glob('*.whl')):
        with zipfile.ZipFile(p) as z:
            meta, = [n for n in z.namelist() if re.fullmatch(r'[^/]+\.dist-info/METADATA', n)]
            m = email.message_from_bytes(z.read(meta))
        name, version = m['Name'], m['Version']
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or not re.fullmatch(r'[A-Za-z0-9_.+!-]+', version):
            raise ValueError('invalid_wheel_metadata')
        key = re.sub('[-_.]+', '-', name.lower())
        if key in seen:
            raise ValueError(f'ambiguous_wheel:{name}')
        seen.add(key)
        records.append(dict(name=name, version=version, file=p.name, sha256=digest(p)))
    (wheels / 'requirements.lock').write_text(''.join(f"{r['name']}=={r['version']} --hash=sha256:{r['sha256']}\n" for r in records), encoding='ascii')
    return records


def split_supply(records, internal, upstream):
    """Every original wheel must match exactly one known origin; unknown is never bundled."""
    local = {r['file']: r['sha256'] for r in internal}
    remote = {r['wheel']: r for r in upstream}
    if (not local or not remote or set(local) & set(remote) or len(local) != len(internal)
            or len(remote) != len(upstream) or set(records) != set(local) | set(remote)):
        raise ValueError('wheel_origin_partition_mismatch')
    urls = []
    for name, digest_value in sorted(records.items()):
        if name in local:
            if local[name] != digest_value:
                raise ValueError('internal_origin_mismatch')
            continue
        row = remote[name]
        url = row['wheel_url']
        u = urlsplit(url)
        if (row['wheel_sha256'] != digest_value or u.scheme != 'https' or u.netloc != 'files.pythonhosted.org'
                or not u.path.startswith('/packages/') or u.query or u.fragment or not url.isascii()
                or any(c.isspace() for c in url) or unquote(u.path.rsplit('/', 1)[-1]) != name):
            raise ValueError('invalid_upstream_wheel')
        urls.append(f'{url} --hash=sha256:{digest_value}\n')
    return local, ''.join(urls)


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    for key in ('public-source', 'wheelhouse', 'python-archive', 'frontend-exe', 'frontend-notices', 'output'):
        a.add_argument('--' + key, type=Path, required=True)
    a.add_argument('--internal-bundle', type=Path, required=True, help='Internal-only ZIP pinned in the public source supply file')
    a.add_argument('--upstream-inventory', type=Path, required=True, help='Reviewed PyPI wheel-provenance.json; only URLs and hashes enter ZIP')
    a.add_argument('--version', required=True)
    a.add_argument('--source-ref', required=True, help='Full commit ID used for the audited public export')
    a.add_argument('--frontend-sha256', required=True)
    a.add_argument('--wheel-sums-sha256', required=True, help='Independently supplied digest of wheelhouse/SHA256SUMS')
    args = a.parse_args()
    source, archive, exe, notices, out = (p.resolve() for p in (args.public_source, args.python_archive, args.frontend_exe, args.frontend_notices, args.output))
    if not re.fullmatch(r'v[\w.-]+', args.version) or not re.fullmatch('[a-f0-9]{40}', args.source_ref):
        raise ValueError('invalid_version_or_source_ref')
    if out.exists() or out.is_relative_to(source) or source.is_relative_to(out):
        raise ValueError('output_must_be_new_and_disjoint')
    if not any(notices.rglob('*')) or digest(exe) != args.frontend_sha256.lower():
        raise ValueError('invalid_frontend_receipt')
    # A working checkout with history or private files fails the public source audit.
    subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(source / 'scripts/audit_public_release.ps1'), '-ReleaseRoot', str(source)], check=True)
    out.mkdir(parents=True)
    name = f'AkaneCompanionLab-{args.version}-windows-x64'
    package = out / name
    app = package / 'app'
    copy_app(source, app)
    native = app / 'desktop_pet_next/src-tauri/target/release/akane_desktop_pet_next.exe'
    native.parent.mkdir(parents=True)
    shutil.copyfile(exe, native)
    for group, directory in [('frontend', notices)]:
        if not directory.is_dir() or not any(p.is_file() for p in directory.rglob('*')):
            raise ValueError(f'missing_notices:{group}')
        for p in directory.rglob('*'):
            check_regular(p)
        shutil.copytree(directory, package / 'licenses' / group)
    wheels = package / 'wheels'
    wheels.mkdir()
    sums = args.wheelhouse / 'SHA256SUMS'
    if digest(sums) != args.wheel_sums_sha256.lower():
        raise ValueError('wheel_checksum_manifest_mismatch')
    hashes = {}
    for line in sums.read_text(encoding='utf-8-sig').splitlines():
        h, fname = line.split(maxsplit=1)
        if fname.endswith('.whl'):
            if Path(fname).name != fname or fname in hashes or not re.fullmatch('[a-f0-9]{64}', h):
                raise ValueError('invalid_wheel_checksum_entry')
            hashes[fname] = h
    if not hashes or set(hashes) != {p.name for p in args.wheelhouse.glob('*.whl')}:
        raise ValueError('wheel_list_mismatch')
    pin = json.loads((source / 'deploy/public-package-supply.json').read_text('utf-8'))['internal_wheel_bundle']['sha256']
    if digest(args.internal_bundle) != pin:
        raise ValueError('internal_bundle_checksum_mismatch')
    with zipfile.ZipFile(args.internal_bundle) as bundle:
        internal = [dict(file=Path(k).name, sha256=hashlib.sha256(bundle.read(k)).hexdigest()) for k in bundle.namelist() if k.endswith('.whl')]
    local, remote_lock = split_supply(hashes, internal, json.loads(args.upstream_inventory.read_text('utf-8-sig')))
    spec = source / 'scripts'
    # An incomplete, unverified, or wrong-profile internal wheelhouse must not become a release.
    import sys
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(spec.parent))
    from scripts.package_supply import exact_pins, validate_wheelhouse
    validate_wheelhouse(args.wheelhouse, exact_pins(source / 'requirements-packages.txt'), offline_profile='full')
    with tempfile.TemporaryDirectory(dir=out) as temp:
        scratch = Path(temp)
        extract_runtime(archive, scratch)
        staging = scratch / 'wheels'
        staging.mkdir()
        for fname, h in hashes.items():
            p = args.wheelhouse / fname
            check_regular(p)
            shutil.copyfile(p, staging / fname)
            if digest(staging / fname) != h:
                raise ValueError('wheel_checksum_mismatch')
        app_wheels(app, staging, scratch / 'python/python.exe', scratch)
        records = make_lock(staging)
        generated = {r['file'] for r in records if r['file'] not in hashes}
        if {r['name'].lower().replace('_','-') for r in records if r['file'] in generated} != {'akane-plugin', 'akane-lyrics-syncedlyrics'}:
            raise ValueError('unexpected_app_build_outputs')
        for fname in set(local) | generated | {'requirements.lock'}:
            shutil.copyfile(staging / fname, wheels / fname)
    (wheels / 'upstream.lock').write_text(remote_lock, encoding='ascii')
    shutil.copyfile(source / 'docs/package_release/akane-project-grant.txt', package / 'licenses/akane-project-grant.txt')
    template = Path(__file__).parent
    shutil.copyfile(template / 'portable.py', package / 'portable.py')
    shutil.copyfile(template / 'portable_qq.py', package / 'portable_qq.py')
    shutil.copyfile(template / '使用说明.md', package / '使用说明.md')
    bootstrap = (template / 'bootstrap.ps1').read_text('utf-8-sig').replace('@PYTHON_URL@', PYTHON_URL).replace('@PYTHON_SHA256@', PYTHON_SHA256)
    (package / 'bootstrap.ps1').write_text(bootstrap, encoding='utf-8-sig')
    for filename, action in [('启动_Akane', 'Start'), ('打开_Akane工作台', 'Workbench'), ('停止_Akane', 'Stop'), ('检查_Akane状态', 'Status')]:
        cmd = f'@echo off\r\n"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap.ps1" {action} %*\r\nif errorlevel 1 (pause & exit /b 1)\r\n'
        (package / f'{filename}.bat').write_bytes(cmd.encode('ascii'))
    receipt = dict(version=args.version, source_ref=args.source_ref, python_url=PYTHON_URL, python_sha256=PYTHON_SHA256,
                   frontend_sha256=digest(native), wheels=records)
    (package / 'build-inputs.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    output_zip = out / (name + '.zip')
    with zipfile.ZipFile(output_zip, 'x', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for file in sorted(package.rglob('*')):
            if file.is_file():
                z.write(file, file.relative_to(out))
    checksum = digest(output_zip)
    (out / (name + '.zip.sha256')).write_text(f'{checksum}  {output_zip.name}\n', encoding='ascii')
    print(json.dumps(dict(file=output_zip.name, bytes=output_zip.stat().st_size, sha256=checksum)))


if __name__ == '__main__':
    main()
