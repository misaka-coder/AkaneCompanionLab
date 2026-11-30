"""Real isolated Playwright coverage for dynamic pages and observed DOM targets."""
import re
import unittest
from unittest.mock import patch
from urllib.parse import quote

from companion_v01.browser.managed.runner import ManagedBrowserPageRunner
from companion_v01.browser.managed.targets import target_signatures


class TargetSnapshotParsingTests(unittest.TestCase):
    def test_only_annotation_refs_are_structural(self):
        snapshot = ('- button "Ask [ref=e999] [active] \\"quoted\\"" [ref=e2] [box=1,2,3,4]\n'
                    '  - text: "user text [ref=e3] [box=9]"\n'
                    '- link "Docs" [ref=e4]:\n  - /url: https://example.com/?q=[ref=e5]')
        parsed = target_signatures(snapshot)
        self.assertEqual(set(parsed), {'e2', 'e4'})
        self.assertIn('[ref=e999] [active]', parsed['e2'])
        self.assertNotIn('[box=1,2,3,4]', parsed['e2'])
        self.assertIn('/url:', parsed['e4'])
        value = '- textbox [ref=e7]: user text [ref=e3] [active] [box=9]'
        self.assertEqual(target_signatures(value)['e7'], value)
        bare = '- generic "Player" [ref=e8]'
        with_children = bare + ':\n  - text: Clock appeared'
        self.assertEqual(target_signatures(bare), target_signatures(with_children))


class ManagedBrowserTargetTests(unittest.TestCase):
    def setUp(self):
        self.runner = ManagedBrowserPageRunner(headless=True, timeout_ms=3000)
        self.addCleanup(self.runner.shutdown)
        if not self.runner.is_available():
            self.skipTest('Playwright unavailable')

    def page(self, html):
        result = self.runner.run(action='navigate', url='data:text/html,' + quote(html), observation_mode='text')
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.observation_state, 'complete', result.reason)
        return result

    def evaluate(self, code):
        return self.runner._submit(lambda: self.runner._page.evaluate(code))

    def control(self, observed, action='click', **kwargs):
        return self.runner.run(action=action, observation_id=observed.observation_id,
                               observation_mode='text', **kwargs)

    def assert_not_started(self, result):
        self.assertFalse(result.ok, result)
        self.assertEqual(result.status, 'stale_target', result.reason)
        self.assertEqual(result.action_state, 'not_started', result.reason)

    def test_clock_does_not_invalidate_ref_or_selector(self):
        observed = self.page('<span id="clock">0</span><button id="button" onclick="window.hits=(window.hits||0)+1">Pause</button><input id="field" aria-label="Message"><script>setInterval(()=>clock.textContent=String(Date.now()),20)</script>')
        ref = re.search(r'button "Pause" \[ref=([^\]]+)\]', observed.text).group(1)
        self.evaluate('document.querySelector("#clock").textContent="new time"')
        clicked = self.control(observed, ref=ref)
        self.assertTrue(clicked.ok, clicked.reason)
        self.assertEqual(self.evaluate('window.hits'), 1)
        self.evaluate('document.querySelector("#clock").textContent="another time"')
        filled = self.control(clicked, 'fill', selector='#field', text='exact text')
        self.assertTrue(filled.ok, filled.reason)
        self.assertEqual(self.evaluate('document.querySelector("#field").value'), 'exact text')
        self.assertEqual(filled.observation_state, 'complete')

    def test_replacement_name_href_and_control_attributes_are_rejected(self):
        mutations = [
            'target.outerHTML=target.outerHTML',
            'target.textContent="Delete"',
            'target.href="https://example.com/changed"',
            'target.type="password"',
            'target.readOnly=true',
            'target.value="changed without input event"',
            'target.disabled=true',
            'target.form.action="https://example.com/other"',
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                observed = self.page('<form action="https://example.com/first"><a id="target" href="https://example.com/first">Open</a><input id="field" value="old"></form>')
                if any(word in mutation for word in ('.type=', '.readOnly=', '.value=', '.disabled=', '.form.')):
                    self.evaluate('document.querySelector("#target").removeAttribute("id");document.querySelector("#field").id="target"')
                    observed = self.runner.run(action='snapshot', observation_mode='text')
                self.evaluate('() => {const target=document.querySelector("#target");' + mutation + '}')
                self.assert_not_started(self.control(observed, selector='#target'))

    def test_no_event_checkbox_change_is_rejected(self):
        observed = self.page('<input id="check" type="checkbox">')
        self.evaluate('document.querySelector("#check").checked=true')
        self.assert_not_started(self.control(observed, action='set_checked', selector='#check', options={'checked':False}))
        self.assertTrue(self.evaluate('document.querySelector("#check").checked'))

    def test_scope_cannot_reach_outside_with_selector_or_ref(self):
        self.page('<section id="scope"><button id="inside">Inside</button></section><button id="outside" onclick="window.hits=1">Outside</button>')
        whole = self.runner.run(action='snapshot', observation_mode='text')
        outside_ref = re.search(r'button "Outside" \[ref=([^\]]+)\]', whole.text).group(1)
        scoped = self.runner.run(action='snapshot', observation_mode='text', options={'scope_selector':'#scope'})
        self.assertIn('[ref=', scoped.text)
        self.assert_not_started(self.control(scoped, selector='#outside'))
        self.assert_not_started(self.control(scoped, ref=outside_ref))
        inside = self.control(scoped, selector='#inside')
        self.assertTrue(inside.ok, inside.reason)
        self.assertFalse(self.evaluate('window.hits||0'))

    def test_candidate_reorder_uses_original_node_and_replacement_is_rejected(self):
        self.page('<a id="target" href="https://example.com/" onclick="event.preventDefault();window.hits=(window.hits||0)+1">Docs</a>')
        observed = self.runner.run(action='elements', observation_mode='text')
        self.evaluate('document.body.insertAdjacentHTML("afterbegin", \'<a href="https://example.org/">Other</a>\')')
        clicked = self.control(observed, candidate_index=1)
        self.assertTrue(clicked.ok, clicked.reason)
        self.assertEqual(self.evaluate('window.hits'), 1)
        observed = self.runner.run(action='elements', observation_mode='text')
        self.evaluate('document.querySelector("#target").outerHTML=document.querySelector("#target").outerHTML')
        self.assert_not_started(self.control(observed, candidate_index=2))
        self.assertEqual(self.evaluate('window.hits'), 1)

    def test_keyboard_focus_change_and_focused_button_rename_are_rejected(self):
        self.page('<button id="first" onclick="window.hits=1">Send</button><button id="second" onclick="window.hits=2">Other</button>')
        for mutation in ('document.querySelector("#second").focus()', 'document.querySelector("#first").textContent="Delete account"'):
            self.evaluate('document.querySelector("#first").focus()')
            observed = self.runner.run(action='snapshot', observation_mode='text')
            self.evaluate(mutation)
            self.assert_not_started(self.control(observed, action='press', key='Enter'))
        self.assertFalse(self.evaluate('window.hits||0'))

    def test_nested_frame_focus_leaf_is_bound(self):
        self.page('<iframe id="frame" srcdoc="&lt;button id=first onclick=window.hits=1&gt;Send&lt;/button&gt;&lt;button id=second onclick=window.hits=2&gt;Other&lt;/button&gt;"></iframe>')
        self.evaluate('document.querySelector("#frame").contentDocument.querySelector("#first").focus()')
        observed = self.runner.run(action='snapshot', observation_mode='text')
        self.evaluate('document.querySelector("#frame").contentDocument.querySelector("#second").focus()')
        self.assert_not_started(self.control(observed, action='press', key='Enter'))
        self.assertFalse(self.evaluate('document.querySelector("#frame").contentWindow.hits||0'))
        observed = self.runner.run(action='snapshot', observation_mode='text')
        pressed = self.control(observed, action='press', key='Enter')
        self.assertTrue(pressed.ok, pressed.reason)
        self.assertEqual(self.evaluate('document.querySelector("#frame").contentWindow.hits'), 2)

    def test_shadow_target_and_frame_scope_remain_usable(self):
        self.page('<div id="host"></div><iframe id="frame" srcdoc="&lt;input id=field aria-label=Inner&gt;"></iframe><script>host.attachShadow({mode:"open"}).innerHTML=\'<button id="shadow" onclick="window.hits=1">Shadow</button>\'</script>')
        observed = self.runner.run(action='snapshot', observation_mode='text')
        clicked = self.control(observed, selector='#shadow')
        self.assertTrue(clicked.ok, clicked.reason)
        self.assertEqual(self.evaluate('window.hits'), 1)
        framed = self.runner.run(action='snapshot', observation_mode='text', options={'frame_selector':'#frame'})
        filled = self.control(framed, action='fill', selector='#field', text='framed', options={'frame_selector':'#frame'})
        self.assertTrue(filled.ok, filled.reason)
        self.assertEqual(self.evaluate('document.querySelector("#frame").contentDocument.querySelector("#field").value'), 'framed')
        observed = self.runner.run(action='snapshot', observation_mode='text', options={'frame_selector':'#frame'})
        self.evaluate('document.querySelector("#frame").outerHTML=document.querySelector("#frame").outerHTML')
        self.assert_not_started(self.control(observed, action='fill', selector='#field', text='wrong', options={'frame_selector':'#frame'}))

    def test_batch_does_not_adopt_replacement_target(self):
        observed = self.page('<button id="first" onclick="document.querySelector(\'#second\').outerHTML=document.querySelector(\'#second\').outerHTML">Replace</button><button id="second" onclick="window.hits=1">Second</button>')
        result = self.control(observed, action='run_actions', options={'actions':[
            {'action':'click','selector':'#first'}, {'action':'click','selector':'#second'}]})
        self.assertFalse(result.ok)
        self.assertEqual(result.action_state, 'executed')
        self.assertEqual([step['action_state'] for step in result.step_results], ['executed','not_started'])
        self.assertEqual(result.reason, 'batch_target_not_observed_or_replaced')
        self.assertFalse(self.evaluate('window.hits||0'))

    def test_same_url_reload_stops_batch(self):
        html = '<button id="reload" onclick="location.reload()">Reload</button><input id="field">'
        self.page('<p>Initialize isolated browser</p>')
        self.runner._submit(lambda: self.runner._page.route('https://example.com/isolated-test',
            lambda route: route.fulfill(body=html, content_type='text/html')))
        observed = self.runner.run(action='navigate', url='https://example.com/isolated-test', observation_mode='text')
        result = self.control(observed, action='run_actions', options={'actions':[
            {'action':'click','selector':'#reload'}, {'action':'fill','selector':'#field','text':'wrong'}]})
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, 'batch_stopped_for_new_observation')
        self.assertEqual(len(result.step_results), 1)
        self.assertEqual(self.evaluate('document.querySelector("#field").value'), '')

    def test_signatures_do_not_retain_field_values(self):
        observed = self.page('<textarea aria-label="Secret">SYNTHETIC_VALUE</textarea>')
        record = self.runner.get_observation(observed.observation_id)
        self.assertNotIn('SYNTHETIC_VALUE', str(record.target_bindings))
        self.assertTrue(all(len(value['signature']) == 64 for value in record.target_bindings.values()))

    def test_focused_accessible_name_sources_are_rechecked(self):
        for html, mutation in (
            ('<button id="target" title="Safe" onclick="window.hits=1"></button>', 'target.title="Danger"'),
            ('<button id="target" onclick="window.hits=1"><img alt="Safe"></button>', 'target.querySelector("img").alt="Danger"'),
        ):
            with self.subTest(html=html):
                self.page(html)
                self.evaluate('document.querySelector("#target").focus()')
                observed = self.runner.run(action='snapshot', observation_mode='text')
                self.evaluate('() => {const target=document.querySelector("#target");' + mutation + '}')
                self.assert_not_started(self.control(observed, action='press', key='Enter'))
                self.assertFalse(self.evaluate('window.hits||0'))

    def test_target_signature_is_from_returned_capture_not_later_state(self):
        original = self.runner._capture_target_evidence
        changed = []

        def capture(page, *args, **kwargs):
            if not changed:
                page.evaluate('document.querySelector("#target").value="beta"')
                changed.append(True)
            return original(page, *args, **kwargs)

        with patch.object(self.runner, '_capture_target_evidence', side_effect=capture):
            observed = self.page('<input id="target" value="alpha" aria-label="Value">')
        self.assertIn('alpha', observed.text)
        self.assert_not_started(self.control(observed, action='fill', selector='#target', text='wrong'))
        self.assertEqual(self.evaluate('document.querySelector("#target").value'), 'beta')

    def test_container_hover_and_scoped_clock_do_not_compare_unrelated_children(self):
        self.page('<section id="scope" aria-label="Player">0<button id="target" onclick="window.hits=1">Pause</button><span id="clock">0</span></section>')
        observed = self.runner.run(action='snapshot', observation_mode='text')
        self.evaluate('document.querySelector("#clock").textContent="later"')
        hovered = self.control(observed, action='hover', selector='#scope')
        self.assertTrue(hovered.ok, hovered.reason)
        scoped = self.runner.run(action='snapshot', observation_mode='text', options={'scope_selector':'#scope'})
        self.evaluate('document.querySelector("#scope").firstChild.nodeValue="new time"')
        clicked = self.control(scoped, selector='#target')
        self.assertTrue(clicked.ok, clicked.reason)
        self.assertEqual(self.evaluate('window.hits'), 1)

    def test_document_focus_escape_ignores_unrelated_direct_text(self):
        observed = self.page('0<span>Time</span>')
        self.evaluate('document.body.firstChild.nodeValue="new time"')
        escaped = self.control(observed, action='press', key='Escape')
        self.assertTrue(escaped.ok, escaped.reason)


if __name__ == '__main__':
    unittest.main()
