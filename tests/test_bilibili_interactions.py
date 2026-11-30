"""Account interaction behavior, including uncertain writes and real SDK boundaries."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tests.test_bilibili_plugin import BV, FakeClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/akane_bilibili/src"))
from akane_bilibili.account import Accounts
from akane_bilibili.client import BilibiliError, SdkClient
from akane_bilibili.interactions import Interactions
from akane_bilibili.ledger import BilibiliStore
from akane_bilibili.library import Library
from akane_bilibili.notifications import Notifications
from akane_bilibili.operations import Operations
from akane_bilibili.reading import Reading
sys.path.pop(0)


class InteractionClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.relation = {"like": False, "coin": 0}
        self.saved = False
        self.attribute = 0
        self.sent_comments = {}
        self.video_relation = AsyncMock(side_effect=lambda *_: dict(self.relation))
        self.user_relation = AsyncMock(side_effect=lambda *_: {"relation": {"attribute": self.attribute}})
        self.favorite_folders = AsyncMock(side_effect=lambda *_: {"count": 1, "list": [
            {"id": 7, "title": "收藏夹", "media_count": 0, "fav_state": int(self.saved)}]})
        self.favorite_videos = AsyncMock(return_value={"medias": [], "info": {"media_count": 0}, "has_more": False})
        self.social_list = AsyncMock(return_value={"list": [], "total": 0})
        self.set_like = AsyncMock(side_effect=self._like)
        self.set_favorite = AsyncMock(side_effect=self._favorite)
        self.set_follow = AsyncMock(side_effect=self._follow)
        self.pay_coins = AsyncMock(side_effect=self._coin)
        self.send_comment = AsyncMock(side_effect=self._comment)
        self.send_comment_for = AsyncMock(side_effect=self._comment_for)
        self.comment_detail = AsyncMock(side_effect=lambda aid, rpid, _: self.sent_comments[rpid])
        self.comment_detail_for = AsyncMock(side_effect=lambda oid, resource_type, rpid, _: self.sent_comments[rpid])
        self.comment_thread = AsyncMock(return_value={"replies": [], "page": {"count": 0}})
        self.comment_thread_for = AsyncMock(side_effect=self._thread_for)
        self.recent_comments = AsyncMock(side_effect=lambda *_: {"replies": list(self.sent_comments.values())})
        self.comments_for = AsyncMock(side_effect=self._comments_for)
        self.dynamic_info = AsyncMock(return_value={"item": {"basic": {"comment_type": 17, "rid_str": "123"},
            "modules": {"module_author": {"mid": "42"},
                        "module_dynamic": {"major": {"type": "MAJOR_TYPE_OPUS"}}}}})
        self.publish_dynamic = AsyncMock(return_value={"dynamic_id": 987654})
        self.change_dynamic = AsyncMock(return_value={})
        self.change_comment = AsyncMock(return_value={})
        self.account_write = AsyncMock(return_value={})
        self.social_action = AsyncMock(return_value={})
        self.danmakus = AsyncMock(return_value=[{"danmaku_id": "9", "text": "弹幕", "at_seconds": 1}])
        self.send_danmaku = AsyncMock(return_value={"dmid": 200})
        self.recall_danmaku = AsyncMock(return_value={})

    def _like(self, bvid, liked, credentials):
        self.relation["like"] = liked
        return {}

    def _favorite(self, bvid, folder_id, saved, credentials):
        self.saved = saved
        return {}

    def _follow(self, uid, followed, credentials):
        self.attribute = 2 if followed else 0
        return {}

    def _coin(self, bvid, coins, credentials):
        self.relation["coin"] += coins
        return {}

    def _comment(self, aid, text, root, parent, mentions, credentials):
        rpid = 100 + len(self.sent_comments)
        self.sent_comments[rpid] = comment_row(rpid, "42", text, root=root, parent=parent)
        return {"rpid": rpid}

    def _comment_for(self, oid, resource_type, text, root, parent, credentials, images=None):
        return self._comment(oid, text, root, parent, {}, credentials)

    async def _thread_for(self, oid, resource_type, root, page, credentials):
        return await self.comment_thread(oid, root, page, credentials)

    async def _comments_for(self, *args):
        return await self.recent_comments(*args)


def comment_row(rpid=80, uid="55", text="网友的评论", *, root=0, parent=0):
    return {"rpid": rpid, "root": root, "parent": parent, "member": {"mid": uid, "uname": "网友"},
            "content": {"message": text}, "ctime": 1000}


class InteractionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = BilibiliStore(self.directory)
        self.scope = json.dumps(["owner", "cecilia"])
        self.store.save_account(self.scope, "42", "小号", {"sessdata": "PRIVATE"})
        self.client = InteractionClient()
        self.accounts = Accounts(self.store, self.client)
        self.library = Library(self.store, self.accounts, self.client)
        self.now = 1000
        self.service = Interactions(self.store, self.accounts, self.client, self.library, clock=lambda: self.now)

    async def test_like_is_desired_state_and_unchanged_does_not_consume_budget(self):
        with patch.dict("akane_bilibili.operations.DAILY_LIMITS", {"like": 1}):
            result = await self.service.like(self.scope, BV, True)
            self.assertEqual(result["status"], "confirmed")
            self.assertTrue(result["observed_after"])
            again = await self.service.like(self.scope, BV, True)
            self.assertEqual(again["status"], "unchanged")
            self.client.set_like.assert_awaited_once()
            denied = await self.service.like(self.scope, BV, False)
            self.assertEqual(denied["reason"], "daily_interaction_limit")
            self.assertTrue(self.client.relation["like"])
        self.assertNotIn("PRIVATE", json.dumps([result, again, denied]))

    async def test_favorite_verifies_own_folder_and_readback(self):
        wrong = await self.service.favorite(self.scope, BV, "999", True)
        self.assertEqual(wrong["reason"], "own_favorite_folder_not_found")
        self.client.set_favorite.assert_not_awaited()
        self.assertEqual((await self.service.favorite(self.scope, BV, "7", True))["status"], "confirmed")
        self.assertEqual((await self.service.favorite(self.scope, BV, "7", True))["status"], "unchanged")
        self.assertEqual((await self.service.favorite(self.scope, BV, "7", False))["status"], "confirmed")
        self.assertEqual(self.client.set_favorite.await_count, 2)

    async def test_follow_does_not_unblock_and_mutual_follow_is_already_followed(self):
        self.client.attribute = 128
        self.assertEqual((await self.service.follow(self.scope, "55", True))["reason"], "target_is_blocked")
        self.client.set_follow.assert_not_awaited()
        self.client.attribute = 6
        self.assertEqual((await self.service.follow(self.scope, "55", True))["status"], "unchanged")
        self.client.attribute = 1
        self.assertEqual((await self.service.follow(self.scope, "55", True))["status"], "unchanged")
        self.assertEqual((await self.service.follow(self.scope, "55", False))["status"], "confirmed")
        self.client.set_follow.assert_awaited_once_with("55", False, {"sessdata": "PRIVATE"})
        with self.assertRaisesRegex(BilibiliError, "cannot_follow_self"):
            await self.service.follow(self.scope, "42", True)

    async def test_coin_reaches_total_and_never_repeats_a_spend(self):
        self.client.relation["coin"] = 1
        result = await self.service.coin(self.scope, BV, 2)
        self.assertEqual(result["status"], "confirmed")
        self.client.pay_coins.assert_awaited_once_with(BV, 1, {"sessdata": "PRIVATE"})
        self.assertEqual((await self.service.coin(self.scope, BV, 2))["status"], "unchanged")
        self.assertEqual((await self.service.coin(self.scope, BV, 1))["status"], "unchanged")

    async def test_coin_access_rejection_is_not_retried_or_charged_to_daily_budget(self):
        self.client.pay_coins.side_effect = BilibiliError("platform_access_rejected",
            details={"operation": "coin_submit", "platform_code": -401})
        result = await self.service.coin(self.scope, BV, 1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "platform_access_rejected")
        self.assertEqual(result["platform_code"], -401)
        self.assertEqual(self.client.relation["coin"], 0)
        self.client.pay_coins.assert_awaited_once()
        with self.store.connect() as db:
            charged = db.execute("SELECT COALESCE(SUM(cost),0) FROM operations "
                "WHERE action='coin' AND state NOT IN ('failed','unchanged')").fetchone()[0]
        self.assertEqual(charged, 0)

    async def test_comments_have_no_local_daily_count_limit_and_keep_receipts(self):
        refs = set()
        for index in range(4):
            result = await self.service.comment(self.scope, BV, f"第{index + 1}条不同的评论", "", [])
            self.assertEqual(result["status"], "confirmed")
            refs.add(result["operation_ref"])
        self.assertEqual(len(refs), 4)
        self.assertEqual(self.client.send_comment_for.await_count, 4)

    async def test_uncertain_write_is_not_retried_and_readback_can_resolve_it(self):
        def lost_response(*args):
            self.client._like(*args)
            raise BilibiliError("bilibili_timeout", retryable=True)
        self.client.set_like.side_effect = lost_response
        result = await self.service.like(self.scope, BV, True)
        self.assertEqual(result["status"], "unknown")
        again = await self.service.like(self.scope, BV, True)
        self.assertEqual(again["operation_ref"], result["operation_ref"])
        self.client.set_like.assert_awaited_once()
        self.assertEqual((await self.service.status(self.scope, result["operation_ref"], True))["status"], "confirmed")
        self.client.set_like.assert_awaited_once()

    async def test_opposite_state_does_not_misreport_reused_unknown_as_the_new_request(self):
        self.client.set_like.side_effect = BilibiliError("bilibili_timeout")
        first = await self.service.like(self.scope, BV, True)
        other = await self.service.like(self.scope, BV, False)
        self.assertEqual(first["operation_ref"], other["operation_ref"])
        self.assertTrue(other["desired"])
        self.assertFalse(other["requested"]["desired"])
        self.client.set_like.assert_awaited_once()

    async def test_platform_rejection_and_read_preparation_timeout_are_definite_failures(self):
        self.client.set_like.side_effect = BilibiliError("platform_rejected", details={"platform_code": -111})
        self.assertEqual((await self.service.like(self.scope, BV, True))["status"], "failed")
        self.client.video_relation.side_effect = BilibiliError("bilibili_timeout")
        self.assertEqual((await self.service.like(self.scope, BV, True))["status"], "failed")
        self.client.set_like.assert_awaited_once()

    async def test_accepted_write_with_failed_readback_keeps_acceptance_and_blocks_resubmit(self):
        self.client.video_relation.side_effect = [{"like": False}, BilibiliError("bilibili_timeout")]
        result = await self.service.like(self.scope, BV, True)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["readback_reason"], "bilibili_timeout")
        again = await self.service.like(self.scope, BV, True)
        self.assertTrue(again["reused"])
        self.client.set_like.assert_awaited_once()

    async def test_two_services_share_account_reservation_and_cancellation_remains_unknown(self):
        entered = asyncio.Event()
        async def stall(*args):
            entered.set()
            await asyncio.Event().wait()
        self.client.set_like.side_effect = stall
        task = asyncio.create_task(self.service.like(self.scope, BV, True))
        await entered.wait()
        second = Interactions(BilibiliStore(self.directory), self.accounts, self.client, self.library, clock=lambda: self.now)
        self.assertEqual((await second.like(self.scope, BV, True))["status"], "running")
        with self.assertRaisesRegex(BilibiliError, "account_operation_busy"):
            await second.follow(self.scope, "55", True)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        result = await second.like(self.scope, BV, True)
        self.assertEqual(result["status"], "unknown")
        self.client.set_like.assert_awaited_once()

    def test_restart_does_not_reset_live_rows_and_expired_submissions_are_never_replayed(self):
        ops = self.service.operations
        preparing, _ = ops.reserve(self.scope, "42", "follow", "55", {"uid": "55", "desired": True})
        restarted = Operations(BilibiliStore(self.directory), clock=lambda: self.now)
        self.assertEqual(restarted.get(self.scope, "42", preparing["ref"])["state"], "running")
        self.now += 121
        self.assertEqual(restarted.get(self.scope, "42", preparing["ref"])["state"], "failed")
        active, _ = ops.reserve(self.scope, "42", "follow", "55", {"uid": "55", "desired": True})
        ops.submitting(active, 1)
        self.now += 121
        self.assertEqual(restarted.get(self.scope, "42", active["ref"])["state"], "unknown")
        same, acquired = restarted.reserve(self.scope, "42", "follow", "55", {"uid": "55", "desired": True})
        self.assertFalse(acquired)
        self.assertEqual(same["ref"], active["ref"])
        with self.assertRaisesRegex(BilibiliError, "operation_unknown"):
            restarted.get("other-scope", "42", active["ref"])

    def test_late_readback_cannot_downgrade_a_confirmed_receipt(self):
        ops = self.service.operations
        row, _ = ops.reserve(self.scope,"42","like",BV,{"bvid":BV,"desired":True})
        row = ops.submitting(row,1)
        accepted = ops.update(row,state="accepted",detail={"platform_accepted":True})
        ops.update(accepted,state="confirmed",detail={"observed_after":True})
        stale = ops.update(accepted,state="accepted",detail={"readback_reason":"bilibili_timeout"})
        self.assertEqual(stale["state"],"confirmed")
        self.assertTrue(stale["detail"]["observed_after"])

    async def test_comments_deduplicate_and_keep_visibility_distinct_from_own_readback(self):
        result = await self.service.comment(self.scope, BV, "樱花很好看。", "", [])
        self.assertEqual(result["status"], "confirmed")
        self.assertTrue(result["authenticated_readback"])
        self.assertEqual(result["public_visibility"], "unverified")
        self.assertEqual(result["recipient_notification"], "unverified")
        reopened = Interactions(BilibiliStore(self.directory), self.accounts, self.client, self.library, clock=lambda: self.now)
        again = await reopened.comment(self.scope, BV, "樱花很好看。", "", [])
        self.assertEqual(again["operation_ref"], result["operation_ref"])
        self.client.send_comment_for.assert_awaited_once()

    async def test_reply_uses_saved_source_and_cannot_cross_account_or_video(self):
        source = comment_row(81, root=80, parent=80)
        ref = self.store.save_comment(self.scope, "42", 123, source)
        result = await self.service.comment(self.scope, BV, "同感。", ref, [])
        self.assertEqual(result["status"], "confirmed")
        self.client.send_comment_for.assert_awaited_once_with(123, 1, "同感。", 80, 81,
            {"sessdata": "PRIVATE"}, images=[])
        with self.assertRaisesRegex(BilibiliError, "reply_source_unknown"):
            self.store.comment_source(self.scope, "43", ref, 123)
        with self.assertRaisesRegex(BilibiliError, "reply_source_unknown"):
            self.store.comment_source(self.scope, "42", ref, 124)

    async def test_same_comment_via_a_different_source_reference_reuses_original_receipt(self):
        notice = {"id":4,"user":{"mid":55,"nickname":"网友"},"item":{"type":"reply","business_id":1,
                  "subject_id":123,"source_id":80,"source_content":"网友的评论"}}
        self.store.save_notifications(self.scope,"42","replies",[notice])
        self.client.sent_comments[80] = comment_row()
        first = await self.service.comment(self.scope,BV,"同感。","notice:replies:4",[])
        ref = self.store.save_comment(self.scope,"42",123,comment_row())
        second = await self.service.comment(self.scope,BV,"同感。",ref,[])
        self.assertEqual(first["operation_ref"],second["operation_ref"])
        self.client.send_comment_for.assert_awaited_once()

    async def test_lost_comment_receipt_is_read_only_reconciled_and_not_found_stays_unknown(self):
        def lost(*args):
            self.client._comment(*args)
            raise BilibiliError("bilibili_transport_failed", retryable=True)
        def lost_typed(oid, resource_type, text, root, parent, credentials, images=None):
            self.client._comment(oid, text, root, parent, {}, credentials)
            raise BilibiliError("bilibili_transport_failed", retryable=True)
        self.client.send_comment_for.side_effect = lost_typed
        first = await self.service.comment(self.scope, BV, "喜欢这个场景。", "", [])
        self.assertEqual(first["status"], "unknown")
        self.assertEqual((await self.service.comment(self.scope, BV, "喜欢这个场景。", "", []))["operation_ref"], first["operation_ref"])
        self.client.recent_comments.return_value = {"replies": []}
        self.client.recent_comments.side_effect = None
        self.assertEqual((await self.service.status(self.scope, first["operation_ref"], True))["status"], "unknown")
        self.client.recent_comments.return_value = {"replies": list(self.client.sent_comments.values())}
        self.assertEqual((await self.service.status(self.scope, first["operation_ref"], True))["status"], "confirmed")
        self.client.send_comment_for.assert_awaited_once()

    async def test_unknown_comment_does_not_adopt_an_old_or_ambiguous_comment(self):
        self.client.send_comment_for.side_effect = BilibiliError("bilibili_timeout")
        first = await self.service.comment(self.scope, BV, "同感。", "", [])
        old = comment_row(90, "42", "同感。")
        old["ctime"] = 900
        self.client.recent_comments.side_effect = None
        self.client.recent_comments.return_value = {"replies": [old]}
        self.assertEqual((await self.service.status(self.scope, first["operation_ref"], True))["status"], "unknown")
        self.client.recent_comments.return_value = {"replies": [comment_row(91,"42","同感。"),comment_row(92,"42","同感。")]}
        self.assertEqual((await self.service.status(self.scope, first["operation_ref"], True))["status"], "unknown")

    async def test_missing_comment_id_is_not_fabricated_and_unverified_mentions_are_not_submitted(self):
        self.client.send_comment_for.side_effect = None
        self.client.send_comment_for.return_value = {}
        result = await self.service.comment(self.scope, BV, "一段评论。", "", [])
        self.assertEqual(result["status"], "unknown")
        with self.assertRaisesRegex(BilibiliError, "mention_unavailable"):
            await self.service.comment(self.scope, BV, "你好", "", ["55"])
        self.client.send_comment_for.assert_awaited_once()

    async def test_notification_reply_verifies_author_and_marks_handled_only_after_acceptance(self):
        notice = {"id": 4, "user": {"mid":55,"nickname":"网友"}, "item": {"type":"reply","business_id":1,
                  "subject_id":123,"source_id":80,"source_content":"网友的评论"}}
        self.store.save_notifications(self.scope,"42","replies",[notice])
        self.client.sent_comments[80] = comment_row()
        self.client.send_comment_for.side_effect = BilibiliError("bilibili_timeout")
        result = await self.service.comment(self.scope,BV,"收到。","notice:replies:4",[])
        self.assertEqual(result["status"],"unknown")
        self.assertEqual(self.store.notification(self.scope,"42","replies","4")["state"],"unread")
        self.client.sent_comments[101] = comment_row(101,"42","收到。",root=80,parent=80)
        self.client.comment_thread.return_value = {"replies":[self.client.sent_comments[101]],"page":{"count":1}}
        self.assertEqual((await self.service.status(self.scope,result["operation_ref"],True))["status"],"confirmed")
        self.assertEqual(self.store.notification(self.scope,"42","replies","4")["state"],"replied")
        notice["id"] = 5
        notice["user"]["mid"] = 999
        self.store.save_notifications(self.scope,"42","replies",[notice])
        with self.assertRaisesRegex(BilibiliError,"notification_comment_mismatch"):
            await self.service.comment(self.scope,BV,"你好。","notice:replies:5",[])

    async def test_notification_skip_is_explicit_and_does_not_erase_replied_state(self):
        self.store.save_notifications(self.scope,"42","mentions",[{"id":3}])
        n = Notifications(self.store,self.accounts,self.client)
        self.assertEqual(n.skip(self.scope,"mentions","3")["processing_state"],"skipped")
        self.store.notification_state(self.scope,"42","mentions","3","replied")
        self.assertEqual(n.skip(self.scope,"mentions","3")["processing_state"],"replied")

    async def test_dynamic_publish_uses_a_stable_request_key_and_rejects_key_reuse_for_other_content(self):
        result = await self.service.publish_dynamic(self.scope, "publish-001", "今天看樱花", [], "", [])
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["dynamic_id"], "987654")
        repeated = await self.service.publish_dynamic(self.scope, "publish-001", "今天看樱花", [], "", [])
        self.assertTrue(repeated["reused"])
        self.client.publish_dynamic.assert_awaited_once()
        with self.assertRaisesRegex(BilibiliError, "operation_key_conflict"):
            await self.service.publish_dynamic(self.scope, "publish-001", "换了内容", [], "", [])

    async def test_unknown_dynamic_publish_cannot_be_retried_with_same_key(self):
        self.client.publish_dynamic.side_effect = BilibiliError("bilibili_timeout", retryable=True)
        first = await self.service.publish_dynamic(self.scope, "publish-002", "动态内容", [], "", [])
        self.assertEqual(first["status"], "unknown")
        repeated = await self.service.publish_dynamic(self.scope, "publish-002", "动态内容", [], "", [])
        self.assertEqual(repeated["operation_ref"], first["operation_ref"])
        self.assertTrue(repeated["reused"])
        self.client.publish_dynamic.assert_awaited_once()

    async def test_dynamic_delete_requires_own_post_and_returns_only_actual_acceptance(self):
        self.client.dynamic_info.return_value["item"]["modules"]["module_author"]["mid"] = "55"
        with self.assertRaisesRegex(BilibiliError, "dynamic_owner_required"):
            await self.service.dynamic_action(self.scope, "123", "delete")
        self.client.change_dynamic.assert_not_awaited()
        self.client.dynamic_info.return_value["item"]["modules"]["module_author"]["mid"] = "42"
        result = await self.service.dynamic_action(self.scope, "123", "delete")
        self.assertEqual(result["status"], "accepted")
        self.assertTrue(result["platform_accepted"])
        self.client.change_dynamic.assert_awaited_once_with("123", "delete", {"sessdata": "PRIVATE"}, text="")

    async def test_dynamic_desired_state_can_be_applied_again_after_reversal(self):
        first = await self.service.dynamic_action(self.scope, "123456", "like")
        reverse = await self.service.dynamic_action(self.scope, "123456", "unlike")
        again = await self.service.dynamic_action(self.scope, "123456", "like")
        self.assertEqual([first["status"], reverse["status"], again["status"]],
                         ["accepted", "accepted", "accepted"])
        self.assertEqual(self.client.change_dynamic.await_count, 3)
        prior = await self.service.status(self.scope, first["operation_ref"], False)
        self.assertEqual(prior["status"], "superseded")

    async def test_comment_resource_stores_image_digests_not_session_handles(self):
        self.client.dynamic_info.return_value = {"item": {"basic": {"comment_type": 17, "rid_str": "123"}}}
        result = await self.service.comment_resource(self.scope, "dynamic", "456", "很喜欢", "", [],
                                                    [b"picture-bytes"])
        self.assertEqual(result["status"], "confirmed")
        row = self.service.operations.get(self.scope, "42", result["operation_ref"])
        self.assertNotIn("opaque-handle", json.dumps(row["request"]))
        self.assertIn("image_digests", row["request"])
        self.client.send_comment_for.assert_awaited_once()

    async def test_comment_delete_is_limited_to_the_authenticated_author(self):
        source = comment_row(80, "55")
        source.update(resource_kind="dynamic", resource_id="456", resource_oid="123", resource_type=17)
        ref = self.store.save_comment(self.scope, "42", 123, source)
        self.client.sent_comments[80] = source
        with self.assertRaisesRegex(BilibiliError, "comment_owner_required"):
            await self.service.comment_action(self.scope, ref, "delete")
        self.client.change_comment.assert_not_awaited()
        self.client.sent_comments[80] = comment_row(80, "42")
        result = await self.service.comment_action(self.scope, ref, "delete")
        self.assertEqual(result["status"], "accepted")
        self.client.change_comment.assert_awaited_once_with(123, 17, 80, "delete", {"sessdata": "PRIVATE"})

    async def test_watch_later_reuses_accepted_write_receipt(self):
        first = await self.service.watch_later(self.scope, BV, "add")
        second = await self.service.watch_later(self.scope, BV, "add")
        self.assertEqual(first["status"], "accepted")
        self.assertTrue(second["reused"])
        self.client.account_write.assert_awaited_once_with("watch_later_add", {"bvid": BV, "action": "add"},
                                                           {"sessdata": "PRIVATE"})

    async def test_favorite_folder_creation_deduplicates_and_move_checks_both_owned_folders(self):
        created = await self.service.favorite_manage(self.scope, "create", title="樱花收藏",
                                                      request_key="folder-001")
        repeated = await self.service.favorite_manage(self.scope, "create", title="樱花收藏",
                                                      request_key="folder-001")
        self.assertTrue(repeated["reused"])
        with self.assertRaisesRegex(BilibiliError, "operation_key_conflict"):
            await self.service.favorite_manage(self.scope, "create", title="别的收藏",
                                                request_key="folder-001")
        self.client.favorite_folders.side_effect = None
        self.client.favorite_folders.return_value = {"count": 2, "list": [
            {"id": 7, "title": "甲", "media_count": 0}, {"id": 8, "title": "乙", "media_count": 0}]}
        moved = await self.service.favorite_manage(self.scope, "move_video", folder_id="7",
                                                    target_folder_id="8", bvid=BV)
        self.assertEqual(moved["status"], "accepted")
        self.client.account_write.assert_any_await("favorite_move_video",
            {"folder_id": "7", "target_folder_id": "8", "title": "", "introduction": "",
             "private": False, "aid": 123, "bvid": BV}, {"sessdata": "PRIVATE"})

    async def test_social_moderation_rejects_self_and_records_one_platform_attempt(self):
        with self.assertRaisesRegex(BilibiliError, "cannot_change_self_relation"):
            await self.service.social_action(self.scope, "42", "block")
        result = await self.service.social_action(self.scope, "55", "block")
        self.assertEqual(result["status"], "accepted")
        self.client.social_action.assert_awaited_once_with("55", "block", {"sessdata": "PRIVATE"})

    async def test_social_relation_can_be_set_again_after_undo(self):
        blocked = await self.service.social_action(self.scope, "55", "block")
        await self.service.social_action(self.scope, "55", "unblock")
        await self.service.social_action(self.scope, "55", "block")
        self.assertEqual(self.client.social_action.await_count, 3)
        self.assertEqual((await self.service.status(self.scope, blocked["operation_ref"], False))["status"],
                         "superseded")

    async def test_danmaku_uses_zero_based_segments_and_reuses_public_send_receipt(self):
        read = await self.service.danmaku(self.scope, "read", BV, 1, segment=0)
        self.assertEqual(read["items"][0]["danmaku_id"], "9")
        self.client.danmakus.assert_awaited_once_with(BV, 1, 0, {"sessdata": "PRIVATE"})

        self.client.video_info.return_value["pages"][0]["duration"] = 12
        sent = await self.service.danmaku(self.scope, "send", BV, 1, text="春天", at_seconds=2,
                                          request_key="spring-danmaku-1")
        repeated = await self.service.danmaku(self.scope, "send", BV, 1, text="春天", at_seconds=2,
                                              request_key="spring-danmaku-1")
        self.assertEqual(sent["status"], "accepted")
        self.assertTrue(repeated["reused"])
        self.client.send_danmaku.assert_awaited_once_with(BV, 1, "春天", 2.0, {"sessdata": "PRIVATE"})

    async def test_danmaku_rejects_negative_segment_before_platform_read(self):
        with self.assertRaisesRegex(BilibiliError, "danmaku_segment_invalid"):
            await self.service.danmaku(self.scope, "read", BV, 1, segment=-1)
        self.client.danmakus.assert_not_awaited()

    async def test_triple_reports_partial_outcomes_without_calling_later_writes(self):
        self.client.set_favorite.side_effect = BilibiliError("platform_rejected",details={"platform_code":-1})
        result = await self.service.triple(self.scope,BV,"7",2)
        self.assertEqual(result["status"],"partial")
        self.assertEqual(result["outcomes"]["like"]["status"],"confirmed")
        self.assertEqual(result["outcomes"]["favorite"]["status"],"failed")
        self.assertEqual(result["remaining_not_submitted"],["coin"])
        self.client.pay_coins.assert_not_awaited()
        self.client.set_favorite.side_effect = self.client._favorite
        self.assertEqual((await self.service.triple(self.scope,BV,"7",2))["status"],"confirmed")
        self.assertEqual((await self.service.triple(self.scope,BV,"7",2))["status"],"confirmed")
        self.client.set_like.assert_awaited_once()
        self.client.pay_coins.assert_awaited_once()

    async def test_library_preserves_pagination_and_saved_text_without_refetch(self):
        folders = await self.library.read(self.scope,"folders","",1,"")
        self.assertIn('"folder_id": "7"',folders["text"])
        self.client.social_list.return_value = {"list":[{"mid":i+1,"uname":"UP","sign":"介绍"*300} for i in range(20)],"total":40}
        result = await self.library.read(self.scope,"following","",1,"")
        self.assertEqual(result["source_metadata"]["next_page"],2)
        self.assertFalse(result["complete"])
        result = await self.library.read(self.scope,"following","",1,result["cursor"])
        self.client.social_list.assert_awaited_once()
        self.assertGreater(result["start_line"],1)
        self.client.favorite_videos.return_value = {"medias":None,"info":{"media_count":0},"has_more":False}
        self.assertEqual((await self.library.read(self.scope,"favorites","7",1,""))["text"],"1: []")
        self.client.social_list.return_value = {"list":[]}
        with self.assertRaisesRegex(BilibiliError,"social_list_response_invalid"):
            await self.library.read(self.scope,"followers","",1,"")

    async def test_comments_read_and_thread_return_durable_reply_sources(self):
        reader = Reading(self.store,self.accounts,self.client)
        source = comment_row()
        self.client.comments.return_value = {"replies":[source],"page":{"count":1}}
        result = await reader.read(self.scope,BV,"comments",1,1,"","")
        self.assertIn('"reply_ref": "bcomment1"',result["text"])
        self.assertEqual(self.store.comment_source(self.scope,"42","bcomment1",123),source)
        self.client.sent_comments[80] = source
        self.client.comment_thread.return_value = {"root":source,"replies":[comment_row(81,root=80,parent=80)],"page":{"count":1}}
        thread = await reader.thread(self.scope,BV,"80",1,"")
        self.assertIn('"reply_ref": "bcomment3"',thread["text"])

    async def test_real_host_dispatches_writes_only_for_owner_and_preserves_failures(self):
        from companion_v01.instances.profiles import PluginSelection
        from companion_v01.plugins.host.runtime import PluginHost
        from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
        from companion_v01.plugins.host_services.storage import InstancePluginStorageService
        from companion_v01.tools.contracts import ToolExecutionContext
        from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
        from tests.support.plugin_host import FakeDistribution, FakeEntryPoint
        from akane_bilibili.plugin import _build_plugin

        with tempfile.TemporaryDirectory() as directory:
            storage = InstancePluginStorageService(Path(directory),"test")
            plugin = _build_plugin(client_factory=lambda: self.client)
            host = PluginHost((PluginSelection("akane.bilibili",True),),
                contribution_policy=TrustedStatefulPluginContributionPolicy(),
                entry_points_provider=lambda:(FakeEntryPoint("akane.bilibili",lambda:plugin,
                    distribution=FakeDistribution(version="0.4.0")),))
            host.bind_plugin_storage_service(storage)
            host.bind_resource_provider(SimpleNamespace(open=lambda *args, **kwargs: None))
            try:
                self.assertEqual((await host.start())["status"],"active")
                # Use the same host-provided private directory, not a shadow account store.
                account_store = BilibiliStore(storage.get_plugin_data_dir("akane.bilibili"))
                account_store.save_account(json.dumps(["master","cecilia"]),"42","小号",{"sessdata":"PRIVATE"})
                handler = PluginCapabilityToolBridge(host,config_base_dir=Path(directory)).build_tool_handlers()["akane.bilibili.bilibili_like"]
                for actor,allowed in (("qq_123",False),("master",True)):
                    context = ToolExecutionContext("qq_group_shared_87","group",1,{},client_mode="qq_text",
                        character_pack_id="cecilia",request_context={"actor_profile_user_id":actor})
                    result = await asyncio.to_thread(handler.execute,call={"type":handler.tool_type,
                        "arguments":{"bvid":BV,"liked":True}},context=context)
                    self.assertEqual(not result.capability_result.is_error,allowed,result)
                    if allowed:
                        self.assertEqual(result.capability_result.content["status"],"confirmed")
                self.client.set_like.assert_awaited_once()
                self.client.dynamic_feed = AsyncMock(return_value={"items": [{"id_str": "123", "modules": {
                    "module_dynamic": {"major": {"draw": None}}}}], "has_more": False, "offset": ""})
                self.client.recommended_videos = AsyncMock(return_value={"item": [{"bvid": BV, "title": "视频"}]})
                for tool, arguments in (
                    ("bilibili_dynamics", {"source": "following"}),
                    ("bilibili_dynamics", {"source": "user", "uid": "55"}),
                    ("bilibili_recommendations", {}),
                    ("bilibili_danmaku", {"action": "read", "bvid": BV, "part": 1}),
                ):
                    reader = PluginCapabilityToolBridge(host, config_base_dir=Path(directory)).build_tool_handlers()[
                        "akane.bilibili." + tool]
                    result = await asyncio.to_thread(reader.execute,
                        call={"type": reader.tool_type, "arguments": arguments}, context=context)
                    self.assertFalse(result.capability_result.is_error, (tool, result))
                    self.assertTrue(result.capability_result.content["items"])
                self.client.set_like.side_effect = BilibiliError("platform_rejected",details={"platform_code":-111})
                result = await asyncio.to_thread(handler.execute,call={"type":handler.tool_type,
                    "arguments":{"bvid":BV,"liked":False}},context=context)
                self.assertTrue(result.capability_result.is_error)
                self.assertEqual(result.capability_result.content["reason"],"platform_rejected")
            finally:
                await host.stop()


@unittest.skipUnless(importlib.util.find_spec("bilibili_api"), "pinned SDK required")
class SdkInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_coin_wire_contract_uses_select_like_and_existing_csrf_transport(self):
        from bilibili_api.utils.network import BiliAPIResponse

        client = SdkClient()
        credentials = {"sessdata": "PRIVATE", "bili_jct": "CSRF", "buvid3": "test", "buvid4": "test"}

        async def respond(**kwargs):
            self.assertEqual(kwargs["url"], "https://api.bilibili.com/x/web-interface/coin/add")
            self.assertEqual(kwargs["method"], "POST")
            self.assertEqual(kwargs["data"]["select_like"], 0)
            self.assertNotIn("like", kwargs["data"])
            self.assertEqual(kwargs["data"]["csrf"], "CSRF")
            self.assertEqual(kwargs["data"]["bvid"], BV)
            self.assertEqual(kwargs["cookies"]["SESSDATA"], "PRIVATE")
            return BiliAPIResponse(200, {"content-type": "application/json"}, {},
                b'{"code":0,"data":{"like":false}}', kwargs["url"])

        transport = SimpleNamespace(request=AsyncMock(side_effect=respond))
        with patch("bilibili_api.utils.network.get_client", return_value=transport):
            for coins in (1, 2):
                result = await client.pay_coins(BV, coins, credentials)
                self.assertEqual(result, {"like": False})
                self.assertEqual(transport.request.call_args.kwargs["data"]["multiply"], coins)
        self.assertEqual(transport.request.await_count, 2)

    async def test_access_rejection_keeps_only_verified_captcha_fact(self):
        from bilibili_api.exceptions import ResponseCodeException

        client = SdkClient()
        for raw in ({"code": -401}, {"code": -401, "data": {"ga_data": {
            "decisions": ["verify_captcha_level2", "PRIVATE"],
            "decision_ctx": {"ip": "PRIVATE", "v_voucher": "PRIVATE"}}}}):
            async def rejected():
                raise ResponseCodeException(-401, "PRIVATE", raw)
            with self.assertRaisesRegex(BilibiliError, "platform_access_rejected") as caught:
                await client._request(rejected(), operation="coin_submit")
            error = caught.exception
            self.assertEqual(error.details["platform_code"], -401)
            self.assertEqual(error.details["operation"], "coin_submit")
            self.assertEqual(error.details.get("platform_verification_required"), True if "data" in raw else None)
            self.assertFalse(error.retryable)
            self.assertNotIn("PRIVATE", str(error.details))

    async def test_sdk_synthesized_missing_code_does_not_prove_platform_rejection(self):
        from bilibili_api.exceptions import ResponseCodeException
        c = SdkClient()
        async def malformed():
            raise ResponseCodeException(-1,"PRIVATE diagnostic",{"data":{"rpid":100}})
        with self.assertRaisesRegex(BilibiliError,"bilibili_protocol_failed") as caught:
            await c._request(malformed(),operation="comment_submit")
        self.assertNotIn("platform_code",caught.exception.details)
        self.assertNotIn("PRIVATE",str(caught.exception.details))

    async def test_pinned_sdk_write_signatures_and_no_implicit_extra_actions(self):
        from bilibili_api import favorite_list, user, video, comment
        c = SdkClient()
        credentials = {"sessdata":"PRIVATE","bili_jct":"CSRF"}
        with patch.object(video.Video,"like",AsyncMock(return_value={})) as call:
            await c.set_like(BV,False,credentials)
            call.assert_awaited_once_with(False)
        with patch.object(video.Video,"set_favorite",AsyncMock(return_value={})) as call:
            await c.set_favorite(BV,7,False,credentials)
            call.assert_awaited_once_with(add_media_ids=[],del_media_ids=[7])
        with patch.object(user.User,"modify_relation",AsyncMock(return_value={})) as call:
            await c.set_follow("55",True,credentials)
            call.assert_awaited_once_with(user.RelationType.SUBSCRIBE)
        with patch.object(comment,"send_comment",AsyncMock(return_value={"rpid":1})) as call:
            await c.send_comment(123,"正文",80,81,{},credentials)
            self.assertEqual(call.call_args.args,("正文",123,comment.CommentResourceType.VIDEO))
            self.assertEqual(call.call_args.kwargs["root"],80)
            self.assertEqual(call.call_args.kwargs["parent"],81)
        with patch.object(favorite_list,"get_video_favorite_list",AsyncMock(return_value={})) as call:
            await c.favorite_folders("42",BV,credentials)
            self.assertEqual(call.call_args.args,(42,))
            self.assertEqual(call.call_args.kwargs["video"].get_bvid(),BV)

    async def test_comment_detail_uses_root_parameter_and_checks_returned_identity(self):
        from bilibili_api.utils.network import BiliAPIResponse
        c = SdkClient()
        async def respond(**kwargs):
            self.assertEqual(kwargs["params"]["root"],80)
            self.assertNotIn("rpid",kwargs["params"])
            return BiliAPIResponse(200,{"content-type":"application/json"},{},
                json.dumps({"code":0,"data":{"root":comment_row()}}).encode(),kwargs["url"])
        transport = type("Transport",(),{"request":AsyncMock(side_effect=respond)})()
        with patch("bilibili_api.utils.network.get_client",return_value=transport):
            self.assertEqual((await c.comment_detail(123,80,{"sessdata":"PRIVATE", "buvid3":"test", "buvid4":"test"}))["rpid"],80)
