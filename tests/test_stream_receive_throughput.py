"""Bound durable cancellation reads independently of provider chunk frequency."""
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.requests.cancellation import (
    ModelRequestCancelled, dispatch_model_request,
)


class StreamReceiveThroughputTests(unittest.TestCase):
    def test_many_chunks_do_not_repeat_durable_authority_reads(self):
        with TemporaryDirectory() as temp:
            store = HostJobStore(Path(temp) / 'jobs.db')
            owner = HostJobOwner('owner', 'session')
            def cancelled():
                # Ordinary child controls previously read the Job for both stop
                # and recovery authority on every call, even without recovery.
                store.get('missing', owner=owner)
                store.get('missing', owner=owner)
                return False
            with patch.object(store, 'get', wraps=store.get) as reads, patch(
                    'companion_v01.model_runtime.requests.cancellation.time.monotonic', return_value=10):
                stream = dispatch_model_request(lambda **_: iter(range(500)), {'stream': True}, cancelled)
                try:
                    self.assertEqual(list(stream), list(range(500)))
                finally:
                    stream.close()
            self.assertLessEqual(reads.call_count, 12)

    def test_continuous_chunks_still_poll_control_by_elapsed_time(self):
        clock = [10.0]
        revoked = [False]
        ready = threading.Event()
        def provider():
            ready.wait(2)
            for i in range(100):
                clock[0] += .01
                if i == 10:
                    revoked[0] = True
                yield i
        with patch('companion_v01.model_runtime.requests.cancellation.time.monotonic', side_effect=lambda: clock[0]):
            stream = dispatch_model_request(lambda **_: provider(), {'stream': True}, lambda: revoked[0])
            ready.set()
            seen = []
            try:
                with self.assertRaises(ModelRequestCancelled):
                    for item in stream:
                        seen.append(item)
                self.assertLess(len(seen), 20)
            finally:
                stream.close()

    def test_terminal_never_uses_cached_authority(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                revoked = [False]
                ready = threading.Event()
                def provider():
                    ready.wait(2)
                    yield 'first'
                    revoked[0] = True
                    if fail:
                        raise ValueError('old transport failure')
                with patch('companion_v01.model_runtime.requests.cancellation.time.monotonic', return_value=10):
                    stream = dispatch_model_request(lambda **_: provider(), {'stream': True}, lambda: revoked[0])
                    ready.set()
                    try:
                        with self.assertRaises(ModelRequestCancelled):
                            list(stream)
                    finally:
                        stream.close()

    def test_budget_is_checked_on_every_receive_not_on_control_poll_interval(self):
        checks = []
        stream = dispatch_model_request(lambda **_: iter(range(100)), {'stream': True}, lambda: False,
                                        check_active=lambda: checks.append(1))
        try:
            self.assertEqual(list(stream), list(range(100)))
            self.assertGreaterEqual(len(checks), 100)
        finally:
            stream.close()

    def test_idle_transport_is_cancelled_without_a_new_chunk(self):
        entered, release, revoked = threading.Event(), threading.Event(), threading.Event()
        def provider():
            entered.set()
            release.wait(2)
            yield 'late'
        stream = dispatch_model_request(lambda **_: provider(), {'stream': True}, revoked.is_set)
        try:
            self.assertTrue(entered.wait(1))
            revoked.set()
            started = time.monotonic()
            with self.assertRaises(ModelRequestCancelled):
                next(stream)
            self.assertLess(time.monotonic() - started, .5)
        finally:
            release.set()
            stream.close()


if __name__ == '__main__':
    unittest.main()
