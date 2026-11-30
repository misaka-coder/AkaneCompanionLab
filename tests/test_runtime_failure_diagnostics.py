"""Type-only failure provenance and request-local correlation, without network."""
import hashlib
import threading
import unittest
from unittest.mock import patch

from companion_v01.model_runtime.diagnostics.metrics import RuntimeMetricsMixin


class RuntimeFailureDiagnosticsTests(unittest.TestCase):
    def runtime(self):
        runtime = RuntimeMetricsMixin()
        runtime._last_error_lock = threading.RLock()
        runtime._last_error = {}
        return runtime

    def capture(self, runtime, exc, **kwargs):
        with patch('companion_v01.model_runtime.diagnostics.metrics.logger.warning') as warning:
            runtime._capture_runtime_error(exc, phase='stream_chat_json', **kwargs)
        fmt, *args = warning.call_args.args
        return fmt % tuple(args)

    def test_cause_types_only_never_render_cause_body(self):
        class UnprintableCause(Exception):
            def __str__(self):
                raise AssertionError('cause must not be rendered')
        cause = UnprintableCause('https://private.example/?api_key=hidden-secret')
        error = RuntimeError('Connection error.')
        error.__cause__ = cause
        text = self.capture(self.runtime(), error)
        self.assertIn('builtins.RuntimeError -> ', text)
        self.assertIn('UnprintableCause', text)
        self.assertNotIn('private.example', text)
        self.assertNotIn('hidden-secret', text)

    def test_explicit_cause_context_and_suppression(self):
        error = RuntimeError('outer')
        error.__context__ = ValueError('context secret')
        chain = RuntimeMetricsMixin._exception_type_chain
        self.assertEqual(chain(error), 'builtins.RuntimeError -> builtins.ValueError')
        error.__suppress_context__ = True
        self.assertEqual(chain(error), 'builtins.RuntimeError')
        error.__cause__ = OSError('cause secret')
        self.assertEqual(chain(error), 'builtins.RuntimeError -> builtins.OSError')

    def test_cycle_and_depth_are_bounded(self):
        error = RuntimeError('outer')
        error.__cause__ = error
        self.assertEqual(RuntimeMetricsMixin._exception_type_chain(error), 'builtins.RuntimeError -> [cycle]')
        tail = error = RuntimeError('outer')
        for _ in range(20):
            tail.__cause__ = RuntimeError('never log this')
            tail = tail.__cause__
        chain = RuntimeMetricsMixin._exception_type_chain(error)
        self.assertEqual(chain.count('builtins.RuntimeError'), 8)
        self.assertTrue(chain.endswith('[truncated]'))

    def test_reject_untrusted_type_metadata(self):
        hostile = type('Bad\nhttps://private.example', (Exception,), {'__module__': 'secret/url'})
        error = RuntimeError('outer')
        error.__cause__ = hostile('secret')
        text = self.capture(self.runtime(), error)
        self.assertIn('[invalid_type]', text)
        self.assertNotIn('private.example', text)
        self.assertNotIn('secret/url', text)

    def test_scoped_correlation_reuses_observer_id(self):
        key = 'chat:final:4de304074ed507319fa6'
        request_id = 'a' * 32
        runtime = self.runtime()
        text = self.capture(runtime, RuntimeError('Connection error.'),
                            prompt_cache_key=key, request_id=request_id)
        self.assertIn('scope=' + key, text)
        self.assertIn('scope_hash=' + hashlib.sha256(key.encode()).hexdigest()[:20], text)
        self.assertIn('request_id=' + request_id, text)
        self.assertEqual(set(runtime.snapshot_last_error()), {'phase', 'type', 'message'})

    def test_private_keys_and_invalid_ids_are_not_logged_raw(self):
        key = 'private-session https://example.test/?api_key=never-log'
        text = self.capture(self.runtime(), RuntimeError('Connection error.'),
                            prompt_cache_key=key, request_id='bad\nBearer private-token')
        self.assertIn('scope=none', text)
        self.assertIn('request_id=none', text)
        self.assertIn(hashlib.sha256(key.encode()).hexdigest()[:20], text)
        for secret in ('example.test', 'never-log', 'private-token', 'private-session'):
            self.assertNotIn(secret, text)

    def test_redaction_and_request_local_detail_survive_shared_slot_overwrite(self):
        runtime = self.runtime()
        record = runtime._record_error_detail
        def overwrite(exc, **kwargs):
            detail = record(exc, **kwargs)
            runtime._last_error = {'phase': 'other_request', 'type': 'OtherError', 'message': 'other'}
            return detail
        runtime._record_error_detail = overwrite
        text = self.capture(runtime, RuntimeError('api_key=sk-testsecret'))
        self.assertIn('phase=stream_chat_json', text)
        self.assertIn('type=RuntimeError', text)
        self.assertNotIn('other_request', text)
        self.assertNotIn('sk-testsecret', text)
        self.assertIn('[redacted]', text)

    def test_missing_observer_or_cache_key_remains_explicit(self):
        text = self.capture(self.runtime(), RuntimeError('error'))
        self.assertIn('scope=none scope_hash=none request_id=none', text)


if __name__ == '__main__':
    unittest.main()
