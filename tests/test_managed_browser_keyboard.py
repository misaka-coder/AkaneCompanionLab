"""Managed timed input from admission through real headless browser events."""
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
from urllib.parse import quote

from companion_v01.browser.managed.keyboard import timed_press
from companion_v01.browser.managed.runner import ManagedBrowserPageRunner
from companion_v01.tools.handlers.web_browser import BrowserPageToolHandler
from tests.test_browser_page_hybrid_observation import _make_context


class ManagedKeyboardTests(unittest.TestCase):
    def setUp(self):
        self.runner = ManagedBrowserPageRunner(headless=True, timeout_ms=3000)
        self.addCleanup(self.runner.shutdown)
        self.handler = BrowserPageToolHandler(browser_runner=self.runner, approval_checker=lambda **kw: True)
        self.context = _make_context()
        self.runner.set_session_identity(self.context.profile_user_id, self.context.session_id)

    def normalize(self, **args):
        return self.handler.normalize_call({'type': 'browser_page', 'action': 'press', 'key': 'ArrowRight', **args})

    def test_contract_rejects_invalid_gestures_and_personal_backend(self):
        for fields in ({'hold_ms': 0}, {'hold_ms': 2001}, {'hold_ms': True}, {'hold_ms': '2'},
                       {'tap_key': 'Space'}, {'hold_ms': 1, 'tap_key': 'ArrowRight'},
                       {'hold_ms': 1, 'tap_key': 'Control'}, {'hold_ms': 1, 'action': 'click'},
                       {'session_source': 'personal_chrome', 'browser_session_id': 's', 'device_epoch': 'd',
                        'observation_id': 'o', 'hold_ms': 1}):
            with self.subTest(fields=fields):
                self.assertIsNone(self.normalize(**fields))

    def scene(self):
        if not self.runner.is_available():
            self.skipTest('Playwright unavailable')
        html = '''<button id="game">Game</button><button id="other">Other</button><script>
        window.events=[]; for(const type of ['keydown','keyup']) document.addEventListener(type,e=>{
          events.push([e.type,e.code,e.target.id,e.isTrusted,performance.now()]);e.preventDefault();});
        </script>'''
        observed = self.runner.run(action='navigate', url='data:text/html,' + quote(html), observation_mode='text')
        self.assertTrue(observed.ok, observed.reason)
        return observed

    def eval(self, js):
        return self.runner._submit(lambda: self.runner._page.evaluate(js))

    def execute(self, observed, **args):
        call = self.normalize(observation_id=observed.observation_id, observation_mode='text', **args)
        self.assertIsNotNone(call)
        return self.handler.execute(call=call, context=self.context)

    def test_timed_sequence_and_next_short_press(self):
        observed = self.scene()
        result = self.execute(observed, selector='#game', hold_ms=180, tap_key='Space')
        events = self.eval('events')
        self.assertEqual([e[:4] for e in events], [[kind, key, 'game', True] for kind,key in
                         [('keydown','ArrowRight'), ('keydown','Space'), ('keyup','Space'), ('keyup','ArrowRight')]], result.followup_context)
        self.assertGreaterEqual(events[1][4] - events[0][4], 65)
        self.assertGreaterEqual(events[-1][4] - events[0][4], 155)
        observed = self.runner.run(action='snapshot', observation_mode='text')
        self.execute(observed, key='Enter')
        self.assertEqual(self.eval('events.slice(4).map(e=>e.slice(0,3))'),
                         [['keydown','Enter','game'], ['keyup','Enter','game']])

    def test_host_cancel_during_hold_releases_without_tap(self):
        observed = self.scene()
        # The trusted host cancellation check becomes true only after the
        # browser has actually delivered the first event (same owner thread).
        self.context = replace(self.context, cancel_requested=lambda: bool(self.runner._page.evaluate('events.length')))
        result = self.execute(observed, selector='#game', hold_ms=180, tap_key='Space')
        self.assertEqual(self.eval('events.map(e=>e.slice(0,2))'), [['keydown','ArrowRight'], ['keyup','ArrowRight']], result.followup_context)
        self.assertEqual(result.stream_events[-1]['action_state'], 'unknown')

    def test_focus_change_stops_mid_hold_tap(self):
        observed = self.scene()
        self.eval("game.onkeydown=()=>other.focus()")
        result = self.execute(observed, selector='#game', hold_ms=100, tap_key='Space')
        self.assertEqual(self.eval('events.map(e=>e.slice(0,2))'), [['keydown','ArrowRight'], ['keyup','ArrowRight']], result.followup_context)
        self.assertEqual(result.stream_events[-1]['action_state'], 'unknown')

    def test_exception_during_tap_attempt_unwinds_both_keys(self):
        page, handle = Mock(), Mock()
        page.keyboard.down.side_effect = [None, RuntimeError('uncertain delivery')]
        with patch('companion_v01.browser.managed.keyboard.monotonic', side_effect=[0, 0.1]):
            with self.assertRaisesRegex(RuntimeError, 'uncertain delivery'):
                timed_press(page, handle, 'ArrowLeft', 100, 'Space', lambda: False)
        self.assertEqual([c.args for c in page.keyboard.up.call_args_list], [('Space',), ('ArrowLeft',)])

    def test_release_failure_still_unwinds_and_retires_page(self):
        page, handle = Mock(), Mock()
        page.is_closed.return_value = False
        page.keyboard.up.side_effect = [RuntimeError('release uncertain'), None]
        with patch('companion_v01.browser.managed.keyboard.monotonic', side_effect=[0, 0.1]):
            with self.assertRaisesRegex(RuntimeError, 'release uncertain'):
                timed_press(page, handle, 'ArrowLeft', 100, 'Space', lambda: False)
        self.assertEqual([c.args for c in page.keyboard.up.call_args_list], [('Space',), ('ArrowLeft',)])
        page.close.assert_called_once_with()
