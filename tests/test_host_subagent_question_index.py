"""Parent request-boundary reads keep their history and error semantics."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.jobs.store.subagents import _PENDING_SUBAGENT_QUESTIONS_SQL


INDEX = "idx_host_jobs_subagent_question_candidate"
OLD_LOOKUP = (
    "SELECT host_jobs.job_id, q.value AS question_json FROM host_jobs, "
    "json_each(checkpoint_json, '$.agent_questions') AS q "
    "WHERE capability_source = 'subagent' AND profile_user_id = ? AND session_id = ? "
    "AND character_pack_id = ? AND channel = ? "
    "AND subagent_deleted_at = 0 AND subagent_deleting = 0 "
    "AND json_extract(q.value, '$.status') = 'pending' ORDER BY sequence, CAST(q.key AS INTEGER)"
)


class HostSubagentQuestionIndexTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "jobs.db"
        self.store = HostJobStore(self.database)
        self.owner = HostJobOwner("owner", "session")

    def create_job(self, identifier, *, owner=None, character="fixture", channel="desktop_pet", source="subagent"):
        result = self.store.create(
            owner=owner or self.owner, character_pack_id=character, channel=channel,
            capability_source=source, capability_id="spawn_subagent",
            payload={"child_session_id": identifier}, idempotency_key=identifier, argument_fingerprint=identifier,
        )
        self.assertTrue(result["ok"], result)
        return result["job_id"]

    def pending(self, *, owner=None):
        return self.store.pending_subagent_questions(
            owner=owner or self.owner, character_pack_id="fixture", channel="desktop_pet",
        )

    @staticmethod
    def question(identifier, status="pending"):
        return {"message_id": identifier, "status": status, "request": {"message_id": identifier}}

    def test_legacy_migration_uses_index_and_preserves_pending_order_and_scope(self):
        terminal = self.create_job("terminal")
        legacy = self.create_job("legacy-object")
        excluded = [
            self.create_job("other-owner", owner=HostJobOwner("other", "session")),
            self.create_job("other-session", owner=HostJobOwner("owner", "other")),
            self.create_job("other-channel", channel="qq_text"),
            self.create_job("other-character", character="other"),
            self.create_job("not-a-subagent", source="tool"),
        ]
        deleted, deleting = self.create_job("deleted"), self.create_job("deleting")
        absent, empty, null = (self.create_job(name) for name in ("absent", "empty", "null"))
        bad_owner = HostJobOwner("corrupt-owner", "session")
        malformed = self.create_job("legacy-bad", owner=bad_owner)
        args = (self.owner.profile_user_id, self.owner.session_id, "fixture", "desktop_pet")
        # Simulate a pre-index database, including corrupted data SQLite must not
        # parse while creating the index without the validity guard.
        with self.store._connect() as conn:
            conn.execute(f"DROP INDEX {INDEX}")
            checkpoints = {
                terminal: {"agent_questions": [self.question("first"), self.question("seen", "recorded"),
                                               self.question("second")]},
                legacy: {"agent_questions": {"key": self.question("legacy")}},
                absent: {"other": {"agent_questions": [self.question("nested")]}},
                empty: {"agent_questions": []}, null: {"agent_questions": None},
                **{job_id: {"agent_questions": [self.question("outside")]}
                   for job_id in (*excluded, deleted, deleting)},
            }
            conn.executemany("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?",
                             [(json.dumps(checkpoint), job_id) for job_id, checkpoint in checkpoints.items()])
            conn.execute("UPDATE host_jobs SET subagent_deleted_at = 1 WHERE job_id = ?", (deleted,))
            conn.execute("UPDATE host_jobs SET subagent_deleting = 1 WHERE job_id = ?", (deleting,))
            conn.execute("UPDATE host_jobs SET status = 'succeeded' WHERE job_id = ?", (terminal,))
            conn.execute("UPDATE host_jobs SET status = 'cancelled' WHERE job_id = ?", (legacy,))
            conn.execute("UPDATE host_jobs SET checkpoint_json = ? WHERE job_id = ?", ('{"broken":]', malformed))
            original = [(r["job_id"], json.loads(r["question_json"])) for r in conn.execute(OLD_LOOKUP, args)]

        for _ in range(2):  # The same upgrade is safe to call again on startup.
            self.store = HostJobStore(self.database)
            with self.store._connect() as conn:
                plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + _PENDING_SUBAGENT_QUESTIONS_SQL, args)]
            self.assertTrue(any(f"USING INDEX {INDEX} " in line for line in plan), plan)
            pending = self.pending()
            self.assertEqual([(row["job"].job_id, row["question"]) for row in pending], original)
            self.assertEqual([row["question"]["message_id"] for row in pending], ["first", "second", "legacy"])
            self.assertEqual([row["job"].status for row in pending], ["succeeded", "succeeded", "cancelled"])
            with self.assertRaisesRegex(sqlite3.OperationalError, "malformed JSON"):
                self.pending(owner=bad_owner)

    def test_normal_registration_settlement_and_tombstone_refresh_candidate_index(self):
        job_id = self.create_job("child")
        self.assertEqual(self.pending(), [])
        message = {"message_id": "incoming", "actor": "fixture"}
        result = self.store.register_subagent_question("child", owner=self.owner, message=message, run_id=job_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["question"]["request"] for row in self.pending()], [message])
        self.assertTrue(self.store.settle_subagent_question(
            "incoming", owner=self.owner, agent_id="child", status="recorded",
        )["ok"])
        self.assertEqual(self.pending(), [])
        self.assertTrue(self.store.register_subagent_question(
            "child", owner=self.owner, message={"message_id": "next"}, run_id=job_id,
        )["ok"])
        with self.store._connect() as conn:
            conn.execute("UPDATE host_jobs SET subagent_deleting = 1 WHERE job_id = ?", (job_id,))
        self.assertEqual(self.pending(), [])
