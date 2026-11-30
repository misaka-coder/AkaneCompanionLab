"""Desired-state interactions and one-submit comments with factual readback."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re

from .client import BilibiliError
from .library import numeric_id
from .messaging import message_page
from .operations import Operations
from .reading import video_id


class Interactions:
    def __init__(self, store, accounts, client, library, *, clock=None):
        self.store, self.accounts, self.client, self.library = store, accounts, client, library
        self.operations = Operations(store, **({"clock": clock} if clock else {}))

    async def like(self, scope: str, bvid: str, liked: bool) -> dict:
        return await self._perform(scope, "like", video_id(bvid), {"bvid": bvid, "desired": liked})

    async def favorite(self, scope: str, bvid: str, folder_id: str, saved: bool) -> dict:
        video_id(bvid)
        folder_id = str(numeric_id(folder_id, "folder_id"))
        return await self._perform(scope, "favorite", f"{bvid}:{folder_id}",
                                   {"bvid": bvid, "folder_id": folder_id, "desired": saved})

    async def follow(self, scope: str, uid: str, followed: bool) -> dict:
        uid = str(numeric_id(uid, "uid"))
        if uid == self.accounts.require(scope)["uid"]:
            raise BilibiliError("cannot_follow_self")
        return await self._perform(scope, "follow", uid, {"uid": uid, "desired": followed})

    async def coin(self, scope: str, bvid: str, total_coins: int) -> dict:
        if type(total_coins) is not int or total_coins not in (1, 2):
            raise BilibiliError("total_coins_invalid")
        return await self._perform(scope, "coin", video_id(bvid), {"bvid": bvid, "desired": total_coins})

    async def triple(self, scope: str, bvid: str, folder_id: str, total_coins: int) -> dict:
        # Separate operations preserve each actual outcome, including partial success.
        # All arguments are checked before the first platform mutation.
        video_id(bvid)
        numeric_id(folder_id, "folder_id")
        if type(total_coins) is not int or total_coins not in (1, 2):
            raise BilibiliError("total_coins_invalid")
        await self.library.folder(self.accounts.require(scope), folder_id)
        outcomes = {}
        for action, call in (("like", lambda: self.like(scope, bvid, True)),
                             ("favorite", lambda: self.favorite(scope, bvid, folder_id, True)),
                             ("coin", lambda: self.coin(scope, bvid, total_coins))):
            try:
                result = await call()
            except BilibiliError as exc:
                result = {"status": "failed", "reason": exc.reason, **exc.details}
            outcomes[action] = result
            if result["status"] not in ("confirmed", "unchanged"):
                return {"status": "partial", "outcomes": outcomes, "remaining_not_submitted":
                        [name for name in ("like", "favorite", "coin") if name not in outcomes]}
        return {"status": "confirmed", "outcomes": outcomes}

    async def comment(self, scope: str, bvid: str, text: str, reply_ref: str, mention_uids: list[str]) -> dict:
        video_id(bvid)
        text = text.strip()
        if not text or len(text) > 1000:
            raise BilibiliError("comment_text_invalid", details={"max_characters": 1000})
        if mention_uids:
            raise BilibiliError("mention_unavailable")
        account = self.accounts.require(scope)
        info = await self.client.video_info(bvid, account["credentials"])
        aid = int(info["aid"])
        root, parent = 0, 0
        resource_type = 1
        if reply_ref:
            row = await self._reply_source(scope, account, aid, reply_ref, resource_type)
            parent = numeric_id(str(row["rpid"]), "comment_id")
            root = int(row["root"]) or parent
        request = {"bvid": bvid, "aid": aid, "oid": aid, "resource_type": resource_type,
                   "resource_kind": "video", "resource_id": bvid,
                   "text": text, "root": root, "parent": parent, "reply_ref": reply_ref, "image_handles": []}
        return await self._perform(scope, "comment", f"{bvid}:{parent}", request)

    async def comment_resource(self, scope: str, kind: str, content_id: str, text: str, reply_ref: str,
                               mention_uids: list[str], images: list[bytes]) -> dict:
        if kind not in ("video", "dynamic", "article"):
            raise BilibiliError("comment_resource_kind_invalid")
        if mention_uids:
            raise BilibiliError("mention_unavailable")
        text = text.strip()
        if not text or len(text) > 1000:
            raise BilibiliError("comment_text_invalid", details={"max_characters": 1000})
        account = self.accounts.require(scope)
        if kind == "video":
            content_id = video_id(content_id)
            info = await self.client.video_info(content_id, account["credentials"])
            oid, resource_type = int(info["aid"]), 1
        elif kind == "dynamic":
            content_id = str(numeric_id(content_id, "dynamic_id"))
            raw = await self.client.dynamic_info(content_id, account["credentials"])
            basic = (raw.get("item") or {}).get("basic") or {}
            try:
                oid = numeric_id(str(basic.get("comment_id_str") or basic["rid_str"]), "comment_id")
                resource_type = int(basic["comment_type"])
            except (KeyError, TypeError, ValueError):
                raise BilibiliError("dynamic_comment_target_unavailable") from None
        else:
            oid, resource_type = numeric_id(content_id, "article_id"), 12
        root = parent = 0
        if reply_ref:
            row = await self._reply_source(scope, account, oid, reply_ref, resource_type)
            parent = numeric_id(str(row["rpid"]), "comment_id")
            root = int(row["root"]) or parent
        request = {"resource_kind": kind, "resource_id": content_id, "resource_type": resource_type,
                   "oid": oid, "aid": oid, "text": text, "root": root, "parent": parent,
                   "reply_ref": reply_ref, "image_digests": [hashlib.sha256(image).hexdigest() for image in images]}
        target = f"{kind}:{content_id}:{parent}:" + ":".join(request["image_digests"])
        return await self._perform(scope, "comment", target, request, image_bytes=images)

    async def publish_dynamic(self, scope: str, request_key: str, text: str, mention_uids: list[str],
                              topic_id: str, images: list[bytes]) -> dict:
        import re
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_key):
            raise BilibiliError("operation_key_invalid")
        text = text.strip()
        if (not text and not images) or len(text) > 3000 or len(mention_uids) > 20 or len(images) > 9:
            raise BilibiliError("dynamic_content_invalid")
        uids = [str(numeric_id(uid, "mention_uid")) for uid in mention_uids]
        topic = str(numeric_id(topic_id, "topic_id")) if topic_id else ""
        request = {"request_key": request_key, "text": text, "mention_uids": uids, "topic_id": topic,
                   "image_digests": [hashlib.sha256(image).hexdigest() for image in images]}
        return await self._submit_once(scope, "dynamic_publish", request_key, request,
            lambda account: self.client.publish_dynamic(request, images, account["credentials"]))

    async def dynamic_action(self, scope: str, dynamic_id: str, action: str, text: str = "",
                             request_key: str = "") -> dict:
        dynamic_id = str(numeric_id(dynamic_id, "dynamic_id"))
        allowed = {"like", "unlike", "favorite", "unfavorite", "repost", "delete", "pin", "unpin"}
        if action not in allowed:
            raise BilibiliError("dynamic_action_invalid")
        if action == "repost":
            import re
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_key):
                raise BilibiliError("operation_key_invalid")
            if len(text.strip()) > 1000:
                raise BilibiliError("repost_text_invalid")
        account = self.accounts.require(scope)
        if action in ("delete", "pin", "unpin", "favorite", "unfavorite"):
            detail = await self.client.dynamic_info(dynamic_id, account["credentials"])
            item = detail.get("item") or {}
            author = str((item.get("modules") or {}).get("module_author", {}).get("mid") or "")
            if action in ("delete", "pin", "unpin") and author != account["uid"]:
                raise BilibiliError("dynamic_owner_required")
            if action in ("favorite", "unfavorite"):
                major = ((item.get("modules") or {}).get("module_dynamic") or {}).get("major") or {}
                if major.get("type") != "MAJOR_TYPE_OPUS":
                    raise BilibiliError("dynamic_favorite_unsupported")
        operation_action = {"like": "dynamic_like", "unlike": "dynamic_like",
                            "favorite": "dynamic_favorite", "unfavorite": "dynamic_favorite",
                            "repost": "dynamic_repost", "delete": "dynamic_delete",
                            "pin": "dynamic_pin", "unpin": "dynamic_pin"}[action]
        request = {"dynamic_id": dynamic_id, "action": action, "text": text.strip(),
                   "request_key": request_key if action == "repost" else ""}
        target = f"{dynamic_id}:{action}:{request_key}" if action == "repost" else f"{dynamic_id}:{action}"
        inverse = {"like": "unlike", "unlike": "like", "favorite": "unfavorite",
                   "unfavorite": "favorite", "pin": "unpin", "unpin": "pin"}.get(action)
        return await self._submit_once(scope, operation_action, target, request,
            lambda current: self.client.change_dynamic(dynamic_id, action, current["credentials"], text=text.strip()),
            supersede=(operation_action, f"{dynamic_id}:{inverse}") if inverse else None)

    async def comment_action(self, scope: str, reply_ref: str, action: str) -> dict:
        allowed = {"like", "unlike", "dislike", "undislike", "pin", "unpin", "delete"}
        if action not in allowed:
            raise BilibiliError("comment_action_invalid")
        account = self.accounts.require(scope)
        source = self.store.comment_by_ref(scope, account["uid"], reply_ref)
        rpid = numeric_id(str(source["rpid"]), "comment_id")
        oid = numeric_id(str(source.get("resource_oid") or source.get("aid")), "content_id")
        resource_type = int(source.get("resource_type", 1))
        detail = await self.client.comment_detail_for(oid, resource_type, rpid, account["credentials"])
        if action == "delete" and str(detail["member"]["mid"]) != account["uid"]:
            raise BilibiliError("comment_owner_required")
        operation_action = {"like": "comment_like", "unlike": "comment_like",
                            "dislike": "comment_hate", "undislike": "comment_hate",
                            "pin": "comment_pin", "unpin": "comment_pin",
                            "delete": "comment_delete"}[action]
        request = {"reply_ref": reply_ref, "oid": oid, "resource_type": resource_type,
                   "comment_id": rpid, "action": action}
        target = f"{source.get('resource_kind', 'video')}:{oid}:{rpid}:{action}"
        inverse = {"like": "unlike", "unlike": "like", "dislike": "undislike",
                   "undislike": "dislike", "pin": "unpin", "unpin": "pin"}.get(action)
        return await self._submit_once(scope, operation_action, target, request,
            lambda current: self.client.change_comment(oid, resource_type, rpid, action, current["credentials"]),
            supersede=(operation_action, f"{source.get('resource_kind', 'video')}:{oid}:{rpid}:{inverse}")
            if inverse else None)

    async def watch_later(self, scope: str, bvid: str, action: str) -> dict:
        bvid = video_id(bvid)
        if action not in ("add", "remove"):
            raise BilibiliError("watch_later_action_invalid")
        request = {"bvid": bvid, "action": action}
        inverse = "remove" if action == "add" else "add"
        return await self._submit_once(scope, "watch_later", f"{bvid}:{action}", request,
            lambda account: self.client.account_write("watch_later_" + action, request, account["credentials"]),
            supersede=("watch_later", f"{bvid}:{inverse}"))

    async def favorite_manage(self, scope: str, action: str, *, folder_id: str = "", target_folder_id: str = "",
                              bvid: str = "", title: str = "", introduction: str = "",
                              private: bool = False, request_key: str = "") -> dict:
        allowed = {"create", "rename", "delete", "remove_video", "copy_video", "move_video"}
        if action not in allowed:
            raise BilibiliError("favorite_manage_action_invalid")
        account = self.accounts.require(scope)
        values = {"folder_id": "", "target_folder_id": "", "title": title.strip(),
                  "introduction": introduction.strip(), "private": private}
        if action == "create":
            import re
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_key):
                raise BilibiliError("operation_key_invalid")
            if not values["title"] or len(values["title"]) > 40 or len(values["introduction"]) > 200:
                raise BilibiliError("favorite_folder_details_invalid")
            target = "create:" + request_key
            values["request_key"] = request_key
            client_action = "favorite_create"
        else:
            values["folder_id"] = str(numeric_id(folder_id, "folder_id"))
            await self.library.folder(account, values["folder_id"])
            if action == "rename":
                if not values["title"] or len(values["title"]) > 40 or len(values["introduction"]) > 200:
                    raise BilibiliError("favorite_folder_details_invalid")
                client_action = "favorite_update"
                target = f"rename:{values['folder_id']}"
            elif action == "delete":
                client_action = "favorite_delete"
                target = f"delete:{values['folder_id']}"
            else:
                bvid = video_id(bvid)
                video = await self.client.video_info(bvid, account["credentials"])
                values["aid"] = int(video["aid"])
                values["bvid"] = bvid
                if action in ("copy_video", "move_video"):
                    values["target_folder_id"] = str(numeric_id(target_folder_id, "target_folder_id"))
                    await self.library.folder(account, values["target_folder_id"])
                client_action = {"remove_video": "favorite_remove_video", "copy_video": "favorite_copy_video",
                                 "move_video": "favorite_move_video"}[action]
                target = f"{action}:{values['folder_id']}:{values.get('target_folder_id', '')}:{bvid}"
        request = {"action": action, **values}
        return await self._submit_once(scope, "favorite_manage", target, request,
            lambda current: self.client.account_write(client_action, values, current["credentials"]))

    async def social_action(self, scope: str, uid: str, action: str) -> dict:
        if action not in ("block", "unblock", "remove_follower"):
            raise BilibiliError("social_action_invalid")
        uid = str(numeric_id(uid, "uid"))
        account = self.accounts.require(scope)
        if uid == account["uid"]:
            raise BilibiliError("cannot_change_self_relation")
        request = {"uid": uid, "action": action}
        inverse = {"block": "unblock", "unblock": "block"}.get(action)
        return await self._submit_once(scope, "social_manage", f"{action}:{uid}", request,
            lambda current: self.client.social_action(uid, action, current["credentials"]),
            supersede=("social_manage", f"{inverse}:{uid}") if inverse else None)

    async def danmaku(self, scope: str, action: str, bvid: str, part: int, *, segment: int = 0,
                      text: str = "", at_seconds: float = 0, danmaku_id: str = "",
                      request_key: str = "") -> dict:
        bvid = video_id(bvid)
        if type(part) is not int or part < 1:
            raise BilibiliError("video_part_unavailable")
        account = self.accounts.require(scope)
        info = await self.client.video_info(bvid, account["credentials"])
        pages = info.get("pages")
        if not isinstance(pages, list) or part > len(pages):
            raise BilibiliError("video_part_unavailable")
        if action == "read":
            if type(segment) is not int or segment < 0:
                raise BilibiliError("danmaku_segment_invalid")
            rows = await self.client.danmakus(bvid, part, segment, account["credentials"])
            return {"bvid": bvid, "part": part, "segment": segment, "items": rows[:200],
                    "returned_items": min(len(rows), 200), "truncated": len(rows) > 200,
                    "source": "public_danmaku"}
        if action == "send":
            if (not text.strip() or len(text) > 100 or not math.isfinite(float(at_seconds))
                    or at_seconds < 0 or at_seconds > int(pages[part - 1].get("duration", 0))):
                raise BilibiliError("danmaku_content_invalid")
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_key):
                raise BilibiliError("operation_key_invalid")
            request = {"bvid": bvid, "part": part, "text": text.strip(),
                       "at_seconds": float(at_seconds), "request_key": request_key}
            return await self._submit_once(scope, "danmaku", "send:" + request_key, request,
                lambda current: self.client.send_danmaku(bvid, part, request["text"], request["at_seconds"],
                                                          current["credentials"]))
        if action == "recall":
            danmaku_id = str(numeric_id(danmaku_id, "danmaku_id"))
            request = {"bvid": bvid, "part": part, "danmaku_id": danmaku_id}
            return await self._submit_once(scope, "danmaku", f"recall:{bvid}:{part}:{danmaku_id}", request,
                lambda current: self.client.recall_danmaku(bvid, part, danmaku_id, current["credentials"]))
        raise BilibiliError("danmaku_action_invalid")

    async def private_message(self, scope: str, uid: str, request_key: str, text: str,
                              image: bytes | None = None) -> dict:
        uid = str(numeric_id(uid, "uid"))
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_key):
            raise BilibiliError("operation_key_invalid")
        if bool(text.strip()) == (image is not None):
            raise BilibiliError("private_message_content_invalid")
        request = {"uid": uid, "text": text, "request_key": request_key,
                   "image_digest": hashlib.sha256(image).hexdigest() if image is not None else ""}
        return await self._submit_once(scope, "private_message", request_key, request,
            lambda account: self.client.send_private_message(uid, text, image, account["credentials"]))

    async def _submit_once(self, scope: str, action: str, target: str, request: dict, submit,
                           *, supersede: tuple[str, str] | None = None) -> dict:
        account = self.accounts.require(scope)
        row, acquired = self.operations.reserve(scope, account["uid"], action, target, request)
        if not acquired:
            if row["request"] != request:
                raise BilibiliError("operation_key_conflict")
            return {**self.operations.receipt(row), "reused": True}
        try:
            await self.accounts.status(scope)
            row = self.operations.submitting(row, 1)
            raw = await submit(account)
            detail = {"platform_accepted": True}
            if isinstance(raw, dict):
                for key in ("dynamic_id", "dyn_id_str", "rpid", "message_id", "msg_key", "msg_seqno"):
                    value = raw.get(key)
                    if isinstance(value, (int, str)) and str(value).isdigit():
                        detail[key] = str(value)
            if supersede:
                self.operations.supersede_accepted(scope, account["uid"], *supersede)
            if action == "private_message":
                detail.update(recipient_uid=request["uid"], recipient_read="unverified")
                if not detail.get("msg_key") or not 0 < int(detail["msg_key"]) < 2**64:
                    raise BilibiliError("private_message_receipt_missing")
            row = self.operations.update(row, state="accepted", detail=detail)
        except asyncio.CancelledError:
            self.operations.update(row, state="unknown" if row["phase"] == "submitting" else "failed",
                                   detail={"reason": "operation_cancelled"})
            raise
        except BilibiliError as exc:
            rejected = row["phase"] == "preparing" or "platform_code" in exc.details or exc.details.get("http_status") == 412
            row = self.operations.update(row, state="failed" if rejected else "unknown",
                detail={"reason": exc.reason, **exc.details})
            return self.operations.receipt(row)
        except Exception:
            self.operations.update(row, state="unknown" if row["phase"] == "submitting" else "failed",
                                   detail={"reason": "operation_internal_failure"})
            raise
        return self.operations.receipt(row)

    async def _reply_source(self, scope: str, account: dict, aid: int, reply_ref: str,
                            resource_type: int = 1) -> dict:
        if not reply_ref.startswith("notice:"):
            row = self.store.comment_by_ref(scope, account["uid"], reply_ref)
            if (str(row.get("resource_oid") or row.get("aid")) != str(aid)
                    or int(row.get("resource_type", 1)) != resource_type):
                raise BilibiliError("reply_source_content_mismatch")
            return row
        match = re.fullmatch(r"notice:(replies|mentions):([0-9]+)", reply_ref)
        if not match:
            raise BilibiliError("reply_source_unknown")
        saved = self.store.notification(scope, account["uid"], match[1], match[2])
        if saved is None:
            raise BilibiliError("reply_source_unknown")
        item = saved["payload"]["item"]
        if item.get("type") != "reply" or item.get("business_id") != 1 or str(item.get("subject_id")) != str(aid):
            raise BilibiliError("notification_reply_unsupported")
        rpid = numeric_id(str(item.get("source_id", "")), "comment_id")
        row = await self.client.comment_detail_for(aid, 1, rpid, account["credentials"])
        # A notification field is not itself a trusted root/parent mapping.
        # Verify the candidate comment against the actual source author.
        source_text = item.get("source_content")
        if (str(row["member"]["mid"]) != str(saved["payload"]["user"]["mid"])
                or (source_text and row["content"]["message"] != source_text)):
            raise BilibiliError("notification_comment_mismatch")
        return {**row, "resource_type": 1, "resource_oid": str(aid)}

    async def _observe(self, row: dict, account: dict):
        request, credentials = row["request"], account["credentials"]
        action = row["action"]
        if action in ("like", "coin"):
            raw = await self.client.video_relation(request["bvid"], credentials)
            observed = raw.get("like" if action == "like" else "coin")
            if (action == "like" and type(observed) is not bool) or (action == "coin" and type(observed) is not int):
                raise BilibiliError("video_relation_response_invalid")
            return observed
        if action == "favorite":
            folder = await self.library.folder(account, request["folder_id"], request["bvid"])
            state = folder.get("fav_state")
            if state not in (0, 1, False, True):
                raise BilibiliError("favorite_state_response_invalid")
            return bool(state)
        if action == "follow":
            raw = await self.client.user_relation(request["uid"], credentials)
            attribute = raw.get("relation", {}).get("attribute")
            if type(attribute) is not int or attribute not in (0, 1, 2, 6, 128):
                raise BilibiliError("user_relation_response_invalid")
            if attribute == 128:
                raise BilibiliError("target_is_blocked")
            return attribute in (1, 2, 6)

    async def _submit(self, row: dict, account: dict):
        request, credentials = row["request"], account["credentials"]
        if row["action"] == "like":
            return await self.client.set_like(request["bvid"], request["desired"], credentials)
        if row["action"] == "favorite":
            return await self.client.set_favorite(request["bvid"], int(request["folder_id"]), request["desired"], credentials)
        if row["action"] == "follow":
            return await self.client.set_follow(request["uid"], request["desired"], credentials)
        if row["action"] == "coin":
            return await self.client.pay_coins(request["bvid"], row["cost"], credentials)
        raise BilibiliError("interaction_action_unavailable")

    async def _perform(self, scope: str, action: str, target: str, request: dict,
                       *, image_bytes: list[bytes] | None = None) -> dict:
        account = self.accounts.require(scope)
        row, acquired = self.operations.reserve(scope, account["uid"], action, target, request)
        if not acquired:
            return {**self.operations.receipt(row), "reused": True, "requested": request}
        try:
            await self.accounts.status(scope)
            cost = 1
            if action != "comment":
                before = await self._observe(row, account)
                row["detail"] = {"desired": request["desired"], "observed_before": before}
                if before == request["desired"] or (action == "coin" and before > request["desired"]):
                    return self.operations.receipt(self.operations.update(row, state="unchanged", cost=0))
                cost = request["desired"] - before if action == "coin" else 1
            row = self.operations.submitting(row, cost)
            if action == "comment":
                raw = await self.client.send_comment_for(request.get("oid", request["aid"]),
                    request.get("resource_type", 1), request["text"], request["root"], request["parent"],
                    account["credentials"], images=image_bytes or [])
            else:
                raw = await self._submit(row, account)
            detail = {**row["detail"], "platform_accepted": True}
            state = "accepted"
            if action == "comment":
                rpid = raw.get("rpid") if isinstance(raw, dict) else None
                if not isinstance(rpid, (int, str)) or not str(rpid).isdigit() or int(rpid) <= 0:
                    state = "unknown"
                    detail["reason"] = "comment_receipt_missing"
                else:
                    detail.update(comment_id=str(rpid), public_visibility="unverified", recipient_notification="unverified")
            row = self.operations.update(row, state=state, detail=detail)
        except asyncio.CancelledError:
            self.operations.update(row, state="unknown" if row["phase"] == "submitting" else "failed",
                                   detail={**row["detail"], "reason": "operation_cancelled"})
            raise
        except BilibiliError as exc:
            # A platform error code rejects the write. A lost connection, malformed
            # receipt or server error cannot prove that no side effect happened.
            rejected = row["phase"] == "preparing" or "platform_code" in exc.details or exc.details.get("http_status") == 412
            row = self.operations.update(row, state="failed" if rejected else "unknown",
                detail={**row["detail"], "reason": exc.reason, **exc.details})
            return self.operations.receipt(row)
        except Exception:
            self.operations.update(row, state="unknown" if row["phase"] == "submitting" else "failed",
                                   detail={"reason": "operation_internal_failure"})
            raise
        return await self._refresh(row, account)

    async def status(self, scope: str, ref: str, refresh: bool) -> dict:
        account = self.accounts.require(scope)
        row = self.operations.get(scope, account["uid"], ref)
        if refresh and row["state"] in ("accepted", "unknown"):
            if row["action"] == "private_message":
                return await self._refresh_private_message(row, account)
            if row["action"] in ("like", "coin", "favorite", "follow", "comment"):
                return await self._refresh(row, account)
            return {**self.operations.receipt(row), "readback": "unavailable_for_action"}
        return self.operations.receipt(row)

    async def _refresh_private_message(self, row: dict, account: dict) -> dict:
        key = row["detail"].get("msg_key")
        # Text/time similarity cannot identify a write whose receipt was lost.
        if not key:
            return {**self.operations.receipt(row), "readback": "message_key_missing",
                    "recipient_read": "unverified"}
        try:
            raw = await self.client.private_messages(row["request"]["uid"], 0, account["credentials"])
            items, _, _ = message_page(raw, account["uid"], row["request"]["uid"])
            found = next((item for item in items if item["message_key"] == key and item["outgoing"]), None)
            detail = {**row["detail"], "authenticated_readback": found is not None,
                      "recipient_read": "unverified"}
            if found is not None:
                detail.update(msg_seqno=str(found["sequence"]), withdrawn=found["kind"] == "withdrawn")
            row = self.operations.update(row, state="confirmed" if found is not None else row["state"], detail=detail)
        except BilibiliError as exc:
            row = self.operations.update(row, state=row["state"],
                detail={**row["detail"], "readback_reason": exc.reason})
        return self.operations.receipt(row)

    async def _refresh(self, row: dict, account: dict) -> dict:
        try:
            if row["action"] == "comment":
                observed = await self._find_comment(row, account)
                confirmed = observed is not None
                detail = {**row["detail"], "authenticated_readback": confirmed,
                          "public_visibility": "unverified", "recipient_notification": "unverified"}
                if confirmed:
                    detail["comment_id"] = str(observed["rpid"])
            else:
                observed = await self._observe(row, account)
                confirmed = (observed >= row["request"]["desired"] if row["action"] == "coin"
                             else observed == row["request"]["desired"])
                detail = {**row["detail"], "observed_after": observed}
            row = self.operations.update(row, state="confirmed" if confirmed else row["state"], detail=detail)
        except BilibiliError as exc:
            row = self.operations.update(row, state=row["state"], detail={**row["detail"], "readback_reason": exc.reason})
        ref = row["request"].get("reply_ref", "")
        if row["action"] == "comment" and ref.startswith("notice:") and (
                row["state"] == "confirmed" or (row["state"] == "accepted" and row["detail"].get("comment_id"))):
            _, kind, source_id = ref.split(":")
            self.store.notification_state(row["scope"], row["uid"], kind, source_id, "replied")
        return self.operations.receipt(row)

    async def _find_comment(self, row: dict, account: dict) -> dict | None:
        request = row["request"]
        rpid = row["detail"].get("comment_id")
        oid = request.get("oid", request.get("aid"))
        resource_type = request.get("resource_type", 1)
        if rpid:
            candidates = [await self.client.comment_detail_for(oid, resource_type, int(rpid), account["credentials"])]
        else:
            if request["root"]:
                raw = await self.client.comment_thread_for(oid, resource_type, request["root"], 1, account["credentials"])
            else:
                raw = await self.client.comments_for(oid, resource_type, 1, "time", account["credentials"])
            candidates = raw.get("replies") or []
        matches = [item for item in candidates if str(item["member"]["mid"]) == account["uid"]
                   and item["content"]["message"] == request["text"]
                   and int(item["root"]) == request["root"] and int(item["parent"]) == request["parent"]
                   and (rpid or float(item["ctime"]) >= row["created"] - 3)]
        return matches[0] if len(matches) == 1 else None
