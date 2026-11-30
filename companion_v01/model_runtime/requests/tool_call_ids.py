"""Request-local aliases for OpenAI Chat/Responses correlation IDs over 64 chars.

Durable IDs, invocation receipts and private continuation carriers stay original.
Only the final wire correlation fields are rewritten, after opaque replay expands;
provider item IDs, arguments, signatures and ordinary message content are untouched.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
from typing import Any, Literal


MAX_TOOL_CALL_ID_CHARS = 64


def bound_tool_call_ids(
    messages: list[dict[str, Any]], *, protocol: Literal["chat", "responses"]
) -> list[dict[str, Any]]:
    """Alias the call and result together without truncation or source mutation.

    Reserve *all* existing legal IDs first, including IDs appearing later in the
    request. Deterministic digest aliases avoid common-prefix collisions; if a
    legal ID already equals a digest, salt until an unused wire ID is found.
    This does not repair missing pairs: the existing isolation boundary owns it.
    """
    if protocol not in {"chat", "responses"}:
        raise ValueError("tool_call_id_protocol_unsupported")

    def fields(rows):
        for row in rows:
            if not isinstance(row, dict):
                continue
            if protocol == "responses":
                if row.get("type") in {"function_call", "function_call_output"}:
                    yield row, "call_id"
            else:
                if row.get("role") == "assistant":
                    for call in row.get("tool_calls") or []:
                        if isinstance(call, dict):
                            yield call, "id"
                elif row.get("role") == "tool":
                    yield row, "tool_call_id"

    identities = {value for row, key in fields(messages)
                  if isinstance(value := row.get(key), str) and value}
    long_ids = sorted(value for value in identities if len(value) > MAX_TOOL_CALL_ID_CHARS)
    if not long_ids:
        return messages
    used = identities.difference(long_ids)
    aliases = {}
    for identity in long_ids:
        salt = 0
        while True:
            material = identity if salt == 0 else f"{identity}\x00{salt}"
            candidate = hashlib.sha256(material.encode("utf-8", errors="surrogatepass")).hexdigest()
            if candidate not in used:
                break
            salt += 1
        used.add(candidate)
        aliases[identity] = candidate
    result = deepcopy(messages)
    for row, key in fields(result):
        value = row.get(key)
        if isinstance(value, str) and value in aliases:
            row[key] = aliases[value]
    return result
