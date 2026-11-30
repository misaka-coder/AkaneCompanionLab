"""Account-bound dynamic feeds, platform search and typed comment sources."""

from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from .client import BilibiliError
from .library import numeric_id
from .reading import clean_title, video_id


def _dynamic_item(row: dict) -> dict:
    modules = row.get("modules") or {}
    author = modules.get("module_author") or {}
    dynamic = modules.get("module_dynamic") or {}
    major = dynamic.get("major") or {}
    opus = major.get("opus") or {}
    basic = row.get("basic") or {}
    dynamic_id = str(row.get("id_str") or row.get("id") or "")
    url = basic.get("jump_url") or opus.get("jump_url") or f"https://t.bilibili.com/{dynamic_id}"
    url = urljoin("https:", url) if str(url).startswith("//") else url
    description = dynamic.get("desc") or {}
    summary = opus.get("summary") or {}
    draw = major.get("draw") or {}
    images = []
    for picture in opus.get("pics") or draw.get("items") or []:
        if isinstance(picture, dict):
            picture_url = picture.get("url") or picture.get("src")
            if picture_url:
                images.append({"url": urljoin("https:", picture_url), "width": picture.get("width"),
                               "height": picture.get("height")})
    return {"dynamic_id": dynamic_id, "kind": row.get("type"), "author_uid": str(author.get("mid") or ""),
            "author": author.get("name", ""), "published_at": author.get("pub_ts"),
            "text": description.get("text") or summary.get("text") or "", "images": images,
            "url": url, "stats": modules.get("module_stat") or {},
            "interaction": modules.get("module_interaction") or {}, "comment_type": basic.get("comment_type"),
            "comment_id": str(basic.get("comment_id_str") or basic.get("rid_str") or "")}


class Content:
    def __init__(self, store, accounts, client, reading):
        self.store, self.accounts, self.client, self.reading = store, accounts, client, reading

    async def dynamics(self, scope: str, source: str, uid: str, offset: str) -> dict:
        account = self.accounts.require(scope)
        if source not in ("following", "user") or (source == "user" and not uid) or (source == "following" and uid):
            raise BilibiliError("dynamic_source_invalid")
        if uid:
            uid = str(numeric_id(uid, "uid"))
        if len(offset) > 128:
            raise BilibiliError("dynamic_offset_invalid")
        if source == "following" and offset and not offset.isdecimal():
            raise BilibiliError("dynamic_offset_invalid")
        raw = await self.client.dynamic_feed(uid, offset, account["credentials"])
        items = raw.get("items")
        if not isinstance(items, list) or type(raw.get("has_more")) is not bool or not isinstance(raw.get("offset", ""), str):
            raise BilibiliError("dynamic_feed_response_invalid")
        result = []
        for row in items[:12]:
            item = _dynamic_item(row)
            if not item["dynamic_id"]:
                raise BilibiliError("dynamic_feed_response_invalid")
            item["dynamic_ref"] = self.store.save_content(scope, account["uid"], "dynamic", item["dynamic_id"], row)
            result.append(item)
        return {"source": source, "items": result, "has_more": raw["has_more"],
                "next_offset": raw.get("offset", "") if raw["has_more"] else ""}

    async def dynamic(self, scope: str, dynamic_id: str, content: str, page: int, offset: str) -> dict:
        dynamic_id = str(numeric_id(dynamic_id, "dynamic_id"))
        if content not in ("info", "likes", "reposts") or page < 1 or len(offset) > 128:
            raise BilibiliError("dynamic_arguments_invalid")
        account = self.accounts.require(scope)
        if content == "info":
            raw = await self.client.dynamic_info(dynamic_id, account["credentials"])
            item = raw.get("item")
            if not isinstance(item, dict):
                raise BilibiliError("dynamic_detail_response_invalid")
            view = _dynamic_item(item)
            view["dynamic_ref"] = self.store.save_content(scope, account["uid"], "dynamic", dynamic_id, item)
            return view
        raw = await self.client.dynamic_reactions(dynamic_id, content, page, offset, account["credentials"])
        if content == "likes":
            data = raw.get("data") or raw.get("items")
            if not isinstance(data, list):
                raise BilibiliError("dynamic_likes_response_invalid")
            users = [{"uid": str(row.get("uid") or row.get("mid") or ""),
                      "name": row.get("uname") or row.get("name") or ""} for row in data]
            return {"dynamic_id": dynamic_id, "kind": content, "page": page, "users": users,
                    "total": raw.get("total") or raw.get("total_count")}
        rows = raw.get("items") or raw.get("data")
        if not isinstance(rows, list):
            raise BilibiliError("dynamic_reposts_response_invalid")
        return {"dynamic_id": dynamic_id, "kind": content, "items": [_dynamic_item(row) for row in rows[:20]],
                "next_offset": raw.get("offset", "")}

    async def comments(self, scope: str, kind: str, content_id: str, page: int, order: str, cursor: str) -> dict:
        account = self.accounts.require(scope)
        if kind not in ("video", "dynamic", "article") or order not in ("time", "likes") or page < 1:
            raise BilibiliError("comment_query_invalid")
        target_key = json.dumps(["comments", kind, content_id, page, order])
        if cursor:
            return self.store.text_page(scope, account["uid"], target_key, cursor)
        oid, resource_type = await self._comment_target(kind, content_id, account["credentials"])
        raw = await self.client.comments_for(oid, resource_type, page, order, account["credentials"])
        from .comment_materials import comment_sections
        comments = [{"section": section, **self.reading.comment_entry(scope, account["uid"], oid, row,
                    resource_type=resource_type, resource_kind=kind, resource_id=content_id)}
                    for section, row in comment_sections(raw)]
        text = json.dumps({"content_kind": kind, "content_id": content_id, "page": page,
                           "comments": comments}, ensure_ascii=False, indent=2)
        token = self.store.save_text(scope, account["uid"], target_key, text,
                                     metadata={"pagination": raw.get("page"), "order": order})
        return self.store.text_page(scope, account["uid"], target_key, token)

    async def _comment_target(self, kind: str, content_id: str, credentials: dict) -> tuple[int, int]:
        if kind == "video":
            info = await self.client.video_info(video_id(content_id), credentials)
            return int(info["aid"]), 1
        if kind == "article":
            return numeric_id(content_id, "article_id"), 12
        dynamic_id = str(numeric_id(content_id, "dynamic_id"))
        detail = await self.client.dynamic_info(dynamic_id, credentials)
        item = detail.get("item") or {}
        basic = item.get("basic") or {}
        try:
            return numeric_id(str(basic.get("comment_id_str") or basic["rid_str"]), "comment_id"), int(basic["comment_type"])
        except (KeyError, TypeError, ValueError):
            raise BilibiliError("dynamic_comment_target_unavailable") from None

    async def thread(self, scope: str, reply_ref: str, page: int) -> dict:
        account = self.accounts.require(scope)
        if page < 1:
            raise BilibiliError("reading_arguments_invalid")
        row = self.store.comment_by_ref(scope, account["uid"], reply_ref)
        oid = numeric_id(str(row.get("resource_oid") or row.get("aid")), "content_id")
        rpid = numeric_id(str(row["rpid"]), "comment_id")
        resource_type = int(row.get("resource_type", 1))
        raw = await self.client.comment_thread_for(oid, resource_type, int(row["root"]) or rpid,
                                                   page, account["credentials"])
        replies = raw.get("replies") or []
        if not isinstance(replies, list):
            raise BilibiliError("comments_response_invalid")
        entries = [self.reading.comment_entry(scope, account["uid"], oid, child,
                    resource_type=resource_type, resource_kind=row.get("resource_kind", "video"),
                    resource_id=row.get("resource_id", "")) for child in [raw.get("root"), *replies] if isinstance(child, dict)]
        return {"content_kind": row.get("resource_kind", "video"), "content_id": row.get("resource_id", ""),
                "page": page, "comments": entries, "pagination": raw.get("page")}

    async def search(self, scope: str, kind: str, query: str, page: int) -> dict:
        if kind not in ("users", "articles", "videos", "live_rooms") or not query.strip() or len(query) > 120 or page < 1:
            raise BilibiliError("search_arguments_invalid")
        account = self.accounts.require(scope)
        raw = await self.client.search_content(query, kind, page, account["credentials"])
        data = raw.get("result")
        if not isinstance(data, list):
            raise BilibiliError("search_response_invalid")
        return {"kind": kind, "query": query, "page": page, "total": raw.get("numResults"),
                "items": [self._search_item(kind, row) for row in data[:20]],
                "has_more": page < int(raw.get("numPages") or 0)}

    @staticmethod
    def _search_item(kind: str, row: dict) -> dict:
        if kind == "users":
            uid = str(row.get("mid") or row.get("uid") or "")
            return {"uid": uid, "name": row.get("uname") or row.get("name"),
                    "signature": row.get("usign", ""), "url": f"https://space.bilibili.com/{uid}"}
        if kind == "articles":
            article_id = str(row.get("id") or row.get("id_str") or row.get("cv_id") or "")
            return {"article_id": article_id, "title": clean_title(str(row.get("title") or "")),
                    "author": row.get("author_name", ""), "url": row.get("arcurl") or f"https://www.bilibili.com/read/cv{article_id}"}
        if kind == "live_rooms":
            return {"room_id": str(row.get("roomid") or row.get("room_id") or ""), "title": clean_title(str(row.get("title") or "")),
                    "author": row.get("uname") or row.get("anchor_name", ""), "url": row.get("link", "")}
        return {"bvid": row.get("bvid", ""), "title": clean_title(str(row.get("title") or "")),
                "author": row.get("author", ""), "author_uid": str(row.get("mid") or ""),
                "url": "https://www.bilibili.com/video/" + str(row.get("bvid", "")),
                "duration": row.get("duration"), "published_at": row.get("pubdate")}

    async def user(self, scope: str, uid: str, content: str, page: int) -> dict:
        uid = str(numeric_id(uid, "uid"))
        if content not in ("profile", "videos", "articles", "stats", "notice") or page < 1:
            raise BilibiliError("user_query_invalid")
        account = self.accounts.require(scope)
        raw = await self.client.user_info(uid, content, page, account["credentials"])
        if content == "videos":
            rows = raw.get("list", {}).get("vlist")
            if not isinstance(rows, list):
                raise BilibiliError("user_videos_response_invalid")
            return {"uid": uid, "content": content, "page": page,
                    "items": [{"bvid": row.get("bvid"), "title": clean_title(str(row.get("title") or "")),
                               "description": row.get("description", ""), "published_at": row.get("created"),
                               "url": "https://www.bilibili.com/video/" + str(row.get("bvid", ""))} for row in rows],
                    "pagination": raw.get("page")}
        if content == "articles":
            rows = raw.get("articles")
            if not isinstance(rows, list):
                raise BilibiliError("user_articles_response_invalid")
            return {"uid": uid, "content": content, "page": page,
                    "items": [{"article_id": row.get("id"), "title": row.get("title"), "url": row.get("url")}
                              for row in rows], "pagination": raw.get("page")}
        return {"uid": uid, "content": content, "data": raw}

    async def recommendations(self, scope: str, bvid: str) -> dict:
        account = self.accounts.require(scope)
        if bvid:
            video_id(bvid)
        raw = await self.client.recommended_videos(bvid, account["credentials"])
        if bvid:
            rows = raw
        else:
            rows = raw.get("item") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            raise BilibiliError("recommendations_response_invalid")
        return {"source": "related_to_video" if bvid else "home_recommendations", "based_on": bvid,
                "items": [{"bvid": row.get("bvid"), "title": clean_title(str(row.get("title") or "")),
                           "author": (row.get("owner") or {}).get("name", ""),
                           "url": "https://www.bilibili.com/video/" + str(row.get("bvid", ""))}
                          for row in rows[:20] if row.get("bvid")]}

    async def article(self, scope: str, article_id: str, cursor: str) -> dict:
        article_id = str(numeric_id(article_id, "article_id"))
        account = self.accounts.require(scope)
        target = json.dumps(["article", article_id])
        if cursor:
            return {"article_id": article_id, "url": f"https://www.bilibili.com/read/cv{article_id}",
                    **self.store.text_page(scope, account["uid"], target, cursor)}
        raw = await self.client.article_info(article_id, account["credentials"])
        detail = raw.get("readInfo") if isinstance(raw, dict) else None
        if not isinstance(detail, dict):
            raise BilibiliError("article_response_invalid")
        markup = detail.get("content")
        if not isinstance(markup, str):
            raise BilibiliError("article_content_unavailable")
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(markup, "html.parser")
        for image in soup.find_all("img"):
            source = image.get("data-src") or image.get("src") or ""
            if source:
                image.replace_with(f"[图片: {image.get('alt', '')}] {urljoin('https://www.bilibili.com', source)}")
        for anchor in soup.find_all("a"):
            href = anchor.get("href") or ""
            if href:
                anchor.append(f" ({urljoin('https://www.bilibili.com', href)})")
        body = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)).strip()
        title = clean_title(str(detail.get("title") or ""))
        text = f"# {title}\nURL: https://www.bilibili.com/read/cv{article_id}\n\n{body}\n"
        if len(text.encode("utf-8")) > 8 * 1024 * 1024:
            raise BilibiliError("reading_source_too_large")
        token = self.store.save_text(scope, account["uid"], target, text,
                                     metadata={"author": detail.get("author_name"), "article_id": article_id})
        return {"article_id": article_id, "title": title, "url": f"https://www.bilibili.com/read/cv{article_id}",
                **self.store.text_page(scope, account["uid"], target, token)}

    async def account_data(self, scope: str, kind: str, page_cursor: dict, text_cursor: str) -> dict:
        allowed = {"history": {"view_at", "max", "business", "type"},
                   "likes_received": {"id", "time"}, "watch_later": set(), "coins": set()}
        if kind not in allowed or not isinstance(page_cursor, dict):
            raise BilibiliError("account_data_arguments_invalid")
        if (set(page_cursor) - allowed[kind] or len(page_cursor) > 4
                or any(type(value) not in (str, int) or len(str(value)) > 64 for value in page_cursor.values())):
            raise BilibiliError("account_data_cursor_invalid")
        account = self.accounts.require(scope)
        target = json.dumps(["account_data", kind, page_cursor], sort_keys=True)
        if text_cursor:
            return {"kind": kind, **self.store.text_page(scope, account["uid"], target, text_cursor)}
        raw = await self.client.personal_data(kind, page_cursor, account["credentials"])
        text = json.dumps(raw, ensure_ascii=False, indent=2, default=str)
        if len(text.encode("utf-8")) > 8 * 1024 * 1024:
            raise BilibiliError("reading_source_too_large")
        next_cursor = raw.get("cursor") if isinstance(raw, dict) and isinstance(raw.get("cursor"), dict) else {}
        token = self.store.save_text(scope, account["uid"], target, text, metadata={
            "next_cursor": next_cursor, "platform_has_more": raw.get("has_more") if isinstance(raw, dict) else None})
        return {"kind": kind, **self.store.text_page(scope, account["uid"], target, token)}
