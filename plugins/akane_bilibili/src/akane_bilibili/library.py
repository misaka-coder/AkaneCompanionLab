"""Read the bound account's own collections and social lists."""

from __future__ import annotations

import json

from .client import BilibiliError
from .reading import clean_title


def numeric_id(value: str, name: str) -> int:
    if not value.isascii() or not value.isdigit() or not 0 < int(value) < 2**63:
        raise BilibiliError(f"{name}_invalid")
    return int(value)


class Library:
    def __init__(self, store, accounts, client):
        self.store, self.accounts, self.client = store, accounts, client

    async def folders(self, account: dict, bvid: str = "") -> list[dict]:
        raw = await self.client.favorite_folders(account["uid"], bvid, account["credentials"])
        rows = raw.get("list")
        if rows is None and raw.get("count") == 0:
            return []
        if not isinstance(rows, list):
            raise BilibiliError("favorite_folders_response_invalid")
        return rows

    async def folder(self, account: dict, folder_id: str, bvid: str = "") -> dict:
        folder_id = str(numeric_id(folder_id, "folder_id"))
        rows = await self.folders(account, bvid)
        row = next((row for row in rows if str(row["id"]) == folder_id), None)
        if row is None:
            raise BilibiliError("own_favorite_folder_not_found")
        return row

    async def read(self, scope: str, kind: str, folder_id: str, page: int, cursor: str) -> dict:
        if page < 1 or (kind != "favorites" and folder_id) or (kind == "folders" and page != 1):
            raise BilibiliError("library_arguments_invalid")
        account = self.accounts.require(scope)
        target = json.dumps(["library", kind, folder_id, page])
        if cursor:
            return {"kind": kind, **self.store.text_page(scope, account["uid"], target, cursor)}
        if kind == "folders":
            rows = await self.folders(account)
            items = [{"folder_id": str(row["id"]), "title": row["title"],
                      "media_count": row["media_count"]} for row in rows]
            next_page = None
        elif kind == "favorites":
            await self.folder(account, folder_id)
            raw = await self.client.favorite_videos(int(folder_id), page, account["credentials"])
            rows = raw.get("medias")
            if rows is None and raw.get("info", {}).get("media_count") == 0:
                rows = []
            if not isinstance(rows, list) or raw.get("has_more") not in (False, True, 0, 1):
                raise BilibiliError("favorite_videos_response_invalid")
            items = [{"bvid": row["bvid"], "title": clean_title(row["title"]),
                      "author_uid": str(row["upper"]["mid"]), "author": row["upper"]["name"],
                      "duration_seconds": row["duration"],
                      "url": "https://www.bilibili.com/video/" + row["bvid"]} for row in rows]
            next_page = page + 1 if raw["has_more"] else None
        else:
            raw = await self.client.social_list(kind, account["uid"], page, account["credentials"])
            rows = raw.get("list")
            if not isinstance(rows, list) or type(raw.get("total")) is not int:
                raise BilibiliError("social_list_response_invalid")
            items = [{"uid": str(row["mid"]), "name": row["uname"], "signature": row.get("sign", ""),
                      "url": "https://space.bilibili.com/" + str(row["mid"])} for row in rows]
            next_page = page + 1 if rows and page * 20 < raw["total"] else None
        text = "\n".join(json.dumps(item, ensure_ascii=False) for item in items) or "[]"
        token = self.store.save_text(scope, account["uid"], target, text,
                                     metadata={"next_page": next_page, "returned_items": len(items)})
        return {"kind": kind, **self.store.text_page(scope, account["uid"], target, token)}
