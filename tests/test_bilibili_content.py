"""Typed Bilibili content reads and durable cross-resource comment sources."""

from __future__ import annotations

import json
from io import BytesIO
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/akane_bilibili/src"))
from akane_bilibili.account import Accounts
from akane_bilibili.client_errors import BilibiliError
from akane_bilibili.content import Content
from akane_bilibili.ledger import BilibiliStore
from akane_bilibili.reading import Reading
from akane_bilibili.resources import read_images
sys.path.pop(0)


def comment(rpid=10, *, root=0, parent=0, replies=None):
    return {"rpid": rpid, "root": root, "parent": parent, "ctime": 100,
            "member": {"mid": 55, "uname": "评论者"}, "content": {"message": "正文"},
            "replies": replies or []}


class ContentClient:
    def __init__(self):
        self.dynamic_feed = AsyncMock()
        self.dynamic_info = AsyncMock()
        self.dynamic_reactions = AsyncMock()
        self.comments_for = AsyncMock()
        self.comment_thread_for = AsyncMock()
        self.search_content = AsyncMock()
        self.user_info = AsyncMock()
        self.recommended_videos = AsyncMock()
        self.article_info = AsyncMock()
        self.personal_data = AsyncMock()


class ContentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = BilibiliStore(Path(temporary.name))
        self.scope = json.dumps(["owner", "cecilia"])
        self.store.save_account(self.scope, "42", "小号", {"sessdata": "PRIVATE"})
        self.client = ContentClient()
        self.accounts = Accounts(self.store, self.client)
        self.reading = Reading(self.store, self.accounts, self.client)
        self.content = Content(self.store, self.accounts, self.client, self.reading)

    async def test_dynamic_feed_keeps_the_opaque_user_offset_and_rejects_invalid_follow_offset(self):
        row = {"id_str": "123", "type": "DYNAMIC_TYPE_DRAW", "basic": {"jump_url": "//t.bilibili.com/123"},
               "modules": {"module_author": {"mid": 55, "name": "UP"},
                           "module_dynamic": {"major": {"draw": {"items": [
                               {"src": "//i0.hdslb.com/bfs/test.jpg", "width": 20, "height": 10}]}}}}}
        self.client.dynamic_feed.return_value = {"items": [row], "has_more": True, "offset": "opaque-offset"}
        result = await self.content.dynamics(self.scope, "user", "55", "previous-token")
        self.client.dynamic_feed.assert_awaited_once_with("55", "previous-token", {"sessdata": "PRIVATE"})
        self.assertEqual(result["next_offset"], "opaque-offset")
        self.assertEqual(result["items"][0]["images"][0]["url"], "https://i0.hdslb.com/bfs/test.jpg")
        with self.assertRaisesRegex(BilibiliError, "dynamic_offset_invalid"):
            await self.content.dynamics(self.scope, "following", "", "opaque-offset")
        self.client.dynamic_feed.reset_mock()

    async def test_following_feed_accepts_numeric_platform_offset(self):
        self.client.dynamic_feed.return_value = {"items": [], "has_more": False, "offset": ""}
        await self.content.dynamics(self.scope, "following", "", "123456")
        self.client.dynamic_feed.assert_awaited_once_with("", "123456", {"sessdata": "PRIVATE"})

    async def test_dynamic_feed_accepts_null_optional_media_from_both_sources(self):
        self.client.dynamic_feed.return_value = {"items": [{"id_str": "123", "modules": {
            "module_dynamic": {"major": {"draw": None, "opus": {"pics": None,
                "summary": {"text": "文字动态"}}}}}}], "has_more": False, "offset": ""}
        for source, uid in (("following", ""), ("user", "55")):
            result = await self.content.dynamics(self.scope, source, uid, "")
            self.assertEqual(result["items"][0]["text"], "文字动态")
            self.assertEqual(result["items"][0]["images"], [])
            self.assertEqual(result["items"][0]["dynamic_ref"], "bcontent1")

    async def test_recommendations_use_endpoint_specific_list_and_keep_empty_results(self):
        row = {"bvid": "BV1xx411c7mD", "title": "推荐视频", "owner": {"name": "UP"}}
        for bvid, raw in (("", {"item": [row, {"goto": "ad"}]}), ("BV1xx411c7mD", [row])):
            self.client.recommended_videos.return_value = raw
            result = await self.content.recommendations(self.scope, bvid)
            self.assertEqual(len(result["items"]), 1)
            self.assertEqual(result["items"][0]["author"], "UP")
        self.client.recommended_videos.return_value = {"item": []}
        self.assertEqual((await self.content.recommendations(self.scope, ""))["items"], [])
        self.client.recommended_videos.return_value = {"data": [row]}
        with self.assertRaisesRegex(BilibiliError, "recommendations_response_invalid"):
            await self.content.recommendations(self.scope, "")

    async def test_dynamic_shape_does_not_return_entire_raw_platform_payload(self):
        self.client.dynamic_info.return_value = {"item": {
            "id_str": "123", "basic": {"comment_type": 17, "rid_str": "456"},
            "modules": {"module_author": {"mid": 55, "name": "UP"},
                        "module_dynamic": {"desc": {"text": "分享"}, "private_internal": "not a field"}}}}
        result = await self.content.dynamic(self.scope, "123", "info", 1, "")
        self.assertEqual(result["text"], "分享")
        self.assertNotIn("raw_dynamic", result)

    async def test_dynamic_comment_sources_keep_resource_type_for_replies_and_nested_previews(self):
        nested = comment(11, root=10, parent=10)
        top = comment(10, replies=[nested])
        self.client.dynamic_info.return_value = {"item": {"basic": {"comment_type": 17, "rid_str": "456"}}}
        self.client.comments_for.return_value = {"replies": [top], "page": {"count": 1}}
        result = await self.content.comments(self.scope, "dynamic", "123", 1, "time", "")
        self.assertIn('"content_kind": "dynamic"', result["text"])
        ref = self.store.comment_by_ref(self.scope, "42", "bcomment1")
        self.assertEqual((ref["resource_kind"], ref["resource_type"], ref["resource_oid"]),
                         ("dynamic", 17, "456"))
        nested_ref = ref["replies"][0]
        preview = self.store.comment_by_ref(self.scope, "42", "bcomment2")
        self.assertEqual(preview["resource_type"], 17)
        self.assertNotEqual(nested_ref["rpid"], 10)

    async def test_comment_thread_uses_saved_resource_kind_and_type(self):
        root = comment(10)
        self.store.save_comment(self.scope, "42", 456, {**root, "resource_kind": "article",
            "resource_id": "456", "resource_oid": "456", "resource_type": 12})
        self.client.comment_thread_for.return_value = {"root": root, "replies": [comment(11, root=10, parent=10)],
                                                        "page": {"count": 1}}
        result = await self.content.thread(self.scope, "bcomment1", 2)
        self.client.comment_thread_for.assert_awaited_once_with(456, 12, 10, 2, {"sessdata": "PRIVATE"})
        self.assertEqual(result["content_kind"], "article")
        self.assertEqual(result["comments"][0]["comment_id"], "10")

    async def test_search_and_public_user_reads_reject_bad_response_shapes(self):
        self.client.search_content.return_value = {"result": [{"mid": 55, "uname": "UP", "usign": "简介"}],
                                                   "numResults": 1, "numPages": 1}
        result = await self.content.search(self.scope, "users", "关键词", 1)
        self.assertEqual(result["items"][0]["uid"], "55")
        self.client.user_info.return_value = {"mid": 55, "name": "UP"}
        self.assertEqual((await self.content.user(self.scope, "55", "profile", 1))["data"]["name"], "UP")
        self.client.search_content.return_value = {"result": None, "numPages": 0}
        with self.assertRaisesRegex(BilibiliError, "search_response_invalid"):
            await self.content.search(self.scope, "users", "关键词", 1)

    async def test_article_text_keeps_hyperlinks_and_image_urls_in_line_numbered_snapshot(self):
        self.client.article_info.return_value = {"readInfo": {"title": "标题", "author_name": "作者",
            "content": '<p>' + ("x" * 6000) + '<a href="https://example.com/file.zip">下载</a></p>'
                       '<img src="//i0.hdslb.com/bfs/a.png" alt="示意图">'}}
        result = await self.content.article(self.scope, "1234", "")
        self.assertIn("1: # 标题", result["text"])
        self.assertFalse(result["complete"])
        texts = [result["text"]]
        page = await self.content.article(self.scope, "1234", result["cursor"])
        texts.append(page["text"])
        while not page["complete"]:
            page = await self.content.article(self.scope, "1234", page["cursor"])
            texts.append(page["text"])
        self.assertGreater(page["start_line"], 1)
        full_text = "\n".join(texts)
        self.assertIn("https://example.com/file.zip", full_text)
        self.assertIn("https://i0.hdslb.com/bfs/a.png", full_text)

    async def test_personal_data_uses_platform_cursor_and_text_cursor_without_refetch(self):
        self.client.personal_data.return_value = {"list": [{"title": "看过的内容" + ("x" * 6000)}], "cursor": {"max": 9},
                                                 "has_more": True}
        first = await self.content.account_data(self.scope, "history", {"max": 10}, "")
        self.assertEqual(first["source_metadata"]["next_cursor"], {"max": 9})
        second = await self.content.account_data(self.scope, "history", {"max": 10}, first["cursor"])
        self.assertIn("看过的内容", second["text"])
        self.client.personal_data.assert_awaited_once_with("history", {"max": 10}, {"sessdata": "PRIVATE"})
        with self.assertRaisesRegex(BilibiliError, "account_data_cursor_invalid"):
            await self.content.account_data(self.scope, "history", {"uid": 5}, "")

    async def test_image_inputs_are_read_from_exact_handles_and_validated_before_writes(self):
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (4, 3), color="pink").save(buffer, format="PNG")
        data = buffer.getvalue()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "picture.png"
            path.write_bytes(data)
            resource = SimpleNamespace(ok=True, path=path, file_size=len(data), reason="")
            resources = SimpleNamespace(open=AsyncMock(return_value=resource))
            result = await read_images(SimpleNamespace(resources=resources), ["current-image-handle"])
        self.assertEqual(result, [data])
        resources.open.assert_awaited_once_with("current-image-handle", representation="original")


if __name__ == "__main__":
    unittest.main()
