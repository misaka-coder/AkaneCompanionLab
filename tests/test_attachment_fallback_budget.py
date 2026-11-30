"""Attachment fallback activity index budget regression tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from companion_v01.materials.context.attachments import (
    ACTIVITY_INDEX_CHAR_BUDGET, ACTIVITY_INDEX_ITEM_LIMIT,
)
from companion_v01.materials.inbox.service import AttachmentInboxService
from companion_v01.store import MemoryStore


class AttachmentFallbackBudgetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temporary.name))
        self.inbox = AttachmentInboxService(
            store=self.store, material_trace_recorder=lambda **_: {"ok": False},
        )

    def tearDown(self):
        self.temporary.cleanup()

    def _add(self, index, **overrides):
        return self.store.add_attachment_inbox_item(**{
            "profile_user_id": "user", "session_id": "session", "kind": "file",
            "status": "ready", "origin_name": f"file-{index}.txt", "timestamp": 100 + index,
            **overrides,
        })

    def _context(self, **kwargs):
        return self.inbox.build_activity_prompt_context(
            profile_user_id="user", session_id="session", **kwargs,
        )

    def test_failed_recorder_fallback_has_bounded_queries_and_explicit_overflow(self):
        first = self._add(0)
        for index in range(1, 100):
            self._add(index, status=("ready", "failed", "pending_observation")[index % 3])
        self.inbox.record_material_status(first, event_type="reference", timestamp=300)
        self.assertEqual(self.inbox.activity_prompt_context_lifecycle(), "turn")
        with patch.object(self.store, "list_attachment_inbox_items",
                          wraps=self.store.list_attachment_inbox_items) as listing:
            prompt = self._context()
        self.assertEqual(listing.call_count, 1)
        self.assertEqual(listing.call_args.kwargs["limit"], ACTIVITY_INDEX_ITEM_LIMIT + 1)
        self.assertEqual(prompt.count("- handle="), ACTIVITY_INDEX_ITEM_LIMIT)
        self.assertLessEqual(len(prompt), ACTIVITY_INDEX_CHAR_BUDGET)
        self.assertIn("仍有材料未展开", prompt)
        self.assertIn("read_attachment_section", prompt)
        self.assertIn("handle=file_100 ", prompt)
        self.assertNotIn("handle=file_001 ", prompt)
        self.assertEqual(len(self.store.list_attachment_inbox_items(
            profile_user_id="user", session_id="session", limit=None,
        )), 100)
        # A historical record omitted from the hint is still reachable by handle.
        self.assertEqual(self.inbox.inspect_attachment(
            profile_user_id="user", session_id="session", target="file_001",
        )["item"]["attachment_id"], first["attachment_id"])

    def test_character_budget_truncates_only_complete_records(self):
        # Quote-heavy source labels expand under JSON encoding, exercising the
        # independent character budget before the item budget is exhausted.
        long_label = '"' * 48
        for index in range(ACTIVITY_INDEX_ITEM_LIMIT):
            self._add(index, status="failed", summary_title=long_label,
                      source_message_id=long_label,
                      detail={"qq_sender_label": long_label, "qq_sender_id": long_label,
                              "failure": {"reason": long_label}})
        prompt = self._context()
        self.assertGreater(prompt.count("- handle="), 0)
        self.assertLess(prompt.count("- handle="), ACTIVITY_INDEX_ITEM_LIMIT)
        self.assertLessEqual(len(prompt), ACTIVITY_INDEX_CHAR_BUDGET)
        self.assertIn("仍有材料未展开", prompt)
        for line in prompt.splitlines():
            if line.startswith("- handle="):
                self.assertTrue(line.endswith('"'))

    def test_kind_filter_keeps_older_documents_and_files_beyond_recent_images(self):
        document = self._add(0, kind="document")
        file = self._add(1, kind="file")
        for index in range(2, 75):
            self._add(index, kind="image")
        with patch.object(self.store, "list_attachment_inbox_items",
                          wraps=self.store.list_attachment_inbox_items) as listing:
            prompt = self._context(kind="pdf")
        self.assertEqual({call.kwargs["kind"] for call in listing.call_args_list}, {"document", "file"})
        self.assertTrue(all(call.kwargs["limit"] == ACTIVITY_INDEX_ITEM_LIMIT + 1
                            for call in listing.call_args_list))
        for item in (document, file):
            self.assertIn(f'handle={item["attachment_handle"]} ', prompt)
        self.assertNotIn("kind=image", prompt)
        self.assertNotIn("仍有材料未展开", prompt)

    def test_empty_exact_limit_and_other_scopes(self):
        self.assertEqual(self._context(), "")
        self._add(999, profile_user_id="other")
        self._add(999, session_id="other")
        for index in range(ACTIVITY_INDEX_ITEM_LIMIT):
            self._add(index)
        prompt = self._context()
        self.assertEqual(prompt.count("- handle="), ACTIVITY_INDEX_ITEM_LIMIT)
        self.assertNotIn("仍有材料未展开", prompt)
        self.assertNotIn("file-999.txt", prompt)


if __name__ == "__main__":
    unittest.main()
