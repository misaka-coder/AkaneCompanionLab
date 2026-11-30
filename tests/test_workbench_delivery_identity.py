"""Workbench file display identity survives progress/final metadata differences."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from companion_v01.channels.desktop.workbench.delivery import build_workbench_reply_sender
from companion_v01.channels.desktop.workbench.service import DesktopWorkbench
from companion_v01.channels.desktop.workbench.sessions import WorkbenchScope
from companion_v01.jobs.store.service import HostJobStore


class WorkbenchDeliveryIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HostJobStore(Path(self.temp.name) / "jobs.sqlite3")
        self.service = SimpleNamespace(store=self.store)
        self.service.record = lambda *args: DesktopWorkbench.record(self.service, *args)
        self.sender = build_workbench_reply_sender(self.service)
        self.context = {"profile": "master", "session": "parent", "character": "cecilia",
                        "_agent_id": "child", "_agent_run_id": "run", "_agent_run_epoch": 1}

    def send(self, artifact, *, progress=False, prior=None, context=None):
        # publish_subagent_progress forwards file intents without stream_event.
        event = None
        return self.sender(delivery_context=context or self.context, text="", deliveries=[artifact],
                           status="succeeded", prior_delivery=prior or {}, stream_event=event)

    def files(self, *, context=None):
        context = context or self.context
        scope = WorkbenchScope(context["profile"], context["session"], context["character"], "")
        return [row for row in self.store.agent_view_events(
            **scope.view_coordinates(context["_agent_id"]))["events"] if row["type"] == "file_ready"]

    def test_progress_metadata_and_normalized_final_create_one_file_card(self):
        progress = self.send({"handle": "gen_001", "source": "tool", "sha256": "abc"}, progress=True)
        final = self.send({"handle": "gen_001", "delivery_mode": "file", "name": ""}, prior=progress)
        self.send({"handle": "gen_001", "delivery_mode": "file", "name": ""}, prior=final)
        # Repeat without any in-memory receipt, e.g. after worker reconstruction.
        self.send({"handle": "gen_001", "delivery_mode": "file", "name": "changed"})
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(self.files()[0]["data"]["sha256"], "abc")
        self.assertEqual(final["status"], "stored_for_display")
        self.assertNotIn("sent", final)
        self.assertEqual(len(final["file_receipts"]), 1)
        self.assertEqual(set(final["seen_files"]), set(final["file_receipts"]))
        self.assertEqual(next(iter(final["file_receipts"].values()))["status"], "stored_for_display")

    def test_final_only_intent_is_stored_without_inventing_delivery(self):
        result = self.send({"handle": "gen_001", "delivery_mode": "both"})
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(result["status"], "stored_for_display")
        self.assertNotIn("queued", result)

    def test_file_storage_failure_is_not_swallowed_and_can_be_retried(self):
        original = self.service.record

        def fail_file(*args):
            if args[4] == "file_ready":
                raise RuntimeError("storage unavailable")
            return original(*args)

        self.service.record = fail_file
        with self.assertRaisesRegex(RuntimeError, "storage unavailable"):
            self.send({"handle": "gen_001"})
        self.assertEqual(self.files(), [])
        self.service.record = original
        self.assertEqual(self.send({"handle": "gen_001"})["status"], "stored_for_display")
        self.assertEqual(len(self.files()), 1)

    def test_same_handle_different_mode_is_a_distinct_display_intent(self):
        self.send({"handle": "gen_001", "delivery_mode": "file"}, progress=True)
        self.send({"handle": "gen_001", "delivery_mode": "voice"})
        self.assertEqual(len(self.files()), 2)

    def test_identical_handles_do_not_share_display_scope_or_run(self):
        self.send({"handle": "gen_001"})
        for field in ("profile", "session", "character", "_agent_id", "_agent_run_id"):
            with self.subTest(field=field):
                context = {**self.context, field: "other"}
                self.send({"handle": "gen_001"}, context=context)
                expected = 2 if field == "_agent_run_id" else 1
                self.assertEqual(len(self.files(context=context)), expected)


if __name__ == "__main__":
    unittest.main()
