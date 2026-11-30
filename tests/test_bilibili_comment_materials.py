"""Comment evidence must retain images, links and pinned download context."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.test_bilibili_interactions import comment_row, InteractionClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/akane_bilibili/src"))
from akane_bilibili.account import Accounts
from akane_bilibili.client import BilibiliError, SdkClient
from akane_bilibili.comment_materials import comment_materials
from akane_bilibili.ledger import BilibiliStore
from akane_bilibili.reading import Reading
sys.path.pop(0)


class CommentEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = BilibiliStore(Path(directory.name))
        self.scope = '["owner", "cecilia"]'
        self.store.save_account(self.scope, "42", "小号", {"sessdata": "PRIVATE"})
        self.client = InteractionClient()
        self.reading = Reading(self.store, Accounts(self.store, self.client), self.client)

    async def test_pinned_hot_comments_and_nested_pictures_are_preserved_without_duplicates(self):
        from tests.test_bilibili_plugin import BV
        pinned = comment_row(1, text="下载地址：https://example.org/model.zip")
        pictured = comment_row(2)
        pictured["content"]["pictures"] = [{"img_src": "https://i0.hdslb.com/bfs/new_dyn/example.jpg",
                                              "img_width": 800, "img_height": 600}]
        pinned["replies"] = [pictured]
        self.client.comments.return_value = {"top": {"upper": pinned}, "hots": [pinned],
                                             "replies": [pictured], "page": {"count": 1}}
        result = await self.reading.read(self.scope, BV, "comments", 1, 1, "", "")
        text = result["text"]
        while result["cursor"]:
            result = await self.reading.read(self.scope, BV, "comments", 1, 1, "", result["cursor"])
            text += result["text"]
        self.assertIn("https://example.org/model.zip", text)
        self.assertIn('"section": "pinned"', text)
        self.assertIn("example.jpg", text)
        self.assertIn("reply_previews", text)
        self.client.comments.assert_awaited_once()
        entry = self.reading.comment_entry(self.scope, "42", 123, pictured)
        self.assertEqual(len(entry["pictures"]), 1)
        self.assertEqual(self.store.comment_by_ref(self.scope, "42", entry["reply_ref"])["rpid"], 2)
        with self.assertRaisesRegex(BilibiliError, "reply_source_unknown"):
            self.store.comment_by_ref("other-role", "42", entry["reply_ref"])

    def test_platform_jump_links_keep_destination_and_text_links(self):
        media = comment_materials({"message": "原文件 https://example.org/file.zip。", "pictures": None,
            "jump_url": {"b23.tv/test": {"title": "图纸下载", "pc_url": "https://example.net/model"}}})
        self.assertEqual(media["pictures"], [])
        self.assertEqual([row["url"] for row in media["links"]],
                         ["https://example.net/model", "https://example.org/file.zip"])


@unittest.skipUnless(importlib.util.find_spec("bilibili_api"), "pinned SDK required")
class CommentImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_image_bytes_use_public_cdn_without_sending_credentials(self):
        import httpx
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (4, 4), "pink").save(buffer, "PNG")
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=buffer.getvalue()))
        factory = httpx.AsyncClient
        def build(**kwargs):
            return factory(transport=transport, **kwargs)
        client = SdkClient()
        with patch("httpx.AsyncClient", side_effect=build):
            data, format = await client.comment_image("http://i0.hdslb.com/bfs/new_dyn/a.png")
        self.assertEqual(format, "png")
        self.assertEqual(data, buffer.getvalue())

    async def test_external_source_and_html_are_not_imported_as_images(self):
        import httpx
        client = SdkClient()
        with self.assertRaisesRegex(BilibiliError, "comment_image_source_invalid"):
            await client.comment_image("http://127.0.0.1/private")
        factory = httpx.AsyncClient
        with patch("httpx.AsyncClient", side_effect=lambda **kwargs: factory(
                transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"<html>denied</html>")), **kwargs)):
            with self.assertRaisesRegex(BilibiliError, "comment_image_invalid"):
                await client.comment_image("https://i0.hdslb.com/bfs/new_dyn/a.png")

    async def test_failure_reason_survives_request_boundary(self):
        client = SdkClient()
        async def fail():
            raise BilibiliError("comment_image_too_large")
        with self.assertRaisesRegex(BilibiliError, "comment_image_too_large"):
            await client._request(fail())
