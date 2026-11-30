from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from companion_v01.agent.completions.request_receipts import request_completion_jobs
from companion_v01.jobs.agent_sessions import invocation_key
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.tools.contracts import AgentSessionScope, ToolExecutionContext
from companion_v01.tools.protocol.references import task_reference


class HostJobReadConnectionScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = Path(self._tmp.name) / "jobs.db"
        self.store = HostJobStore(self.db_path)
        self.owner = HostJobOwner("desktop:master", "desktop_main")

    def _create_terminal_job(
        self,
        *,
        capability_source: str = "tool",
        capability_id: str = "demo_tool",
        idempotency_key: str,
        tool_call_id: str = "",
        payload: dict | None = None,
        result_summary: str = "done",
    ):
        created = self.store.create(
            owner=self.owner,
            character_pack_id="cecilia",
            channel="desktop_pet",
            capability_source=capability_source,
            capability_id=capability_id,
            idempotency_key=idempotency_key,
            argument_fingerprint=idempotency_key,
            payload=payload or {},
            tool_call_id=tool_call_id,
        )
        self.assertTrue(created["ok"], created)
        job_id = created["job_id"]
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE host_jobs SET status = 'succeeded', result_summary = ? WHERE job_id = ?",
                (result_summary, job_id),
            )
        job = self.store.get(job_id, owner=self.owner)
        self.assertIsNotNone(job)
        return job

    def test_lazy_open_skips_sqlite_connect_when_scope_makes_no_queries(self) -> None:
        real_connect = sqlite3.connect
        connect_calls = 0

        def counting_connect(*args, **kwargs):
            nonlocal connect_calls
            connect_calls += 1
            return real_connect(*args, **kwargs)

        with patch("companion_v01.jobs.store.service.sqlite3.connect", side_effect=counting_connect):
            with self.store.read_connection_scope():
                pass
        self.assertEqual(connect_calls, 0)

    def test_query_only_protection_nesting_and_exception_cleanup(self) -> None:
        real_connect = sqlite3.connect
        opened: list[sqlite3.Connection] = []

        def tracking_connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            opened.append(conn)
            return conn

        with patch("companion_v01.jobs.store.service.sqlite3.connect", side_effect=tracking_connect):
            with self.store.read_connection_scope():
                self.assertIsNone(self.store.get("job_missing_1", owner=self.owner))
                with self.store.read_connection_scope():
                    self.assertIsNone(self.store.get("job_missing_2", owner=self.owner))
                    with self.assertRaises(sqlite3.OperationalError):
                        with self.store._read_connect() as conn:
                            conn.execute("DELETE FROM host_jobs")
                # After a sqlite3.Error escapes _read_connect, the handle is closed and cleared;
                # subsequent lookups lazily reopen a fresh handle.
                self.assertIsNone(self.store.get("job_missing_3", owner=self.owner))
        self.assertEqual(getattr(self.store._read_local, "depth", 0), 0)
        self.assertIsNone(getattr(self.store._read_local, "connection", None))
        # Both handles (original + reopened after error) must be closed.
        self.assertEqual(len(opened), 2)
        for conn in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_autocommit_read_scope_sees_concurrent_writes_and_isolates_threads(self) -> None:
        thread_conn_ids: list[int] = []
        barrier = threading.Barrier(2)

        def worker() -> None:
            with self.store.read_connection_scope():
                with self.store._read_connect() as conn:
                    thread_conn_ids.append(id(conn))
                    barrier.wait(timeout=5)
                    self.assertEqual(conn.execute("SELECT 1").fetchone()[0], 1)

        with self.store.read_connection_scope():
            self.assertIsNone(
                self.store.get_by_key(
                    owner=self.owner,
                    capability_source="tool",
                    capability_id="demo_tool",
                    idempotency_key="live-write-key",
                )
            )
            # Interleaved write via independent writer connection must succeed without lock contention
            # and become immediately visible to the open read scope.
            created = self._create_terminal_job(idempotency_key="live-write-key", tool_call_id="call_live")
            found = self.store.get_by_key(
                owner=self.owner,
                capability_source="tool",
                capability_id="demo_tool",
                idempotency_key="live-write-key",
            )
            self.assertIsNotNone(found)
            self.assertEqual(found.job_id, created.job_id)

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(len(thread_conn_ids), 2)
        self.assertNotEqual(thread_conn_ids[0], thread_conn_ids[1])

    def test_request_completion_jobs_reuses_one_connection_across_many_tool_exchanges(self) -> None:
        agent_id = "subagent_demo"
        agent_session_dict = {
            "agent_id": agent_id,
            "label": "demo",
            "parent_profile_user_id": self.owner.profile_user_id,
            "parent_session_id": self.owner.session_id,
            "parent_character_pack_id": "cecilia",
        }
        ref_ctx = ToolExecutionContext(
            profile_user_id=self.owner.profile_user_id,
            session_id=self.owner.session_id,
            character_pack_id="cecilia",
            now_ts=0,
            visual_payload={},
            client_mode="desktop_pet",
            agent_session=AgentSessionScope(**agent_session_dict),
        )
        run_id = "execrun_" + "a" * 32
        exec_job = self._create_terminal_job(
            capability_source="execution",
            capability_id="run_command",
            idempotency_key=run_id,
            payload={"run_id": run_id, "agent_session": agent_session_dict},
        )
        cmd_ref = task_reference(self.store, ref_ctx, run_id)
        boundary_job = self._create_terminal_job(
            capability_source="tool",
            capability_id="bg_tool",
            idempotency_key="bg-1",
            payload={"agent_session": agent_session_dict},
        )

        history: list[dict] = []
        source_groups: list[list[str]] = []
        # 40 ordinary historical tool calls (not in host_jobs) + 1 read_task_output + 1 boundary event.
        for idx in range(40):
            cid = f"call_hist_{idx}"
            history.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": cid,
                            "type": "function",
                            "function": {"name": "project_inspect", "arguments": json.dumps({"action": "read", "n": idx})},
                        }
                    ],
                }
            )
            source_groups.append([f"src_a_{idx}"])
            history.append({"role": "tool", "tool_call_id": cid, "content": f"ok {idx}"})
            source_groups.append([f"src_t_{idx}"])

        history.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_read_cmd",
                        "type": "function",
                        "function": {"name": "read_task_output", "arguments": json.dumps({"task_ref": cmd_ref})},
                    }
                ],
            }
        )
        source_groups.append(["src_cmd_a"])
        history.append(
            {
                "role": "tool",
                "tool_call_id": "call_read_cmd",
                "content": json.dumps({"task_ref": cmd_ref, "task_status": "completed", "exit_code": 0}) + "\nok",
            }
        )
        source_groups.append(["src_cmd_t"])
        history.append({"role": "user", "content": "boundary event text"})
        source_groups.append([f"{boundary_job.completion_event_id}:boundary:turn-1"])

        work = SimpleNamespace(
            key=(self.owner, "cecilia", "desktop_pet", "turn-1"),
            agent_id=agent_id,
            queried=set(),
            offered=set(),
            registry=SimpleNamespace(store=self.store),
        )
        context = {
            "native_tools": [],
            "history_turns": history,
            "memcore_history_start_index": 0,
            "memcore_projection_read": {
                "current_turn_messages": [],
                "history_message_source_ids": source_groups,
            },
        }
        request = {"history_messages": history}
        engine = SimpleNamespace(_sanitize_tool_trace_text=lambda text: text)

        real_connect = sqlite3.connect
        connect_calls = 0

        def counting_connect(*args, **kwargs):
            nonlocal connect_calls
            connect_calls += 1
            return real_connect(*args, **kwargs)

        with patch("companion_v01.jobs.store.service.sqlite3.connect", side_effect=counting_connect):
            matched = request_completion_jobs(engine, work, context, request, reference_context=ref_ctx)

        self.assertEqual(connect_calls, 1)
        self.assertEqual({job.job_id for job in matched}, {exec_job.job_id, boundary_job.job_id})


if __name__ == "__main__":
    unittest.main()
