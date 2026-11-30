"""The workbench polls these lookups hard, so they must stay index-backed.

Regression guard for the 2026-11-17 latency fix: both queries used to scan every row
in their scope (measured 230 ms and 292 ms per call on a live store) because the only
usable index stopped before the filtering columns.
"""
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore

SUBAGENT_SQL = (
    "SELECT * FROM host_jobs WHERE capability_source IN ('subagent', 'subagent_session') "
    "AND profile_user_id = ? AND session_id = ? AND character_pack_id = ? AND channel = ? "
    "AND json_extract(payload_json, '$.child_session_id') = ? ORDER BY sequence DESC LIMIT 1"
)
RUN_EVENT_SQL = (
    "SELECT data_json FROM agent_view_events "
    "WHERE profile=? AND session=? AND character=? AND channel=? AND agent=? AND run=? "
    "AND (?='' OR event_key=?) AND kind=? ORDER BY sequence DESC LIMIT 1"
)
INDEX_NAMES = ("idx_host_jobs_subagent_lookup", "idx_agent_view_run_scope")


class LookupIndexTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "jobs.db"
        self.store = HostJobStore(self.path)

    def tearDown(self):
        self._dir.cleanup()

    def _plan(self, sql, args):
        connection = sqlite3.connect(self.path)
        try:
            return " ".join(str(row[3]) for row in connection.execute("EXPLAIN QUERY PLAN " + sql, args))
        finally:
            connection.close()

    def _index_names(self):
        connection = sqlite3.connect(self.path)
        try:
            return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        finally:
            connection.close()

    def test_subagent_lookup_seeks_instead_of_scanning(self):
        plan = self._plan(SUBAGENT_SQL, ("p", "s", "", "desktop_pet", "a"))
        self.assertIn("idx_host_jobs_subagent_lookup", plan)
        self.assertNotIn("TEMP B-TREE", plan.upper())

    def test_project_binding_reads_a_single_row_in_exact_scope(self):
        owner = HostJobOwner("p", "s")

        def register(tag, *, profile=owner, character="cecilia", channel="desktop_pet", source="subagent_session"):
            result = self.store.create(owner=profile, character_pack_id=character, channel=channel,
                capability_source=source, capability_id="working", idempotency_key=tag, argument_fingerprint=tag,
                payload={"child_session_id": "child", "working_directory": tag})
            self.assertTrue(result["ok"], result)

        register("older", source="subagent")
        register("new-head")
        register("other-character", character="reimu")
        register("other-channel", channel="qq_text")
        register("other-owner", profile=HostJobOwner("other", "s"))
        register("other-session", profile=HostJobOwner("p", "other"))

        statements = []
        connect = self.store._connect

        @contextmanager
        def traced_connect():
            with connect() as connection:
                connection.set_trace_callback(statements.append)
                yield connection

        with patch.object(self.store, "_connect", traced_connect), \
             patch.object(self.store, "_row_to_job", side_effect=AssertionError("full job decode")):
            binding = self.store.rebind_subagent_project_state("child", owner=owner,
                character_pack_id="cecilia", channel="desktop_pet")
        self.assertEqual(binding, {"project_id": "", "working_directory": "new-head"})
        selects = [sql for sql in statements if sql.strip().upper().startswith("SELECT")]
        self.assertEqual(len(selects), 1)
        self.assertTrue(selects[0].endswith("ORDER BY sequence DESC LIMIT 1"))
        plan = self._plan(selects[0], ())
        self.assertIn("idx_host_jobs_subagent_lookup", plan)
        self.assertNotIn("TEMP B-TREE", plan.upper())
        self.assertEqual(self.store.rebind_subagent_project_state("missing", owner=owner,
            character_pack_id="cecilia", channel="desktop_pet"), {})

    def test_running_subagent_probe_keeps_scope_head_and_visibility_rules(self):
        scope = {"owner": HostJobOwner("p", "s"), "character_pack_id": "cecilia", "channel": "desktop_pet"}

        def register(tag, *, agent, status="queued", source="subagent", flags=(), **overrides):
            payload = {"child_session_id": agent, **dict(flags)}
            created = self.store.create(**(scope | overrides), capability_source=source, capability_id="working",
                idempotency_key=tag, argument_fingerprint=tag, payload=payload)
            self.assertTrue(created["ok"], created)
            with self.store._connect() as connection:
                connection.execute("UPDATE host_jobs SET status=? WHERE job_id=?", (status, created["job_id"]))
            return created["job_id"]

        register("activity-origin", agent="activity-origin", flags={"origin": "activity"})
        register("activity-kind", agent="activity-kind", flags={"execution_context": {"activity_kind": "review"}})
        register("other-channel", agent="other-channel", channel="qq_text")
        register("other-role", agent="other-role", character_pack_id="reimu")
        register("other-owner", agent="other-owner", owner=HostJobOwner("other", "s"))
        register("other-session", agent="other-session", owner=HostJobOwner("p", "other"))
        register("session-only", agent="session-only", source="subagent_session")
        register("paused", agent="paused", status="paused")
        removed = register("removed", agent="removed")
        deleting = register("deleting", agent="deleting")
        with self.store._connect() as connection:
            connection.execute("UPDATE host_jobs SET subagent_deleted_at=1 WHERE job_id=?", (removed,))
            connection.execute("UPDATE host_jobs SET subagent_deleting=1 WHERE job_id=?", (deleting,))
        self.assertFalse(self.store.has_running_subagent(**scope))

        register("active", agent="active")
        self.store.set_agent_view_preference(**scope, agent_id="active", archived=True)
        with patch.object(self.store, "list_subagents", side_effect=AssertionError("rendered collection")), \
             patch.object(self.store, "_row_to_job", side_effect=AssertionError("job decode")):
            self.assertTrue(self.store.has_running_subagent(**scope))
            self.assertFalse(self.store.has_running_subagent(**scope, exclude_agent_id="active"))
        register("latest", agent="active", status="failed")
        self.assertFalse(self.store.has_running_subagent(**scope))
        register("latest-running", agent="active", status="running")
        self.assertTrue(self.store.has_running_subagent(**scope))

    def test_polling_an_enrolled_view_never_reserves_the_writer(self):
        scope = {"owner": HostJobOwner("p", "s"), "character_pack_id": "cecilia", "channel": "desktop_pet"}
        self.store.set_agent_view_preference(**scope, agent_id="", label="preserve me")
        connect = self.store._connect

        @contextmanager
        def fail_fast_connect():
            with connect() as connection:
                connection.execute("PRAGMA busy_timeout=0")
                yield connection

        holder = sqlite3.connect(self.path)
        try:
            holder.execute("BEGIN IMMEDIATE")
            with patch.object(self.store, "_connect", fail_fast_connect):
                self.store.set_agent_view_preference(**scope, agent_id="")
                with self.assertRaises(sqlite3.OperationalError):
                    self.store.set_agent_view_preference(**scope, agent_id="other")
        finally:
            holder.close()
        self.store.set_agent_view_preference(**scope, agent_id="other")
        preferences = self.store.agent_view_preferences(**scope)
        self.assertEqual(preferences[""], {"label": "preserve me", "archived": False})
        self.assertIn("other", preferences)

    def test_run_event_lookup_seeks_instead_of_scanning(self):
        plan = self._plan(RUN_EVENT_SQL,
                          ("p", "s", "", "desktop_pet", "a", "history", "", "", "history_boundary"))
        self.assertIn("idx_agent_view_run_scope", plan)
        self.assertNotIn("TEMP B-TREE", plan.upper())

    def test_reopening_an_existing_store_keeps_both_indexes(self):
        HostJobStore(self.path)
        names = self._index_names()
        for name in INDEX_NAMES:
            self.assertIn(name, names)


if __name__ == "__main__":
    unittest.main()
