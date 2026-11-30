"""Read-only, page-local static origin. No file: navigation or listening socket."""
from __future__ import annotations

import re
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from companion_v01.project_workspaces.contracts import ProjectWorkspaceError

_TYPES = {
    '.html': 'text/html', '.htm': 'text/html', '.css': 'text/css',
    '.js': 'text/javascript', '.mjs': 'text/javascript', '.json': 'application/json',
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
    '.svg': 'image/svg+xml', '.webp': 'image/webp', '.ico': 'image/x-icon',
    '.woff2': 'font/woff2', '.woff': 'font/woff', '.ttf': 'font/ttf',
    '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.wav': 'audio/wav', '.mp4': 'video/mp4',
    '.webm': 'video/webm', '.avif': 'image/avif', '.flac': 'audio/flac', '.m4a': 'audio/mp4',
    '.wasm': 'application/wasm', '.gltf': 'model/gltf+json', '.glb': 'model/gltf-binary',
    '.bin': 'application/octet-stream', '.ktx2': 'image/ktx2', '.atlas': 'text/plain',
    '.vert': 'text/plain', '.frag': 'text/plain', '.glsl': 'text/plain',
}
_LIMIT = 16 * 1024 * 1024
_CSP = ("sandbox allow-scripts allow-same-origin; default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; "
        "object-src 'none'; worker-src 'self' blob:; frame-src 'self'; frame-ancestors 'self'; "
        "form-action 'none'; base-uri 'self'")
# Non-trustworthy HTTP origin intentionally has no Service Worker registration.
# Ordinary same-origin frames, dedicated workers and WASM remain available.
# Intercept all page requests while the preview is mounted, including a link
# navigating the top frame (not covered by default-src). Never forward them.
PREVIEW_ROUTE = '**/*'


def is_preview_url(value: str) -> bool:
    try:
        return (urlsplit(value).hostname or '').endswith('.akane-preview.invalid')
    except ValueError:
        return False


def valid_path(value: object, *, entry: bool = False) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 1024:
        return False
    if re.search(r'[\\:%?*"<>|\x00-\x1f\x7f]', value):
        return False
    if any(not part or part.startswith('.') or part.endswith(('.', ' ')) or PureWindowsPath(part).is_reserved()
           for part in value.split('/')):
        return False
    return PurePosixPath(value).suffix.lower() in (('.html', '.htm') if entry else _TYPES)


class ProjectPreview:
    def __init__(self, entry: str, resolve_file: Callable[[str], Path]):
        self._resolve = resolve_file
        self._origin = f'http://{uuid.uuid4().hex}.akane-preview.invalid'
        self.url = self._origin + '/' + quote(entry)
        self._file(entry)  # Missing/oversized entry is not a successful browser navigation.

    def _file(self, path: str) -> Path:
        if not valid_path(path):
            raise ProjectWorkspaceError('project_preview_invalid_path')
        target = self._resolve(path)
        if target.stat().st_size > _LIMIT:
            raise ProjectWorkspaceError('project_preview_file_too_large')
        return target

    def serve(self, route):
        request = route.request
        try:
            parts = urlsplit(request.url)
            if f'{parts.scheme}://{parts.netloc}' != self._origin:
                route.abort('blockedbyclient')
                return
            if request.method != 'GET':
                raise ProjectWorkspaceError('project_preview_request_denied')
            path = unquote(parts.path[1:], errors='strict')
            with self._file(path).open('rb') as source:
                body = source.read(_LIMIT + 1)
            if len(body) > _LIMIT:
                raise ProjectWorkspaceError('project_preview_file_too_large')
        except (ValueError, OSError, RuntimeError):
            route.fulfill(status=404, body='Not found', content_type='text/plain')
            return
        route.fulfill(body=body, content_type=_TYPES[PurePosixPath(path).suffix.lower()], headers={
            'Content-Security-Policy': _CSP, 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'Cross-Origin-Resource-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff',
        })
