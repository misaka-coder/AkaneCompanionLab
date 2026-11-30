"""QR login, authenticated identity checking and owner/character account scope."""

from __future__ import annotations

import json
import asyncio
import time
from typing import Any, Callable

from .client import BilibiliError
from .ledger import BilibiliStore


def account_scope(invocation: Any) -> str:
    owner = invocation.authorization_profile_user_id
    if not owner or invocation.global_scope:
        raise BilibiliError("account_context_required")
    # Host owner_only admission is authoritative. This key only partitions storage.
    return json.dumps([owner, invocation.character_pack_id], ensure_ascii=False)


class Accounts:
    def __init__(self, store: BilibiliStore, client: Any, *, clock: Callable = time.time):
        self.store, self.client, self.clock = store, client, clock
        self._pending: dict[str, dict] = {}
        self._login_lock = asyncio.Lock()

    def require(self, scope: str) -> dict:
        account = self.store.account(scope)
        if account is None:
            raise BilibiliError("account_not_bound")
        return account

    async def status(self, scope: str) -> dict:
        account = self.store.account(scope)
        if account is None:
            return {"status": "not_bound"}
        me = await self.client.me(account["credentials"])
        if str(me.get("mid", "")) != account["uid"]:
            raise BilibiliError("authenticated_account_mismatch")
        return {"status": "authenticated", "uid": account["uid"], "name": str(me["name"])}

    async def start(self, scope: str, expected_uid: str) -> tuple[dict, bytes]:
        async with self._login_lock:
            return await self._start(scope, expected_uid)

    async def _start(self, scope: str, expected_uid: str) -> tuple[dict, bytes]:
        if not expected_uid.isascii() or not expected_uid.isdigit() or int(expected_uid) < 1:
            raise BilibiliError("expected_uid_required")
        account = self.store.account(scope)
        if account is not None and account["uid"] != expected_uid:
            raise BilibiliError("account_binding_conflict")
        # Only one live ticket per account scope; another role has its own ticket.
        for ref in [ref for ref, item in self._pending.items()
                    if item["scope"] == scope or item["poll_before"] <= self.clock()]:
            del self._pending[ref]
        ticket = await self.client.start_login()
        ref = self.store.reference("login")
        poll_before = int(self.clock()) + 180
        self._pending[ref] = {"scope": scope, "uid": expected_uid, "ticket": ticket, "poll_before": poll_before}
        return {"status": "scan_required", "login_ref": ref, "expected_uid": expected_uid,
                "poll_before": poll_before}, ticket.image

    async def poll(self, scope: str, ref: str) -> dict:
        async with self._login_lock:
            return await self._poll(scope, ref)

    async def _poll(self, scope: str, ref: str) -> dict:
        pending = self._pending.get(ref)
        if pending is None or pending["scope"] != scope:
            raise BilibiliError("login_reference_unavailable")
        if "result" in pending:
            return dict(pending["result"])
        if pending["poll_before"] <= self.clock():
            del self._pending[ref]
            return {"status": "expired", "login_ref": ref}
        if "credentials" not in pending:
            state, credentials = await self.client.poll_login(pending["ticket"])
            if state == "timeout":
                del self._pending[ref]
                return {"status": "expired", "login_ref": ref}
            if state != "done":
                return {"status": {"scan": "scan_required", "confirm": "confirmation_required"}[state], "login_ref": ref}
            # The platform has completed the scan. A transient self-info failure
            # should retry verification, not consume the QR login again.
            pending["credentials"] = credentials
            pending.pop("ticket")
        me = await self.client.me(pending["credentials"])
        if str(me.get("mid", "")) != pending["uid"]:
            del self._pending[ref]
            raise BilibiliError("scanned_account_mismatch")
        self.store.save_account(scope, pending["uid"], str(me["name"]), pending["credentials"])
        result = {"status": "authenticated", "uid": pending["uid"], "name": str(me["name"])}
        pending.pop("credentials")
        pending["result"] = result
        return dict(result)
