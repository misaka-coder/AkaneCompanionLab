"""Observed DOM identity and target semantics, independent of unrelated mutations."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any


# Target bindings retain only opaque identities/digests, never raw field values.
# Observable page text continues through the existing frozen snapshot path.
_TARGET_STATE = r"""el => {
    if (!el || !el.isConnected) return null;
    const key = '__akaneTargetIdentities';
    if (!window[key] || window[key].document !== document)
        window[key] = {document, namespace: String(Date.now()) + Math.random(), next: 0, nodes: new WeakMap()};
    const state = window[key];
    const id = node => {
        if (!state.nodes.has(node)) state.nodes.set(node, String(++state.next));
        return state.nodes.get(node);
    };
    const attrs = ['id','role','type','name','href','src','target','download','rel',
        'form','formaction','formmethod','formtarget','formenctype','formnovalidate',
        'placeholder','readonly','multiple','min','max','step','required','accept',
        'disabled','contenteditable','aria-label','aria-labelledby','aria-describedby',
        'aria-description','aria-valuenow','aria-valuemin','aria-valuemax','aria-valuetext',
        'aria-disabled','aria-checked','aria-pressed','aria-selected','aria-expanded',
        'aria-haspopup','aria-readonly','aria-required'];
    const labels = attr => (el.getAttribute(attr) || '').split(/\s+/).filter(Boolean)
        .map(key => document.getElementById(key)?.textContent || '');
    return {identity: state.namespace + ':' + id(el), semantics: {
        tag: el.tagName, attrs: attrs.map(a => [a, el.getAttribute(a)]),
        href: el.href || '', disabled: !!el.disabled, readOnly: !!el.readOnly,
        value: el.type === 'password' ? null : ('value' in el ? el.value : null),
        ownText: Array.from(el.childNodes).filter(n => n.nodeType === Node.TEXT_NODE).map(n => n.textContent),
        editableText: el.isContentEditable ? el.textContent : null,
        checked: 'checked' in el ? el.checked : null,
        selected: 'selected' in el ? el.selected : null,
        labels: Array.from(el.labels || [], label => label.textContent),
        labelledBy: labels('aria-labelledby'), describedBy: labels('aria-describedby'),
        options: el.tagName === 'SELECT' ? Array.from(el.options,
            o => [o.value, o.text, o.selected, o.disabled]) : null,
        form: el.form ? [id(el.form), el.form.action, el.form.method, el.form.target,
            el.form.enctype, el.form.noValidate] : null
    }};
}"""

_REF = re.compile(r"\[ref=([A-Za-z0-9_-]+)\]")
_HEADER = re.compile(r'^(?P<prefix>\s*- (?P<role>[A-Za-z][\w-]*)(?: "(?:[^"\\]|\\.)*")?)'
                     r'(?P<attrs>(?: \[[^\]\r\n]*\])*)(?P<tail>\s*:.*)?$')
_PRESENTATION = re.compile(r"\s*\[(?:box=[^\]]*|cursor=[^\]]*|active)\]")


def target_signatures(snapshot: str) -> dict[str, str]:
    """Keep target semantics, not unrelated descendants of a broad container."""
    lines = str(snapshot or '').splitlines()
    result = {}
    for index, line in enumerate(lines):
        header = _HEADER.match(line)
        match = _REF.search(header['attrs']) if header and header['role'] != 'text' else None
        if not match:
            continue
        indent = len(line) - len(line.lstrip())
        end = index + 1
        while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > indent):
            end += 1
        rows = lines[index:end] if header['role'] in {'combobox', 'listbox', 'radiogroup'} else [line]
        if header['role'] == 'link':
            rows += [row for row in lines[index + 1:end]
                     if row.startswith(' ' * (indent + 2) + '- /url:')]
        normalized = []
        for row in rows:
            child = _HEADER.match(row)
            if child and child['role'] != 'text':
                tail = child['tail'] or ''
                # A bare colon only announces child rows. Loading a clock or
                # decoration must not change the container's own semantics.
                row = child['prefix'] + _PRESENTATION.sub('', child['attrs']) + ('' if tail.strip() == ':' else tail)
            normalized.append(row[indent:].rstrip())
        result[match.group(1)] = '\n'.join(normalized)
    return result


def document_identity(state: dict[str, Any]) -> tuple[Any, ...]:
    if 'main' in state:
        return (document_identity(state.get('main') or {}), state.get('frame_selector'),
                document_identity(state.get('frame') or {}))
    return (state.get('document'), state.get('url'))


def same_document(before: dict[str, Any], after: dict[str, Any]) -> bool:
    return bool(before and after and document_identity(before) == document_identity(after))


def _digest(payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict) or not payload.get('identity'):
        return {}
    encoded = json.dumps(payload.get('semantics'), ensure_ascii=False, sort_keys=True).encode('utf-8')
    return {'identity': str(payload['identity']), 'digest': hashlib.sha256(encoded).hexdigest()}


def _signature_digest(signature: str | None) -> str:
    return hashlib.sha256(signature.encode('utf-8')).hexdigest() if signature is not None else ''


def target_validation_reason(error: Exception) -> str:
    reasons = {
        'observation_scope_changed', 'observed_frame_element_changed', 'observed_scope_changed',
        'target_not_in_observation', 'observed_target_missing_or_ambiguous',
        'observed_target_identity_or_semantics_changed', 'target_outside_observed_scope',
        'observed_keyboard_focus_changed', 'candidate_target_not_in_observation',
    }
    return str(error) if isinstance(error, ValueError) and str(error) in reasons else 'observed_target_validation_failed'


class BrowserTargetsMixin:
    def _target_state(self, target: Any) -> dict[str, str]:
        return _digest(target.evaluate(_TARGET_STATE, timeout=250))

    def _handle_target_state(self, handle: Any) -> dict[str, str]:
        return _digest(handle.evaluate(_TARGET_STATE))

    def _focused_target(self, scope: Any) -> tuple[list[dict[str, str]], Any]:
        chain = []
        handle = None
        try:
            while True:
                raw_handle = scope.evaluate_handle('''() => {
                    let node = document.activeElement;
                    while (node?.shadowRoot?.activeElement) node = node.shadowRoot.activeElement;
                    return node;
                }''')
                next_handle = raw_handle.as_element()
                if next_handle is None:
                    raw_handle.dispose()
                if handle is not None:
                    handle.dispose()
                handle = next_handle
                if handle is None:
                    raise ValueError('observed_keyboard_focus_changed')
                binding = self._handle_target_state(handle)
                if handle.evaluate("el => /^(BODY|HTML)$/.test(el.tagName)"):
                    binding = {'identity': binding['identity'], 'digest': 'document_focus'}
                focus_text = handle.evaluate("el => /^(BODY|HTML|IFRAME|FRAME)$/.test(el.tagName) ? '' : (el.textContent || '')")
                binding['text_digest'] = _signature_digest(focus_text)
                chain.append(binding)
                frame = handle.content_frame()
                if frame is None:
                    return chain, handle
                scope = frame
        except Exception:
            if handle is not None:
                handle.dispose()
            raise

    def _focus_state(self, scope: Any) -> list[dict[str, str]]:
        chain, handle = self._focused_target(scope)
        handle.dispose()
        return chain

    def _resolve_observed_focus(self, scope: Any, record: Any) -> Any:
        chain, handle = self._focused_target(scope)
        try:
            if chain != record.target_context.get('focus'):
                raise ValueError('observed_keyboard_focus_changed')
            if not handle.evaluate("el => /^(BODY|HTML)$/.test(el.tagName)"):
                signatures = target_signatures(scope.locator('body').aria_snapshot(mode='ai', timeout=self.timeout_ms))
                if not any(binding['identity'] == chain[-1]['identity']
                           and binding['signature'] == _signature_digest(signatures.get(ref))
                           for ref, binding in record.target_bindings.items()):
                    raise ValueError('observed_keyboard_focus_changed')
            elif record.target_context.get('scope_selector'):
                raise ValueError('target_outside_observed_scope')
            return handle
        except Exception:
            handle.dispose()
            raise

    def _target_within_container(self, container: Any, target: Any) -> bool:
        root = container.element_handle(timeout=500)
        ancestors = []
        try:
            frame, root_frame = target.owner_frame(), root.owner_frame()
            node = target
            while frame != root_frame:
                if frame is None or frame.parent_frame is None:
                    return False
                node = frame.frame_element()
                ancestors.append(node)
                frame = frame.parent_frame
            return root.evaluate('''(root, target) => {
                for (let node = target; node; node = node.getRootNode()?.host) {
                    if (root.contains(node)) return true;
                }
                return false;
            }''', node)
        finally:
            if root is not None:
                root.dispose()
            for ancestor in ancestors:
                ancestor.dispose()

    def _capture_target_evidence(self, page: Any, options: dict[str, Any], snapshot: str,
                                 candidates: list[dict[str, Any]], *, raw_snapshot: str) -> tuple[dict[str, Any], dict[str, Any]]:
        scope = self._scope_page(page, options)
        # Returned views may omit offscreen option/value children. Compare
        # complete semantics, while binding only refs from the returned view.
        complete = target_signatures(raw_snapshot)
        container = scope.locator(options.get('scope_selector') or 'body')
        context = {
            'frame_selector': options.get('frame_selector', ''),
            'scope_selector': options.get('scope_selector', ''),
            'container': self._target_state(container),
            'focus': self._focus_state(scope),
        }
        if options.get('frame_selector'):
            context['frame_element'] = self._target_state(page.locator(options['frame_selector']))
        bindings = {}
        for ref in target_signatures(snapshot):
            if ref not in complete:
                continue
            signature = complete[ref]
            try:
                binding = self._target_state(scope.locator('aria-ref=' + ref))
                if binding:
                    bindings[ref] = {**binding, 'signature': _signature_digest(signature)}
            except Exception:
                # A disappearing node is not an actionable target. Text remains
                # readable; never substitute whatever now occupies its position.
                continue
        for candidate in candidates:
            try:
                candidate['target_binding'] = self._target_state(
                    page.locator('a[href]').nth(candidate['source_index']))
                candidate['target_ref'] = next((ref for ref, binding in bindings.items()
                    if binding.get('identity') == candidate['target_binding'].get('identity')), '')
            except Exception:
                candidate['target_binding'] = {}
        return bindings, context

    def _validate_target_context(self, page: Any, record: Any, options: dict[str, Any]) -> None:
        context = record.target_context
        frame_selector = options.get('frame_selector', '')
        if not context or frame_selector != context.get('frame_selector', ''):
            raise ValueError('observation_scope_changed')
        if frame_selector and self._target_state(page.locator(frame_selector)) != context.get('frame_element'):
            raise ValueError('observed_frame_element_changed')
        scope = self._scope_page(page, options)
        container = scope.locator(context.get('scope_selector') or 'body')
        if self._target_state(container).get('identity') != context.get('container', {}).get('identity'):
            raise ValueError('observed_scope_changed')

    def _resolve_observed_target(self, page: Any, record: Any, *, selector: str, ref: str,
                                 options: dict[str, Any]) -> Any:
        scope = self._scope_page(page, options)
        # Refresh the complete query map before using an old aria-ref. A subtree
        # snapshot would replace that map and could silently erase other refs.
        current = scope.locator('body').aria_snapshot(mode='ai', timeout=self.timeout_ms)
        signatures = target_signatures(current)
        if ref and ref not in record.target_bindings:
            raise ValueError('target_not_in_observation')
        locator = scope.locator('aria-ref=' + ref if ref else selector)
        if locator.count() != 1:
            raise ValueError('observed_target_missing_or_ambiguous')
        handle = locator.element_handle(timeout=500)
        if handle is None:
            raise ValueError('observed_target_missing_or_ambiguous')
        try:
            live = self._handle_target_state(handle)
            refs = [ref] if ref else [key for key, value in record.target_bindings.items()
                                     if value.get('identity') == live.get('identity')]
            if not any(record.target_bindings[key].get('identity') == live.get('identity')
                       and record.target_bindings[key].get('digest') == live.get('digest')
                       and record.target_bindings[key].get('signature') == _signature_digest(signatures.get(key))
                       for key in refs):
                raise ValueError('observed_target_identity_or_semantics_changed')
            container = scope.locator(record.target_context.get('scope_selector') or 'body')
            if not self._target_within_container(container, handle):
                raise ValueError('target_outside_observed_scope')
            return handle
        except Exception:
            handle.dispose()
            raise
