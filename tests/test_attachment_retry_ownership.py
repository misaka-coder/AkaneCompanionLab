"""Managed attachment retry ownership regression tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from companion_v01.materials.ingest.service import AttachmentIngestService
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.store import MemoryStore


class AttachmentRetryOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = MemoryStore(self.root / "db")
        self.base = self.root / "attachments"
        self.legacy = self.root / "legacy"
        self.legacy.mkdir()
        self.inbox = AttachmentInboxService(
            store=self.store, base_dir=self.base, legacy_base_dirs=[self.legacy],
        )
        self.ingest = AttachmentIngestService(
            store=self.store, base_dir=self.base, legacy_base_dirs=[self.legacy],
            attachment_service=self.inbox, vision_service=None,
        )

    def tearDown(self):
        self.ingest.background_tasks.close(timeout=5)
        self.temporary.cleanup()

    def _get(self, item):
        return self.store.get_attachment_inbox_item(
            profile_user_id="user", session_id="session", attachment_id=item["attachment_id"],
        )

    def _retry(self, item, timestamp):
        result = self.ingest.retry_attachment(
            profile_user_id="user", session_id="session",
            target=item["attachment_handle"], timestamp=timestamp,
        )
        self.assertEqual(result["retry_source"], "managed_copy")
        self.assertTrue(self.ingest.background_tasks.wait_idle(lane="attachment", timeout=5))
        return self._get(item)

    def test_repeated_post_copy_failures_and_success_keep_one_owned_file(self):
        original = self.root / "source.txt"
        original.write_text("original source bytes", encoding="utf-8")
        with patch.object(self.ingest, "_build_file_card", side_effect=RuntimeError("parser failed")):
            item = self.ingest.ingest_local_file(
                profile_user_id="user", session_id="session", source_path=original, timestamp=100,
            )
            self.assertEqual(item["status"], "failed")
            path = self.inbox.resolve_storage_path(item)
            relpath = item["storage_relpath"]
            for timestamp in range(101, 105):
                item = self._retry(item, timestamp)
                self.assertEqual(item["status"], "failed")
                self.assertEqual(item["storage_relpath"], relpath)
                self.assertEqual(self.inbox.resolve_storage_path(item), path)
                self.assertEqual(path.read_bytes(), original.read_bytes())
                self.assertEqual([p for p in self.base.rglob("*") if p.is_file()], [path])
        ready = self._retry(item, 110)
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["storage_relpath"], relpath)
        # Hiding/cancelling the material without delete_storage never removes bytes.
        self.inbox.clear_focus(profile_user_id="user", session_id="session",
                               target=item["attachment_handle"], delete_storage=False, timestamp=120)
        self.assertEqual(path.read_bytes(), original.read_bytes())
        # The existing explicit cleanup can still delete the one owned copy.
        purged, failures, _ = self.inbox.finish_cleanup([ready], delete_storage=True)
        self.assertEqual(purged, [item["attachment_handle"]])
        self.assertEqual(failures, [])
        self.assertFalse(path.exists())
        self.assertTrue(original.exists())

    def test_legacy_copy_is_reused_and_remains_resolvable(self):
        source = self.legacy / "old.txt"
        source.write_text("legacy bytes", encoding="utf-8")
        item = self.store.add_attachment_inbox_item(
            profile_user_id="user", session_id="session", kind="file", status="failed",
            origin_name="old.txt", storage_relpath="old.txt", timestamp=100,
        )
        with patch.object(self.ingest, "_build_file_card", side_effect=RuntimeError("parser failed")):
            for timestamp in (101, 102):
                item = self._retry(item, timestamp)
                self.assertEqual(self.inbox.resolve_storage_path(item), source)
                self.assertEqual(source.read_text(encoding="utf-8"), "legacy bytes")
                self.assertEqual([p for p in self.base.rglob("*") if p.is_file()], [])

    def test_importing_another_material_still_creates_an_independent_copy(self):
        source = self.base / "existing.txt"
        source.write_text("owned by another material", encoding="utf-8")
        imported = self.ingest.ingest_local_file(
            profile_user_id="user", session_id="session", source_path=source, timestamp=100,
        )
        path = self.inbox.resolve_storage_path(imported)
        self.assertNotEqual(path, source)
        self.assertEqual(path.read_bytes(), source.read_bytes())

    def test_escape_locator_is_not_reused_as_managed_copy(self):
        source = self.root / "external.txt"
        source.write_text("external", encoding="utf-8")
        item = self.store.add_attachment_inbox_item(
            profile_user_id="user", session_id="session", status="failed", kind="file",
            origin_name="external.txt", storage_relpath="../external.txt", timestamp=100,
        )
        self.assertIsNone(self.ingest._resolve_managed_retry_source(item))
        materialized = self.ingest._materialize_attachment_file(
            item=item, payload={}, trusted_local_source=source,
        )
        self.assertNotEqual(materialized, source)
        self.assertTrue(materialized.is_relative_to(self.base))
        self.assertEqual(materialized.read_bytes(), source.read_bytes())


if __name__ == "__main__":
    unittest.main()
