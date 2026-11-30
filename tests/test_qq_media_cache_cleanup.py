"""Group cache retention uses real material rows and managed file deletion."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from companion_v01.channels.qq.inbound.attachment_ingest import QQAttachmentIngestService
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.store import MemoryStore


class QueuedRunner:
    def __init__(self):
        self.tasks = []

    def submit(self, **task):
        self.tasks.append(task)


class QQMediaCacheCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / "Inbox"
        self.base.mkdir()
        self.store = MemoryStore(self.root / "db")
        self.events = []
        self.inbox = AttachmentInboxService(
            store=self.store, base_dir=self.base,
            material_trace_recorder=lambda **event: self.events.append(event) or {"ok": True},
        )
        self.runner = QueuedRunner()
        self.ingest = QQAttachmentIngestService(
            base_dir=self.base, store=self.store, attachment_service=self.inbox,
            vision_service=None, background_tasks=self.runner,
        )
        self.now = 2_000_000_000
        self.old = self.now - 15 * 86400

    def media(self, name, **overrides):
        (self.base / name).write_bytes(b"retention-test")
        values = dict(
            profile_user_id="member", session_id="qq_group_shared_123", source="qq",
            kind="image", status="ready", storage_relpath=name,
            detail={"qq_group_id": "123"}, timestamp=self.old,
        )
        values.update(overrides)
        return self.store.add_attachment_inbox_item(**values)

    def test_only_unused_unfocused_group_media_are_removed(self):
        old = self.media("old.png")
        audio = self.media("old.wav", kind="audio")
        self.media("recent.png", timestamp=self.now - 86400)
        self.media("boundary.png", timestamp=self.now - 14 * 86400)
        self.media("private.png", detail={})
        self.media("document.pdf", kind="document")
        self.media("upload.png", source="desktop_pet")
        self.media("pending.png", status="pending_observation")
        focused = self.media("focused.png")
        used = self.media("used.png")
        metadata = self.media("metadata.png")
        self.store.update_attachment_inbox_item(
            profile_user_id="member", session_id=metadata["session_id"],
            attachment_id=metadata["attachment_id"], summary_title="Refreshed metadata", updated_at=self.now,
        )
        self.store.update_attachment_inbox_item(
            profile_user_id="member", session_id=focused["session_id"],
            attachment_id=focused["attachment_id"], focus_rank=1, updated_at=self.old,
        )
        self.store.update_attachment_inbox_item(
            profile_user_id="member", session_id=used["session_id"],
            attachment_id=used["attachment_id"], last_used_at=self.now - 86400,
        )
        result = self.ingest.cleanup_media_cache(14, timestamp=self.now)
        self.assertEqual(result, {"cleared": 3, "purged": 3, "absent": 0, "failures": 0})
        self.assertEqual({p.name for p in self.base.iterdir()}, {
            "recent.png", "boundary.png", "private.png", "document.pdf", "upload.png",
            "pending.png", "focused.png", "used.png",
        })
        for item in (old, audio):
            stored = self.store.get_attachment_inbox_item(
                profile_user_id="member", session_id=item["session_id"], attachment_id=item["attachment_id"],
            )
            self.assertEqual(stored["status"], "cleared")
        self.assertEqual(len(self.events), 3)
        self.assertTrue(all(e["event_type"] == "cleanup" and e["delete_storage"] for e in self.events))
        self.assertEqual(self.ingest.cleanup_media_cache(14, timestamp=self.now)["cleared"], 0)

    def test_unmanaged_source_and_deletion_failure_are_not_reported_as_purged(self):
        self.media("locked.png")
        external = self.root / "outside.png"
        external.write_bytes(b"preserve")
        self.media("placeholder.png", storage_relpath="../outside.png")
        with patch.object(Path, "unlink", side_effect=PermissionError("file in use")):
            result = self.ingest.cleanup_media_cache(14, timestamp=self.now)
        self.assertEqual(result, {"cleared": 2, "purged": 0, "absent": 0, "failures": 2})
        self.assertTrue((self.base / "locked.png").exists())
        self.assertEqual(external.read_bytes(), b"preserve")
        self.assertTrue(all(not event["delete_storage"] for event in self.events))

    def test_cleanup_is_opt_in_and_scheduled_once_per_day_on_group_media(self):
        payload = {"kind": "image", "group_id": "123", "origin_name": "received.png"}
        with patch("config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS", 0):
            self.ingest.ingest_qq_attachments(profile_user_id="member", session_id="group", attachments=[payload])
        self.assertFalse(any(t["lane"] == "attachment_maintenance" for t in self.runner.tasks))
        with patch("config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS", 14), patch(
            "companion_v01.channels.qq.inbound.attachment_ingest.time.monotonic", return_value=100000,
        ):
            for _ in range(2):
                self.ingest.ingest_qq_attachments(profile_user_id="member", session_id="group", attachments=[payload])
        maintenance = [t for t in self.runner.tasks if t["lane"] == "attachment_maintenance"]
        self.assertEqual(len(maintenance), 1)
        self.assertEqual(maintenance[0]["args"], (14,))
        with patch("config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS", 14), patch(
            "companion_v01.channels.qq.inbound.attachment_ingest.time.monotonic", return_value=186401,
        ):
            self.ingest.ingest_qq_attachments(profile_user_id="member", session_id="group", attachments=[payload])
        self.assertEqual(sum(t["lane"] == "attachment_maintenance" for t in self.runner.tasks), 2)

    def test_bound_bot_configuration_controls_retention_independently(self):
        self.ingest.media_cache_retention_days = lambda: 14
        with patch("config.QQ_GROUP_MEDIA_CACHE_RETENTION_DAYS", 0):
            self.ingest.ingest_qq_attachments(
                profile_user_id="member", session_id="group",
                attachments=[{"kind": "audio", "group_id": "123", "origin_name": "voice.wav"}],
            )
        self.assertEqual([task["args"] for task in self.runner.tasks if task["lane"] == "attachment_maintenance"], [(14,)])


if __name__ == "__main__":
    unittest.main()
