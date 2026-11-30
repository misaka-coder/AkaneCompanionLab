"""Bounded video, subtitle and comment evidence with persistent readback."""

from __future__ import annotations

import html
import json
import re

from .client import BilibiliError
from .comment_materials import comment_materials, comment_sections


def video_id(value: str) -> str:
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", value):
        raise BilibiliError("bvid_invalid")
    return value


def clean_title(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", value))


class Reading:
    def __init__(self, store, accounts, client):
        self.store, self.accounts, self.client = store, accounts, client

    async def discover(self, scope: str, source: str, query: str, page: int, limit: int) -> dict:
        if page < 1 or not 1 <= limit <= 20 or len(query) > 200 or (source == "search" and not query.strip()):
            raise BilibiliError("discovery_arguments_invalid")
        self.accounts.require(scope)
        raw = await self.client.discover(source, query, page, limit)
        items = raw.get("result" if source == "search" else "list")
        if not isinstance(items, list):
            raise BilibiliError("discovery_response_invalid")
        result = []
        for item in items[:limit]:
            owner = item.get("owner") or {}
            result.append({"bvid": item["bvid"], "title": clean_title(str(item["title"])),
                           "author": str(item.get("author") or owner.get("name") or ""),
                           "author_uid": str(item.get("mid") or owner.get("mid") or ""),
                           "url": "https://www.bilibili.com/video/" + item["bvid"],
                           "duration": item.get("duration"), "published_at": item.get("pubdate")})
        if source == "popular":
            if type(raw.get("no_more")) is not bool:
                raise BilibiliError("discovery_response_invalid")
            next_page = None if raw["no_more"] else page + 1
        else:
            if type(raw.get("numPages")) is not int or raw["numPages"] < 0:
                raise BilibiliError("discovery_response_invalid")
            next_page = page + 1 if page < raw["numPages"] else None
        return {"source": "public_search" if source == "search" else "public_popular",
                "page": page, "items": result, "next_page": next_page}

    async def read(self, scope: str, bvid: str, content: str, part: int, page: int,
                   language: str, cursor: str) -> dict:
        video_id(bvid)
        if part < 1 or page < 1:
            raise BilibiliError("reading_arguments_invalid")
        account = self.accounts.require(scope)
        target = json.dumps([bvid, content, part, page, language])
        source = {"url": "https://www.bilibili.com/video/" + bvid, "bvid": bvid,
                  "content": content, "part": part}
        if cursor:
            return {**source, **self.store.text_page(scope, account["uid"], target, cursor)}
        info = await self.client.video_info(bvid, account["credentials"])
        if content == "info":
            return {**source, "title": info["title"], "description": info["desc"],
                    "author": info["owner"], "duration_seconds": info["duration"],
                    "published_at": info["pubdate"], "pages": info["pages"],
                    "consumed": "metadata_only"}
        if content == "comments":
            comments = await self.client.comments(int(info["aid"]), page, account["credentials"])
            replies = comments.get("replies")
            if replies is None:
                replies = []  # The endpoint explicitly uses null for an empty page.
            if not isinstance(replies, list):
                raise BilibiliError("comments_response_invalid")
            entries = [{"section": section, **self.comment_entry(scope, account["uid"], int(info["aid"]), row)}
                       for section, row in comment_sections(comments)]
            text = json.dumps({"page": page, "pagination": comments.get("page"), "comments": entries,
                               "scope": "returned_pinned_hot_and_page_comments"}, ensure_ascii=False, indent=2)
        else:
            pages = info["pages"]
            if part > len(pages):
                raise BilibiliError("video_part_unavailable")
            response = await self.client.subtitles(bvid, int(pages[part - 1]["cid"]), account["credentials"])
            subtitles = response.get("subtitles")
            if not isinstance(subtitles, list):
                raise BilibiliError("subtitle_response_invalid")
            if not subtitles:
                return {**source, "status": "subtitles_unavailable", "consumed": "no_subtitle_text"}
            selected = next((row for row in subtitles if row["lan"] == language), None) if language else subtitles[0]
            if selected is None:
                return {**source, "status": "subtitle_language_unavailable",
                        "languages": [{"language": row["lan"], "name": row["lan_doc"]} for row in subtitles]}
            body = await self.client.subtitle_body(selected["subtitle_url"])
            if not isinstance(body.get("body"), list):
                raise BilibiliError("subtitle_response_invalid")
            text = f"Subtitle language: {selected['lan']}; consumed: subtitle_text_only\n" + "\n".join(
                f"[{float(row['from']):.2f}–{float(row['to']):.2f}] {row['content']}" for row in body["body"])
        if len(text.encode("utf-8")) > 8 * 1024 * 1024:
            raise BilibiliError("reading_source_too_large")
        token = self.store.save_text(scope, account["uid"], target, text)
        return {**source, **self.store.text_page(scope, account["uid"], target, token)}

    def comment_entry(self, scope: str, uid: str, aid: int, row: dict, *, include_replies: bool = True,
                      resource_type: int = 1, resource_kind: str = "video", resource_id: str = "") -> dict:
        stored = {**row, "resource_type": resource_type, "resource_kind": resource_kind,
                  "resource_id": resource_id, "resource_oid": str(aid)}
        entry = {"comment_id": str(row["rpid"]), "author_uid": str(row["member"]["mid"]),
                "author": row["member"]["uname"], "text": row["content"]["message"],
                "root_id": str(row["root"]), "parent_id": str(row["parent"]), "published_at": row["ctime"],
                "reply_ref": self.store.save_comment(scope, uid, aid, stored), **comment_materials(row["content"])}
        if include_replies:
            entry["reply_previews"] = [self.comment_entry(scope, uid, aid, child, include_replies=False,
                                       resource_type=resource_type, resource_kind=resource_kind,
                                       resource_id=resource_id)
                                       for child in row.get("replies") or []]
        return entry

    async def thread(self, scope: str, bvid: str, comment_id: str, page: int, cursor: str) -> dict:
        from .library import numeric_id

        video_id(bvid)
        rpid = numeric_id(comment_id, "comment_id")
        if page < 1:
            raise BilibiliError("reading_arguments_invalid")
        account = self.accounts.require(scope)
        target = json.dumps(["thread", bvid, comment_id, page])
        if cursor:
            return self.store.text_page(scope, account["uid"], target, cursor)
        info = await self.client.video_info(bvid, account["credentials"])
        aid = int(info["aid"])
        source = await self.client.comment_detail(aid, rpid, account["credentials"])
        root = int(source["root"]) or rpid
        raw = await self.client.comment_thread(aid, root, page, account["credentials"])
        replies = raw.get("replies") or []
        if not isinstance(replies, list) or not isinstance(raw.get("page"), dict):
            raise BilibiliError("comments_response_invalid")
        entries = [self.comment_entry(scope, account["uid"], aid, row) for row in [raw["root"], *replies]]
        token = self.store.save_text(scope, account["uid"], target,
            json.dumps(entries, ensure_ascii=False, indent=2), metadata={"pagination": raw["page"]})
        return self.store.text_page(scope, account["uid"], target, token)
