"""Build the Windows x64 WebView2 client from an already-audited public export.

Python 3.11+, MSVC, Rust and Node/npm. Use a NEW directory on a drive with
room for a full release build. Never point --public-src at a developer checkout.
Only the handoff/ directory is for redistribution (not work/, logs or PDBs).
Review notices/index.json and honor any review_required entries before shipping.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tomllib


DESKTOP = 'desktop_pet_next'
TARGET = 'x86_64-pc-windows-msvc'
CRATES_IO = 'registry+https://github.com/rust-lang/crates.io-index'
LOCKS = ('package-lock.json', 'src-tauri/Cargo.lock')
INPUTS = (
    'desktop_pet_next/*.html', 'desktop_pet_next/package*.json',
    'desktop_pet_next/vite.config.*', 'desktop_pet_next/tsconfig*.json',
    'desktop_pet_next/src', 'desktop_pet_next/scripts/*.mjs',
    'desktop_pet_next/src-tauri/Cargo.toml', 'desktop_pet_next/src-tauri/Cargo.lock',
    'desktop_pet_next/src-tauri/build.rs', 'desktop_pet_next/src-tauri/tauri.conf.json',
    'desktop_pet_next/src-tauri/src', 'desktop_pet_next/src-tauri/capabilities',
    'desktop_pet_next/src-tauri/icons', 'desktop_pet_next/public',
    'desktop_pet_creator_kit/templates/character_pack/character.json',
    'desktop_pet_creator_kit/characters/*/character.json', 'web/assets/shop/*.svg',
)
FORBIDDEN = {'node_modules', 'target', 'dist', '.git', '.codex', '_local', '__pycache__'}
NOTICE = re.compile(r'^(?:(?:licen[cs]es?|notices?|copying|copyrights?|authors|patents)(?:$|[^a-z])|(?:ofl|unlicense)(?:$|\.))', re.I)


def fail(message):
    raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + '\n', encoding='utf-8')


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def check_path(root, path):
    # Reject directory junctions and links BEFORE following them or recursing.
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        if part.lower() in FORBIDDEN or part.lower().startswith('.env'):
            fail(f'Forbidden build input: {path.relative_to(root)}')
        s = current.lstat()
        if stat.S_ISLNK(s.st_mode) or getattr(s, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            fail(f'Linked input: {current.relative_to(root)}')
    if not path.resolve().is_relative_to(root):
        fail('Input outside public source')


def snapshot(root, work):
    records = {}

    def visit(src):
        check_path(root, src)
        if src.is_dir():
            for child in sorted(src.iterdir()):
                visit(child)
            return
        rel = src.relative_to(root)
        if not src.is_file() or src.suffix.lower() in {'.exe', '.dll', '.pdb', '.zip', '.log', '.sqlite', '.db'}:
            fail(f'Unexpected build input: {rel}')
        data = src.read_bytes()
        dest = work / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        records[rel.as_posix()] = sha(data)

    for pattern in INPUTS:
        for entry in root.glob(pattern):
            visit(entry)
    desktop = work / DESKTOP
    for rel in (*LOCKS, 'package.json', 'src-tauri/tauri.conf.json'):
        if not (desktop / rel).is_file():
            fail(f'Missing {DESKTOP}/{rel}')
    return records


def check_locks(desktop):
    packages = load(desktop / LOCKS[0])['packages']
    for rel, item in packages.items():
        if rel and (not rel.startswith('node_modules/') or '..' in Path(rel).parts
                    or not item.get('resolved', '').startswith('https://registry.npmjs.org/')
                    or not item.get('integrity', '').startswith('sha512-')):
            fail(f'Non-registry or unpinned npm dependency: {rel}')
    crates = tomllib.loads((desktop / LOCKS[1]).read_text('utf-8'))['package']
    name = tomllib.loads((desktop / 'src-tauri/Cargo.toml').read_text('utf-8'))['package']['name']
    for crate in crates:
        if crate.get('source') != CRATES_IO or not re.fullmatch('[0-9a-f]{64}', crate.get('checksum', '')):
            if crate['name'] != name or 'source' in crate:
                fail(f'Non-registry or unpinned Cargo dependency: {crate["name"]}')
    return packages, {(p['name'], p['version']): p['checksum'] for p in crates if 'checksum' in p}


def license_files(base, explicit):
    found = set()
    for root, dirs, names in os.walk(base, followlinks=False):
        dirs[:] = sorted(n for n in dirs if n not in FORBIDDEN and not (Path(root) / n).is_symlink())
        for n in names:
            path = Path(root) / n
            in_licenses = any(s.lower() in ('licenses', 'licences') for s in path.relative_to(base).parts[:-1])
            if (NOTICE.match(n) or in_licenses and path.suffix.lower() in ('', '.txt', '.md')) and path.suffix.lower() not in {'.js', '.ts', '.rs', '.py', '.map', '.css', '.c', '.h'}:
                found.add(path)
    if explicit:
        found.add(base / explicit)
    return sorted(found)


def notices(out, desktop, packages, checksums, meta, supplement_dir=None):
    rows, texts, review, optional_skips = [], {}, [], []
    # Optional offline supplement: independently reviewed original legal texts
    # for registries that omit workspace-root or bundled-component notices.
    extra = {}
    for directory in supplement_dir or []:
        directory = directory.resolve()
        for key, entry in load(directory / 'supplements.json').items():
            if key in extra:
                fail(f'Duplicate supplement: {key}')
            extra[key] = (directory, entry)
    applied = {}

    def add(kind, base, pkg, integrity, archive, explicit=None):
        key = f"{kind}:{pkg['name']}@{pkg['version']}"
        if any(r['id'] == key for r in rows):
            return
        files = {}
        for path in license_files(base, explicit):
            if not path.is_file() or not path.resolve().is_relative_to(base.resolve()):
                fail(f'Invalid license file: {key}/{path.name}')
            data = path.read_bytes()
            if b'\0' in data or not data.strip():
                continue
            digest = sha(data)
            files[path.relative_to(base).as_posix()] = 'texts/' + digest + '.txt'
            texts[digest] = data
        expression = pkg.get('license')
        complete = any(re.search(r'licen[cs]e|copying|ofl|unlicense', n, re.I) for n in files)
        if key in extra:
            directory, entry = extra[key]
            if entry['package_integrity'] != integrity or not entry.get('documents') or not entry.get('provenance'):
                fail(f'Supplement not bound to reviewed package: {key}')
            for doc in entry['documents']:
                digest = doc['sha256']
                if not re.fullmatch('[a-f0-9]{64}', digest) or not doc['source_url'].startswith('https://'):
                    fail(f'Invalid supplement metadata: {key}')
                path = directory / 'texts' / (digest + '.txt')
                check_path(directory, path)
                data = path.read_bytes()
                if not data.strip() or b'\0' in data or sha(data) != digest:
                    fail(f'Supplement text failed verification: {key}')
                files['upstream/' + doc['name']] = 'texts/' + digest + '.txt'
                texts[digest] = data
            applied[key] = entry
            complete = complete or entry.get('covers_missing') is True
        if not expression or not complete:
            review.append(key)
        rows.append({'id': key, 'license': expression, 'source_archive': archive, 'integrity': integrity, 'files': files})

    for rel, item in sorted(packages.items()):
        if not rel:
            continue
        base = desktop / rel
        if not (base / 'package.json').is_file():
            if not item.get('optional'):
                fail(f'Missing locked npm package: {rel}')
            optional_skips.append(rel)
            continue
        pkg = load(base / 'package.json')
        if item['version'] != pkg['version']:
            fail(f'npm lock mismatch: {rel}')
        pkg.setdefault('license', item.get('license'))
        add('npm', base, pkg, item['integrity'], item['resolved'])
    for pkg in meta['packages']:
        if pkg['source'] is None and Path(pkg['manifest_path']).resolve() == (desktop / 'src-tauri/Cargo.toml').resolve():
            continue
        checksum = checksums.get((pkg['name'], pkg['version']))
        if pkg['source'] != CRATES_IO or not checksum:
            fail('Cargo metadata not covered by lock')
        archive = f"https://static.crates.io/crates/{pkg['name']}/{pkg['name']}-{pkg['version']}.crate"
        add('cargo', Path(pkg['manifest_path']).parent, pkg, 'sha256:' + checksum, archive, pkg.get('license_file'))
    (out / 'texts').mkdir(parents=True)
    for digest, data in sorted(texts.items()):
        (out / 'texts' / (digest + '.txt')).write_bytes(data)
    if applied:
        save(out / 'supplements.json', applied)
    save(out / 'index.json', {'scope': 'Installed npm packages (incl. tools) and Cargo target metadata (incl. build dependencies). Original package-relative filenames map to byte-exact shared texts.',
                             'packages': sorted(rows, key=lambda r: r['id']), 'npm_optional_not_installed': optional_skips, 'review_required': sorted(review)})
    return len(rows), sorted(review)


def scan(files, needles):
    enc = set()
    for s in needles:
        if not s:
            continue
        for value in (s, s.replace('\\', '/'), s.replace('\\', '\\\\')):
            enc.update(value.encode(e).lower() for e in ('utf-8', 'utf-16le'))
    for file in files:
        data = file.read_bytes().lower()
        if file.suffix.lower() in ('.map', '.pdb') or any(x in data for x in enc):
            fail(f'Debug/private marker in {file.name} (not delivered)')


def executable(name):
    found = shutil.which(name)
    return found or fail(f'Missing tool: {name}')


def build(a):
    if sys.platform != 'win32':
        fail('Windows x64 build host required')
    root, stage = a.public_src.resolve(strict=True), a.stage.resolve()
    if root.is_relative_to(stage) or stage.is_relative_to(root):
        fail('Source and staging trees must be disjoint')
    for f in ('PUBLIC_RELEASE.md', 'ASSETS_LICENSE.md', 'LICENSE', 'NOTICE'):
        if not (root / f).is_file():
            fail('Missing public export marker: ' + f)
    desktop_src = root / DESKTOP
    if any((desktop_src / p).exists() for p in ('node_modules', 'dist', 'src-tauri/target', '.env')):
        fail('Input is not a clean public export')
    stage.mkdir(parents=True, exist_ok=False)
    work = stage / 'work'
    records = snapshot(root, work)
    save(stage / 'source-inputs.json', records)
    desktop = work / DESKTOP
    packages, checksums = check_locks(desktop)
    home = Path.home()
    cargo_home = Path(os.environ.get('CARGO_HOME', home / '.cargo')).resolve()
    rustup = Path(os.environ.get('RUSTUP_HOME', home / '.rustup')).resolve()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('VITE_', 'TAURI_', 'CARGO_', 'RUST', 'NPM_CONFIG_', 'BUNDLE_'))
           and k.upper() not in ('CL', '_CL_', 'LINK', '_LINK_', 'NODE_OPTIONS', 'CC', 'CXX', 'CFLAGS', 'CXXFLAGS')}
    temp = stage / 'temp'
    temp.mkdir()
    mappings = [(home, '/home'), (rustup, '/rustup'), (cargo_home, '/cargo'), (stage, '/build')]
    env.update(CARGO_HOME=str(cargo_home), RUSTUP_HOME=str(rustup), CARGO_INCREMENTAL='0',
               CARGO_TARGET_DIR=str(stage / 'target'), CARGO_PROFILE_RELEASE_DEBUG='0', CARGO_PROFILE_RELEASE_STRIP='symbols',
               CARGO_ENCODED_RUSTFLAGS='\x1f'.join(f'--remap-path-prefix={p}={dst}' for p, dst in mappings),
               # Native crates also compile C/C++; rustc remapping doesn't cover
               # MSVC's wide __FILE__ strings in assertions from included headers.
               CL='/experimental:deterministic ' + ' '.join(f'"/pathmap:{p}={dst}"' for p, dst in mappings),
               # The linker can otherwise store an absolute path in the PE debug directory.
               _LINK_='/PDBALTPATH:%_PDB%', TEMP=str(temp), TMP=str(temp), CARGO_BUILD_JOBS=str(a.jobs), CI='true')
    if 'NPM_CONFIG_CACHE' in os.environ:
        env['NPM_CONFIG_CACHE'] = os.environ['NPM_CONFIG_CACHE']
    if a.offline:
        env.update(CARGO_NET_OFFLINE='true', NPM_CONFIG_OFFLINE='true')

    def run(cmd, cwd=desktop, capture=False):
        print('+', Path(str(cmd[0])).name, *cmd[1:], flush=True)
        proc = subprocess.run(cmd, env=env, cwd=cwd, check=True, stdout=subprocess.PIPE if capture else None)
        return proc.stdout.decode('utf-8').strip() if capture else None

    npm, node, cargo, rustc = map(executable, ('npm.cmd', 'node.exe', 'cargo.exe', 'rustc.exe'))
    versions = {k: run([p, '--version'], capture=True) for k, p in [('npm', npm), ('node', node), ('cargo', cargo), ('rustc', rustc)]}
    if 'host: ' + TARGET not in run([rustc, '-vV'], capture=True).splitlines():
        fail('Wrong rustc host')
    run([npm, 'ci', '--ignore-scripts', '--include=dev', '--include=optional', '--no-audit', '--no-fund', '--prefer-offline'])
    cli = desktop / 'node_modules/@tauri-apps/cli/tauri.js'
    run([node, str(cli), 'build', '--no-bundle', '--target', TARGET, '--', '--locked'])
    meta = json.loads(run([cargo, 'metadata', '--format-version=1', '--locked', '--filter-platform', TARGET], desktop / 'src-tauri', True))
    bins = list((stage / 'target' / TARGET / 'release').glob('*.exe'))
    if len(bins) != 1:
        fail(f'Expected one newly compiled main EXE; found {len(bins)}')
    exe = bins[0]
    data = exe.read_bytes()
    pe = struct.unpack_from('<I', data, 60)[0]
    if data[:2] != b'MZ' or data[pe:pe+6] != b'PE\0\0\x64\x86':
        fail('Not an x64 PE executable')
    dist = sorted(p for p in (desktop / 'dist').rglob('*') if p.is_file())
    if not (desktop / 'dist/index.html').is_file():
        fail('Missing built frontend')
    scan([exe, *dist], [str(root), str(stage), str(home), str(cargo_home), str(rustup), *a.deny_text])
    for name in LOCKS:
        if sha((desktop / name).read_bytes()) != records[f'{DESKTOP}/{name}']:
            fail(f'Mutated lockfile: {name}')
    out = stage / 'handoff.pending'
    count, review = notices(out / 'notices', desktop, packages, checksums, meta, a.license_supplements)
    shutil.copyfile(exe, out / exe.name)
    for f in ('NOTICE', 'LICENSE', 'ASSETS_LICENSE.md', 'THIRD_PARTY_NOTICES.md'):
        if (root / f).is_file():
            shutil.copyfile(root / f, out / f)
    shutil.copyfile(stage / 'source-inputs.json', out / 'source-inputs.json')
    save(out / 'frontend-assets.json', {p.relative_to(desktop / 'dist').as_posix(): sha(p.read_bytes()) for p in dist})
    save(out / 'build.json', {'release': a.release, 'target': TARGET, 'versions': versions,
         'native_app_version': load(desktop / 'src-tauri/tauri.conf.json')['version'],
         'exe': {'name': exe.name, 'bytes': len(data), 'sha256': sha(data)},
         'input_manifest_sha256': sha((out / 'source-inputs.json').read_bytes()),
         'locks': {n: records[f'{DESKTOP}/{n}'] for n in LOCKS}, 'notices_packages': count,
         'notices_review_required': review, 'built_assets_scanned': len(dist),
         'additional_scan_markers': len(a.deny_text), 'scope': 'Clean public-source build; literal marker scan of raw dist and PE, not a general secrets or license audit.'})
    out.rename(stage / 'handoff')
    print(f'Built {exe.name}: {len(data)} bytes; SHA-256 {sha(data)}; notices={count}, review={len(review)}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public-src', required=True, type=Path, help='Audited export root, not the desktop subdirectory')
    parser.add_argument('--stage', required=True, type=Path, help='New, non-existent directory; never reused')
    parser.add_argument('--release', required=True, help='Release label (record only; does not modify locked sources)')
    parser.add_argument('--jobs', type=int, choices=range(1, 33), default=4)
    parser.add_argument('--offline', action='store_true', help='Use only packages already cached by npm and Cargo')
    parser.add_argument('--license-supplements', type=Path, action='append', help='Reviewed supplements.json + texts/ directory; repeatable, exact package and original text hashes required')
    parser.add_argument('--deny-text', action='append', default=[], help='Additional private marker, repeatable; not written to output')
    build(parser.parse_args())
