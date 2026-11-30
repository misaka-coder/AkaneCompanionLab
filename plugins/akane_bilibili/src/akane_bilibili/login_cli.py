"""Local account bootstrap using the same login service as the plugin tools.

This is a local administrator command, not a model tool or a remote identity API.
Storage and owner/character coordinates must be explicitly supplied by the host
operator; subsequent plugin calls still pass the host's ordinary owner admission.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from .account import Accounts
from .client import BilibiliError, SdkClient
from .ledger import BilibiliStore


async def login(args, *, client, output=print, sleep=asyncio.sleep):
    store = BilibiliStore(args.storage_dir)
    accounts = Accounts(store, client)
    scope = json.dumps([args.owner_profile, args.character], ensure_ascii=False)
    ticket, image = await accounts.start(scope, args.expected_uid)
    args.qr_output.parent.mkdir(parents=True, exist_ok=True)
    args.qr_output.write_bytes(image)
    output(json.dumps({**ticket, "qr_path": str(args.qr_output.resolve())}, ensure_ascii=False), flush=True)
    previous = "scan_required"
    failures = 0
    while True:
        try:
            result = await accounts.poll(scope, ticket["login_ref"])
        except BilibiliError as exc:
            failures += 1
            if not exc.retryable or failures > 3:
                raise
            output(json.dumps({"status": "retrying", "reason": exc.reason,
                               "attempt": failures, **exc.details}), flush=True)
            await sleep(3)
            continue
        failures = 0
        if result["status"] != previous:
            output(json.dumps(result, ensure_ascii=False), flush=True)
            previous = result["status"]
        if result["status"] == "authenticated":
            return 0
        if result["status"] == "expired":
            return 1
        await sleep(3)


def main():
    parser = argparse.ArgumentParser(description="Locally bind a Bilibili account without a model request or QQ message.")
    parser.add_argument("--storage-dir", required=True, type=Path, help="Existing host-owned plugin data directory")
    parser.add_argument("--owner-profile", required=True)
    parser.add_argument("--character", required=True)
    parser.add_argument("--expected-uid", required=True)
    parser.add_argument("--qr-output", required=True, type=Path)
    args = parser.parse_args()

    async def run():
        client = SdkClient()
        try:
            return await login(args, client=client)
        finally:
            await client.get_client().close()

    try:
        code = asyncio.run(run())
    except BilibiliError as exc:
        print(json.dumps({"status": "failed", "reason": exc.reason, **exc.details}))
        code = 2
    except OSError:
        print(json.dumps({"status": "failed", "reason": "bilibili_storage_failed"}))
        code = 2
    raise SystemExit(code)


if __name__ == "__main__":
    main()
