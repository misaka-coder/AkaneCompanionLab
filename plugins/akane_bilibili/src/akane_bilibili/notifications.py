"""Persist received replies/@ before exposing a continuation to the model."""

from __future__ import annotations

import json

from .client import BilibiliError


class Notifications:
    def __init__(self, store, accounts, client):
        self.store, self.accounts, self.client = store, accounts, client

    async def poll(self, scope: str, kind: str, cursor: dict, text_cursor: str = "") -> dict:
        if set(cursor) - {"id", "time"} or any(type(value) is not int or value < 0 for value in cursor.values()):
            raise BilibiliError("notification_cursor_invalid")
        account = self.accounts.require(scope)
        target = json.dumps(["notifications", kind, cursor], sort_keys=True)
        if text_cursor:
            return {"kind": kind, **self.store.text_page(scope, account["uid"], target, text_cursor)}
        raw = await self.client.notifications(kind, cursor, account["credentials"])
        items = raw.get("items")
        if not isinstance(items, list) or not isinstance(raw.get("cursor"), dict):
            raise BilibiliError("notification_response_invalid")
        self.store.save_notifications(scope, account["uid"], kind, items)
        result = []
        for row in items:
            detail, user = row["item"], row["user"]
            text = str(detail.get("source_content") or detail.get("at_desc") or "")
            result.append({"source_id": str(row["id"]), "author_uid": str(user["mid"]),
                           "author": user["nickname"], "url": detail.get("uri", ""),
                           "text": text[:1200], "preview_complete": len(text) <= 1200,
                           "received_at": row.get("reply_time" if kind == "replies" else "at_time"),
                           "processing_state": self.store.notification(scope, account["uid"], kind, str(row["id"]))["state"]})
            if detail.get("type") == "reply" and detail.get("business_id") == 1:
                result[-1]["reply_ref"] = f"notice:{kind}:{row['id']}"
        end = raw["cursor"].get("is_end")
        if type(end) is not bool:
            raise BilibiliError("notification_response_invalid")
        next_cursor = {} if end else {"id": int(raw["cursor"]["id"]), "time": int(raw["cursor"]["time"])}
        source_ids = [item["source_id"] for item in result]
        unread_ids = [item["source_id"] for item in result if item["processing_state"] == "unread"]
        signal = {"source_ids": source_ids, "unread_source_ids": unread_ids,
                  "next_cursor": next_cursor, "remote_complete": end}
        if not result:
            return {"kind": kind, "items": [], "next_cursor": next_cursor, "remote_complete": end,
                    "complete": True, "cursor": "", **signal}
        token = self.store.save_text(scope, account["uid"], target,
                                    "\n".join(json.dumps(item, ensure_ascii=False) for item in result),
                                    metadata={"next_cursor": next_cursor, "remote_complete": end,
                                              "returned_items": len(items), "processing": "unread"})
        return {"kind": kind, **self.store.text_page(scope, account["uid"], target, token), **signal}

    def open(self, scope: str, kind: str, source_id: str, cursor: str) -> dict:
        account = self.accounts.require(scope)
        row = self.store.notification(scope, account["uid"], kind, source_id)
        if row is None:
            raise BilibiliError("notification_unknown")
        target = f"notification:{kind}:{source_id}"
        if not cursor:
            cursor = self.store.save_text(scope, account["uid"], target,
                                          json.dumps(row["payload"], ensure_ascii=False, indent=2))
        return {"kind": kind, "source_id": source_id, "processing_state": row["state"],
                **self.store.text_page(scope, account["uid"], target, cursor)}

    def skip(self, scope: str, kind: str, source_id: str) -> dict:
        account = self.accounts.require(scope)
        row = self.store.notification(scope, account["uid"], kind, source_id)
        if row is None:
            raise BilibiliError("notification_unknown")
        if row["state"] == "unread":
            self.store.notification_state(scope, account["uid"], kind, source_id, "skipped")
        return {"kind": kind, "source_id": source_id,
                "processing_state": "skipped" if row["state"] == "unread" else row["state"]}
