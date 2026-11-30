"""Exercise background observations through the real material completion path."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion_v01.engine_services.vision import VisionObservationRouter
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.materials.ingest.service import AttachmentIngestService
from companion_v01.store import MemoryStore
from companion_v01.vision.contracts import VisionTarget
from companion_v01.vision.service import VisionObservationService


class VisionInboxCompletionTests(unittest.TestCase):
    def _exercise_completion(self, *, fail: bool) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "picture.png"
            source.write_bytes(b"offline-analyzer-fixture")
            store = MemoryStore(root / "memory")
            traces = []

            def record(**event):
                traces.append(event)
                return {"ok": True}

            inbox = AttachmentInboxService(store=store, material_trace_recorder=record)
            item = inbox.create_pending(
                profile_user_id="owner", session_id="group",
                source="qq", kind="image", origin_name="picture.png",
                source_message_id="original-message",
                detail={"qq_sender_id": "original-author", "qq_sender_label": "原作者"},
            )
            router = VisionObservationRouter(store=store, attachment_service=inbox)
            completed = threading.Event()
            analyzed = []

            def analyze(target):
                analyzed.append(target)
                if fail:
                    raise RuntimeError("offline-provider-failure")
                return {"summary_title": "窗边白猫", "summary": "一只白猫趴在窗边。"}

            def deliver(target, observation):
                router.handle(target, observation)
                completed.set()

            service = VisionObservationService(
                root / "vision", store=store, config_module=SimpleNamespace(),
                analyze_image_fn=analyze, on_observation_ready=deliver,
            )
            try:
                if fail:
                    with self.assertLogs("akane.vision", level="WARNING"):
                        service.schedule_attachment_image_observation(attachment=item, source_path=source)
                        self.assertTrue(completed.wait(3), "completion callback was not delivered")
                else:
                    service.schedule_attachment_image_observation(attachment=item, source_path=source)
                    self.assertTrue(completed.wait(3), "completion callback was not delivered")
                    reused = service.schedule_attachment_image_observation(attachment=item, source_path=source)
                    self.assertEqual(reused["status"], "ready")
                updated = store.get_attachment_inbox_item(
                    profile_user_id="owner", session_id="group", attachment_id=item["attachment_id"],
                )
                self.assertEqual(updated["status"], "failed" if fail else "ready")
                self.assertEqual(updated["source_message_id"], "original-message")
                self.assertEqual(updated["detail"]["qq_sender_id"], "original-author")
                self.assertEqual(updated["detail"]["qq_sender_label"], "原作者")
                self.assertEqual(len(analyzed), 1)
                self.assertEqual([event["item"]["status"] for event in traces],
                                 ["pending_observation", "failed" if fail else "ready"])
                if fail:
                    self.assertEqual(updated["error_message"], "offline-provider-failure")
                else:
                    self.assertEqual(updated["summary_title"], "窗边白猫")
            finally:
                self.assertTrue(service.close(timeout=3), "observation worker did not shut down")

    def test_ready_background_observation_preserves_source_and_reuses_cache(self):
        self._exercise_completion(fail=False)

    def test_failed_background_observation_records_one_failed_material_transition(self):
        self._exercise_completion(fail=True)

    def test_clear_wins_over_late_background_success_and_failure(self):
        for fail in (False, True):
            for delete_storage in (False, True):
                with self.subTest(fail=fail, delete_storage=delete_storage), tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    root.joinpath("inbox").mkdir()
                    source = root / "inbox" / "picture.png"
                    source.write_bytes(b"offline-image")
                    store = MemoryStore(root / "store")
                    traces = []

                    def record(**event):
                        traces.append(event)
                        return {"ok": True}

                    inbox = AttachmentInboxService(store=store, base_dir=root / "inbox", material_trace_recorder=record)
                    item = inbox.create_pending(profile_user_id="owner", session_id="group", source="upload",
                                                kind="image", storage_relpath="picture.png")
                    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
                    router = VisionObservationRouter(store=store, attachment_service=inbox)

                    def analyze(target):
                        entered.set()
                        if not release.wait(5):
                            raise AssertionError("test did not release analyzer")
                        if fail:
                            raise RuntimeError("offline-provider-failure")
                        return {"summary_title": "late result", "summary": "must not reactivate"}

                    def deliver(target, observation):
                        router.handle(target, observation)
                        completed.set()

                    service = VisionObservationService(root / "vision", store=store, config_module=SimpleNamespace(),
                                                       analyze_image_fn=analyze, on_observation_ready=deliver)
                    try:
                        service.schedule_attachment_image_observation(attachment=item, source_path=source)
                        self.assertTrue(entered.wait(3))
                        result = inbox.clear_focus(profile_user_id="owner", session_id="group",
                                                   targets=[item["attachment_handle"]], delete_storage=delete_storage)
                        self.assertTrue(result["ok"])
                        self.assertEqual(source.exists(), not delete_storage)
                        before = store.get_attachment_inbox_item(profile_user_id="owner", session_id="group",
                                                                 attachment_id=item["attachment_id"])
                        release.set()
                        self.assertTrue(completed.wait(3))
                        after = store.get_attachment_inbox_item(profile_user_id="owner", session_id="group",
                                                                attachment_id=item["attachment_id"])
                        self.assertEqual(after, before)
                        self.assertEqual(after["status"], "cleared")
                        self.assertEqual(after["focus_rank"], 0)
                        self.assertNotIn(item["attachment_handle"], inbox.build_activity_prompt_context(profile_user_id="owner", session_id="group"))
                        self.assertEqual([e["item"]["status"] for e in traces], ["pending_observation", "cleared"])
                    finally:
                        release.set()
                        self.assertTrue(service.close(timeout=3))

    def test_storage_cleanup_can_retry_using_cleared_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = MemoryStore(root / "store")
            inbox = AttachmentInboxService(store=store, base_dir=root)
            source = root / "picture.png"
            source.write_bytes(b"offline-image")
            item = inbox.create_pending(profile_user_id="owner", session_id="group", source="upload",
                                        kind="image", storage_relpath="picture.png")
            cleared = inbox.clear_focus(profile_user_id="owner", session_id="group",
                                        target=item["attachment_handle"], delete_storage=False)
            self.assertTrue(cleared["ok"])
            self.assertTrue(source.exists())
            purged, failures, absent = inbox.finish_cleanup(cleared["cleared"], delete_storage=True)
            self.assertEqual(purged, [item["attachment_handle"]])
            self.assertFalse(failures)
            self.assertFalse(absent)
            self.assertFalse(source.exists())
            purged, failures, absent = inbox.finish_cleanup(cleared["cleared"], delete_storage=True)
            self.assertFalse(purged)
            self.assertFalse(failures)
            self.assertEqual(absent, [item["attachment_handle"]])

    def test_cleared_store_identity_is_terminal_without_affecting_other_focus(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = MemoryStore(Path(temporary) / "store")
            traces = []

            def record(**event):
                traces.append(event)
                return {"ok": True}

            inbox = AttachmentInboxService(store=store, material_trace_recorder=record)
            item = inbox.create_pending(profile_user_id="owner", session_id="group", source="upload", kind="image")
            inbox.clear_focus(profile_user_id="owner", session_id="group", target="all")
            other = inbox.create_pending(profile_user_id="owner", session_id="group", source="upload", kind="image")
            other = inbox.mark_ready(profile_user_id="owner", session_id="group", attachment_id=other["attachment_id"])
            identity = dict(profile_user_id="owner", session_id="group", attachment_id=item["attachment_id"])
            before = store.get_attachment_inbox_item(**identity)
            for status in ("pending_observation", "failed", "ready"):
                self.assertIsNone(store.update_attachment_inbox_item(**identity, status=status))
            self.assertIsNone(store.update_attachment_inbox_item(**identity, detail={"late": True}))
            self.assertIsNone(inbox.mark_ready(**identity))
            target = VisionTarget(observation_type="attachment_image", target_id=item["attachment_id"],
                                  owner_profile_user_id="owner", owner_session_id="group", title="late",
                                  source_path=Path(temporary) / "picture.png", public_path="",
                                  resource_fingerprint="test", prompt_version="v1", hint_text="")
            router = VisionObservationRouter(store=store, attachment_service=None)
            router.handle(target, {"status": "ready", "observation": {"summary": "late"}})
            router.handle(target, {"status": "failed", "error_message": "late failure"})
            trace_count = len(traces)
            ingest = AttachmentIngestService(base_dir=Path(temporary) / "inbox", store=store,
                                             attachment_service=inbox, vision_service=None)
            ingest._mark_image_ready_from_observation(item=item, observation={"status": "failed", "error_message": "late failure"}, timestamp=1)
            self.assertEqual(len(traces), trace_count)
            self.assertEqual(store.get_attachment_inbox_item(**identity), before)
            self.assertEqual(store.get_attachment_inbox_item(profile_user_id="owner", session_id="group",
                                                            attachment_id=other["attachment_id"]), other)
