"""Windows portable QQ deployment. Local owner CLI only; never send secrets to callers."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
import tomllib
import uuid


ACTIONS = ('QQProfileStatus', 'QQProfileSave', 'QQProfileDisable')
ONBOARDING = '# portable-qq-onboarding-v1'
REF = 'portable-qq'
DEFAULT_PORT = 3003


class ProfileError(ValueError):
    pass


def local_path(root, relative):
    path = root / relative
    if path.resolve() != root.resolve() / relative:
        raise ProfileError('portable_qq_path_invalid')
    return path


def atomic(path, value):
    fd, tmp = tempfile.mkstemp(prefix='.qq-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(value)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def crypt(value, *, decrypt=False):
    """DPAPI CurrentUser, with UI forbidden. Never persist raw tokens in the portable profile."""
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    buf = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    src, dst = Blob(len(buf), buf), Blob()
    func = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not func(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise ProfileError('portable_qq_credentials_unavailable')
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.data)


def validate(bot, master, port, backend_port, *, allow_empty=False):
    if not isinstance(bot, str) or not (allow_empty and not bot or re.fullmatch('[0-9]{5,20}', bot)):
        raise ProfileError('portable_qq_invalid_bot')
    if not isinstance(master, str) or master and (not re.fullmatch('[0-9]{5,20}', master) or master == bot):
        raise ProfileError('portable_qq_invalid_master')
    if type(port) is not int or not 1 <= port <= 65535 or port == backend_port:
        raise ProfileError('portable_qq_invalid_port')


class Profile:
    def __init__(self, data, ident, backend_port):
        if not isinstance(ident, str) or not re.fullmatch(r'portable-[0-9a-f]{32}', ident):
            raise ProfileError('portable_qq_binding_changed')
        if local_path(data, 'instance-id').read_text('utf-8').strip() != ident:
            raise ProfileError('portable_qq_binding_changed')
        self.ident, self.backend_port = ident, backend_port
        self.manifest = local_path(data, Path('instances') / ident / 'instance.toml')
        folder = local_path(data, 'config')
        self.path = local_path(folder, f'{ident}.qq-profile.json')
        self.lock = local_path(folder, f'{ident}.qq.lock')
        self.receipt = local_path(folder, f'{ident}.qq-applied')

    @contextmanager
    def locked(self):
        import msvcrt
        with self.lock.open('a+b') as fh:
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ProfileError('portable_qq_busy') from None
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

    def manifest_state(self):
        raw = self.manifest.read_bytes()
        text = raw.decode('utf-8-sig')
        parsed = tomllib.loads(text)
        if parsed.get('instance_id') != self.ident:
            raise ProfileError('portable_qq_binding_changed')
        qq = parsed.get('channels', {}).get('qq')
        if qq not in ({'enabled': False, 'profile_ref': ''}, {'enabled': True, 'profile_ref': REF}):
            raise ProfileError('portable_qq_external_manifest')
        if qq['enabled'] and not self.path.exists():
            raise ProfileError('portable_qq_external_manifest')
        return raw, parsed

    def load(self):
        raw, _ = self.manifest_state()
        if not self.path.exists():
            return dict(enabled=ONBOARDING.encode() in raw.splitlines(), botQq='', masterQq='',
                        onebotPort=DEFAULT_PORT, revision='', sealed='')
        cfg = json.loads(self.path.read_bytes())
        if (not isinstance(cfg, dict) or cfg.get('instance') != self.ident or cfg.get('version') != 1 or
            type(cfg.get('enabled')) is not bool or not isinstance(cfg.get('sealed'), str) or
            not re.fullmatch('[0-9a-f]{32}', cfg.get('revision', ''))):
            raise ProfileError('portable_qq_profile_invalid')
        # An explicitly disabled profile may retain an endpoint no longer usable on the new backend port.
        validate(cfg['botQq'], cfg['masterQq'], cfg['onebotPort'], None, allow_empty=True)
        return cfg

    def store(self, cfg):
        cfg.update(version=1, instance=self.ident, revision=uuid.uuid4().hex)
        atomic(self.path, json.dumps(cfg, ensure_ascii=True).encode())

    def change(self, action, request):
        with self.locked():
            cfg = self.load()
            if action == 'QQProfileSave':
                if not isinstance(request, dict) or request.keys() - {'botQq', 'masterQq', 'onebotPort'}:
                    raise ProfileError('portable_qq_invalid_request')
                bot, master, port = request.get('botQq'), request.get('masterQq', ''), request.get('onebotPort', DEFAULT_PORT)
                validate(bot, master, port, self.backend_port)
                new_credentials = not cfg['sealed'] or bot != cfg['botQq']
                if not new_credentials:
                    try:
                        self.tokens(cfg)
                    except ProfileError:
                        # Explicit re-save after moving the portable folder to another Windows user.
                        new_credentials = True
                if new_credentials:
                    secret = json.dumps([secrets.token_urlsafe(48), secrets.token_urlsafe(48)]).encode()
                    cfg['sealed'] = base64.b64encode(crypt(secret)).decode('ascii')
                if new_credentials or (cfg['enabled'], cfg['botQq'], cfg['masterQq'], cfg['onebotPort']) != (True, bot, master, port):
                    cfg.update(enabled=True, botQq=bot, masterQq=master, onebotPort=port)
                    self.store(cfg)
            elif action == 'QQProfileDisable' and cfg['enabled']:
                cfg['enabled'] = False
                self.store(cfg)
            return dict(ok=True, **{k: cfg[k] for k in ('enabled', 'botQq', 'masterQq', 'onebotPort')},
                        requiresRestart=self.active_revision(cfg) != os.environ.get('AKANE_PORTABLE_QQ_REV', ''))

    @staticmethod
    def active_revision(cfg):
        return cfg['revision'] if cfg['enabled'] and cfg['botQq'] else ''

    @staticmethod
    def tokens(cfg):
        try:
            pair = json.loads(crypt(base64.b64decode(cfg['sealed'], validate=True), decrypt=True))
            if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1] or
                not all(isinstance(t, str) and re.fullmatch('[A-Za-z0-9_-]{64}', t) for t in pair)):
                raise ValueError
            return pair
        except (ValueError, TypeError):
            raise ProfileError('portable_qq_credentials_unavailable') from None

    def project_manifest(self, enabled):
        raw, parsed = self.manifest_state()
        qq = parsed['channels']['qq']
        if qq['enabled'] == enabled:
            return
        # Edit only the two portable-owned values. Validate the full TOML meaning so unusual
        # user layouts are rejected, not reserialized or changed outside the intended table.
        desired = {'enabled': enabled, 'profile_ref': REF if enabled else ''}
        lines = raw.splitlines(keepends=True)
        in_qq = False
        for n, line in enumerate(lines):
            if line.lstrip().startswith(b'['):
                in_qq = line.split(b'#', 1)[0].strip() == b'[channels.qq]'
            elif in_qq:
                for key, value in desired.items():
                    lines[n] = re.sub(rb'^(\s*' + key.encode() + rb'\s*=\s*)(true|false|"[^"]*"|\'[^\']*\')(?=\s*(?:#|$))',
                                      lambda m: m[1] + json.dumps(value).encode(), lines[n])
        result = b''.join(lines)
        parsed['channels']['qq'] = desired
        if tomllib.loads(result.decode('utf-8-sig')) != parsed:
            raise ProfileError('portable_qq_external_manifest')
        atomic(self.manifest, result)

    def prepare_launch(self, env):
        """Publish effective transport only at start. Status/Stop never need credentials."""
        if not self.path.exists():
            return None  # Pre-existing/custom deployments remain untouched without explicit adoption.
        with self.locked():
            cfg = self.load()
            revision = self.active_revision(cfg)
            tokens = None
            if revision:
                try:
                    validate(cfg['botQq'], cfg['masterQq'], cfg['onebotPort'], self.backend_port)
                    tokens = self.tokens(cfg)
                except ProfileError as error:
                    # Chat stays usable after e.g. moving to another Windows account. No bare bridge.
                    print(f'QQ offline: {error}; reopen the QQ setup form and save again.', file=sys.stderr)
                    revision = ''
            previous = self.receipt.read_text('ascii') if self.receipt.is_file() else ''
            if previous != revision and listener_present(self.backend_port):
                raise ProfileError('portable_qq_stop_before_restart')
            self.project_manifest(bool(revision))
            if revision:
                env.update(QQ_CHANNEL_PROFILE_REF=REF, QQ_BRIDGE_ENABLED='true', QQ_BOT_QQ=cfg['botQq'], MASTER_QQ=cfg['masterQq'],
                           QQ_ONEBOT_HTTP_URL=f"http://127.0.0.1:{cfg['onebotPort']}", QQ_ONEBOT_ACCESS_TOKEN=tokens[0],
                           QQ_WEBHOOK_SECRET=tokens[1], AKANE_PORTABLE_QQ_REV=revision)
            return revision


def listener_present(port):
    with socket.socket() as sock:
        sock.settimeout(.25)
        return sock.connect_ex(('127.0.0.1', port)) == 0


def native_cli(data, ident, port, action):
    try:
        request = None
        if action == 'QQProfileSave':
            text = sys.stdin.read(2049)
            if len(text) > 2048:
                raise ProfileError('portable_qq_invalid_request')
            request = json.loads(text)
        result = Profile(data, ident, port).change(action, request)
    except ProfileError as error:
        result = {'ok': False, 'reason': str(error)}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        result = {'ok': False, 'reason': 'portable_qq_profile_unavailable'}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result['ok'] else 1
