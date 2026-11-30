"""Real OpenAI SDK against offline DeepSeek-shaped SSE; no remote service."""
import http.client
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import httpx
import requests
from urllib3.exceptions import ReadTimeoutError

from companion_v01.agent.controls.cancellation import cancellation_scope
from companion_v01.channels.desktop.workbench.branches import WorkbenchBranches
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.jobs.observations import observation_scope
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.model_runtime.failures import stream_transport_kind
from tests import test_model_provider_input_pressure as wire


class Body(httpx.SyncByteStream):
    def __init__(self, read):
        self.read = read

    def __iter__(self):
        yield from self.read()


class StreamDiagnosticsTests(unittest.TestCase):
    def transport(self, read):
        return wire.ProviderInputPressureTests().transport("openai", (200, "text/event-stream", Body(read)),
            host="api.deepseek.com", model="deepseek-chat")

    def test_slow_read_slow_publish_and_suspended_consumer_are_distinct(self):
        now = [0]
        def delay(ms):
            now[0] += ms * 1_000_000

        def read():
            delay(250)
            yield wire.chat_chunk({"reasoning_content": "not-in-diagnostics"})
            yield wire.chat_stream(text="Reply.")

        ends = []
        def sink(kind, data, _text):
            if kind == "model_delta":
                delay(40)
            if kind == "model_end":
                ends.append(data)

        with self.transport(read) as (runtime, args, *_), observation_scope(sink), \
                patch("companion_v01.model_runtime.diagnostics.stream_timing.perf_counter_ns", lambda: now[0]), \
                patch("time.perf_counter_ns", lambda: now[0]):
            stream = runtime.stream_chat_json(**args, plain_output=True, fallback={})
            next(stream)
            delay(5000)
            wire.finish(stream)
        end, = ends
        self.assertEqual(end["status"], "completed")
        self.assertNotIn("failure_kind", end)
        timing = end["stream_timing"]
        self.assertEqual(timing["sdk_next_ms"], 250)
        self.assertEqual(timing["sdk_next_max_ms"], 250)
        self.assertEqual(timing["owner_next_ms"], 250)
        self.assertEqual(timing["consumer_pause_ms"], 5000)
        self.assertEqual(timing["delta_publish_ms"], 80)
        self.assertEqual(timing["local_chunk_ms"], 80)
        self.assertNotIn("not-in-diagnostics", repr(end))

    def test_failed_worker_read_projects_terminal_facts_through_workbench(self):
        for error, expected in [(httpx.ReadTimeout("private detail"), "read_timeout"),
                                (httpx.RemoteProtocolError("private detail"), "stream_interrupted"),
                                (TimeoutError("read timeout incomplete read"), None)]:
            def read():
                yield wire.chat_chunk({"reasoning_content": "visible"})
                raise error

            with self.subTest(error=type(error)), TemporaryDirectory() as tmp, \
                    self.transport(read) as (runtime, args, *_):
                wb = DesktopWorkbench.__new__(DesktopWorkbench)
                wb.engine = Mock()
                wb.engine.store.list_conversation_branches.return_value = []
                wb.sessions = Mock()
                wb.store = HostJobStore(Path(tmp) / "jobs.db")
                wb.branches = WorkbenchBranches(wb)
                scope = WorkbenchScope("owner", "session", "pack", "ref")
                with observation_scope(wb.observer(scope, "agent", "run", epoch=1)), \
                        cancellation_scope(lambda: False), self.assertLogs("akane.local_timing", level="INFO") as logs:
                    result = wire.finish(runtime.stream_chat_json(**args, plain_output=True, fallback={}))
                end, = [e["data"] for e in wb.events(scope, "agent")["events"] if e["type"] == "model_end"]
                self.assertTrue(result.error)
                self.assertEqual(end["status"], "failed")
                self.assertEqual(end.get("failure_kind"), expected)
                self.assertEqual(end["stream_timing"]["sdk_next_calls"], 2)
                self.assertEqual(end["stream_timing"]["chunks"], 1)
                self.assertNotIn("private detail", repr(end))
                self.assertIn("llm_stream_receive", str(logs.output))
                self.assertNotIn("private detail", str(logs.output))

    def test_typed_evidence_only(self):
        for error, expected in [(requests.ConnectionError(ReadTimeoutError(None, None, "")), "read_timeout"),
                (http.client.IncompleteRead(b""), "stream_interrupted"),
                (httpx.ConnectTimeout("read timeout"), None), (httpx.PoolTimeout("read timeout"), None),
                (RuntimeError("incomplete chunked read"), None)]:
            self.assertEqual(stream_transport_kind(error, reading_body=True), expected)
        self.assertIsNone(stream_transport_kind(httpx.RemoteProtocolError(""), reading_body=False))

    def test_header_read_timeout_does_not_fabricate_body_timings(self):
        events = []
        with self.transport(lambda: iter(())) as (runtime, args, *_), \
                patch.object(httpx.MockTransport, "handle_request", side_effect=httpx.ReadTimeout("offline")), \
                observation_scope(lambda *e: events.append(e)):
            wire.finish(runtime.stream_chat_json(**args, fallback={}))
        end, = [data for kind, data, _ in events if kind == "model_end"]
        self.assertEqual((end["status"], end["failure_kind"]), ("failed", "read_timeout"))
        self.assertEqual(end["stream_timing"]["chunks"], 0)
        self.assertIsNone(end["stream_timing"]["sdk_next_ms"])

    def test_closed_while_suspended_is_not_local_work_or_transport_failure(self):
        now, events = [0], []
        with self.transport(lambda: iter([wire.chat_stream(text="Hi.")])) as (runtime, args, *_), \
                patch("companion_v01.model_runtime.diagnostics.stream_timing.perf_counter_ns", lambda: now[0]), \
                observation_scope(lambda *e: events.append(e)):
            gen = runtime.stream_chat_json(**args, plain_output=True, fallback={})
            next(gen)
            now[0] += 2_500_000_000
            gen.close()
        end, = [data for kind, data, _ in events if kind == "model_end"]
        self.assertEqual(end["status"], "cancelled")
        self.assertNotIn("failure_kind", end)
        self.assertEqual(end["stream_timing"]["consumer_pause_ms"], 2500)
        self.assertEqual(end["stream_timing"]["local_chunk_ms"], 0)
