"""Durable platform write receipts; this is not a second host job system."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from .client import BilibiliError


# None keeps the action ledger without enforcing a local daily count.
DAILY_LIMITS = {
    "like": 10, "favorite": 5, "follow": 3, "comment": None, "coin": 2,
    "dynamic_publish": 3, "dynamic_repost": 5, "dynamic_like": 10, "dynamic_favorite": 5,
    "dynamic_delete": 3, "dynamic_pin": 5, "comment_like": 10, "comment_hate": 5,
    "comment_pin": 5, "comment_delete": 3, "danmaku": 10,
    "watch_later": 20, "favorite_manage": 5, "social_manage": 10,
    "private_message": None,
}
LEASE_SECONDS = 120


class Operations:
    def __init__(self, store, *, clock=time.time):
        self.store, self.clock = store, clock
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS operations (
                    ref TEXT PRIMARY KEY, scope TEXT NOT NULL, uid TEXT NOT NULL,
                    action TEXT NOT NULL, target TEXT NOT NULL, request TEXT NOT NULL,
                    state TEXT NOT NULL, phase TEXT NOT NULL, created REAL NOT NULL,
                    expires REAL NOT NULL, day TEXT NOT NULL, cost INTEGER NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}');
                CREATE INDEX IF NOT EXISTS operation_account ON operations(uid, action, target);
            """)

    @staticmethod
    def decode(row) -> dict:
        return {**dict(row), "request": json.loads(row["request"]), "detail": json.loads(row["detail"])}

    def _expire(self, db, uid: str):
        # A killed worker cannot send again. Preparing means no write was begun;
        # submitting may already have reached Bilibili and must stay unresolved.
        db.execute("UPDATE operations SET state=CASE WHEN phase='preparing' THEN 'failed' ELSE 'unknown' END, "
                   "detail=json_set(detail,'$.reason','operation_interrupted') "
                   "WHERE uid=? AND state='running' AND expires<=?", (uid, self.clock()))

    def reserve(self, scope: str, uid: str, action: str, target: str, request: dict) -> tuple[dict, bool]:
        encoded = json.dumps(request, ensure_ascii=False, sort_keys=True)
        now = self.clock()
        day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db, uid)
            previous = db.execute("SELECT * FROM operations WHERE uid=? AND action=? AND target=? "
                                  "AND (state IN ('running','unknown','accepted') OR "
                                  "action='private_message' OR "
                                  "(action='comment' AND json_extract(request,'$.text')=? AND state='confirmed')) "
                                  "ORDER BY created DESC LIMIT 1", (uid, action, target, request.get("text"))).fetchone()
            if previous is not None:
                if previous["scope"] != scope:
                    raise BilibiliError("account_operation_unresolved")
                return self.decode(previous), False
            active = db.execute("SELECT ref,scope FROM operations WHERE uid=? AND state='running' LIMIT 1", (uid,)).fetchone()
            if active:
                raise BilibiliError("account_operation_busy", retryable=True,
                                    details={"operation_ref": active["ref"]} if active["scope"] == scope else {})
            db.execute("INSERT INTO sequences(kind,number) VALUES ('bop',1) ON CONFLICT(kind) DO UPDATE SET number=number+1")
            ref = "bop" + str(db.execute("SELECT number FROM sequences WHERE kind='bop'").fetchone()[0])
            db.execute("INSERT INTO operations(ref,scope,uid,action,target,request,state,phase,created,expires,day,cost) "
                       "VALUES (?,?,?,?,?,?,'running','preparing',?,?,?,?)",
                       (ref, scope, uid, action, target, encoded, now, now + LEASE_SECONDS, day, 0))
            row = db.execute("SELECT * FROM operations WHERE ref=?", (ref,)).fetchone()
        return self.decode(row), True

    def submitting(self, row: dict, cost: int) -> dict:
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            limit = DAILY_LIMITS[row["action"]]
            if limit is not None:
                used = db.execute("SELECT COALESCE(SUM(cost),0) FROM operations WHERE uid=? AND action=? AND day=? "
                                  "AND state NOT IN ('failed','unchanged') AND ref<>?",
                                  (row["uid"], row["action"], row["day"], row["ref"])).fetchone()[0]
                if used + cost > limit:
                    raise BilibiliError("daily_interaction_limit", details={"action": row["action"],
                        "limit": limit, "day_utc": row["day"]})
            changed = db.execute("UPDATE operations SET phase='submitting',cost=?,detail=?,expires=? "
                                 "WHERE ref=? AND state='running' AND phase='preparing' AND expires>?",
                                 (cost, json.dumps(row["detail"]), self.clock() + LEASE_SECONDS,
                                  row["ref"], self.clock()))
            if changed.rowcount != 1:
                raise BilibiliError("operation_lease_expired")
        return {**row, "phase": "submitting", "cost": cost}

    def get(self, scope: str, uid: str, ref: str) -> dict:
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db, uid)
            row = db.execute("SELECT * FROM operations WHERE ref=? AND scope=? AND uid=?", (ref, scope, uid)).fetchone()
        if row is None:
            raise BilibiliError("operation_unknown")
        return self.decode(row)

    def update(self, row: dict, *, state: str, phase: str = "settled", detail: dict | None = None, cost: int | None = None) -> dict:
        detail = row["detail"] if detail is None else detail
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE operations SET state=?,phase=?,detail=?,expires=?,cost=? "
                       "WHERE ref=? AND scope=? AND uid=? AND state=? AND phase=?",
                       (state, phase, json.dumps(detail, ensure_ascii=False), self.clock() + LEASE_SECONDS,
                        row["cost"] if cost is None else cost, row["ref"], row["scope"], row["uid"], row["state"], row["phase"]))
            current = db.execute("SELECT * FROM operations WHERE ref=?", (row["ref"],)).fetchone()
        # An older readback must not downgrade another reader's confirmed result.
        return self.decode(current)

    def supersede_accepted(self, scope: str, uid: str, action: str, target: str) -> None:
        """Mark an accepted opposite state as superseded by a later platform write."""
        with self.store.connect() as db:
            db.execute("UPDATE operations SET state='superseded',phase='settled', "
                       "detail=json_set(detail,'$.superseded',true) "
                       "WHERE scope=? AND uid=? AND action=? AND target=? AND state='accepted'",
                       (scope, uid, action, target))

    @staticmethod
    def receipt(row: dict) -> dict:
        return {"operation_ref": row["ref"], "action": row["action"], "target": row["target"],
                "status": row["state"], **row["detail"]}
