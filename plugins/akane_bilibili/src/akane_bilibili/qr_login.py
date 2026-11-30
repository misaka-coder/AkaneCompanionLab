"""Web QR protocol, including the cross-domain ticket exchange after scanning.

SDK 17.4.2 only extracts query-string cookies. New successful poll responses
carry a one-use crossDomain ticket instead; retain it through transient failures
and exchange it before authenticated identity verification in Accounts.
"""

from __future__ import annotations

from io import BytesIO
from urllib.parse import parse_qs, urlparse

import httpx
import qrcode

from .client import BilibiliError


_PASSPORT = "https://passport.bilibili.com"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": _PASSPORT + "/",
}
_COOKIE_FIELDS = {"SESSDATA": "sessdata", "bili_jct": "bili_jct", "DedeUserID": "dedeuserid",
                  "buvid3": "buvid3", "buvid4": "buvid4"}


class WebQrLogin:
    def __init__(self, request, *, transport=None):
        self._request, self._transport = request, transport
        self._key = ""
        self._completed_poll: dict | None = None
        self._credentials: dict | None = None

    async def _get(self, url: str, *, params: dict | None = None) -> httpx.Response:
        # A fresh cookie jar prevents another owner/role's login being inherited.
        # Redirects remain disabled: the exchange response itself issues cookies.
        async with httpx.AsyncClient(headers=_HEADERS, follow_redirects=False,
                                     timeout=None, transport=self._transport) as client:
            response = await client.get(url, params=params)
            if response.status_code not in (200, 302):
                response.raise_for_status()
            return response

    async def _api(self, action: str, operation: str, *, params=None) -> dict:
        response = await self._request(self._get(_PASSPORT + "/x/passport-login/web/qrcode/" + action,
                                                 params=params), operation=operation)
        try:
            body = response.json()
        except ValueError:
            raise BilibiliError("login_response_invalid", details={"operation": operation}) from None
        if not isinstance(body, dict) or not isinstance(body.get("code"), int):
            raise BilibiliError("login_response_invalid", details={"operation": operation})
        if body.get("code") != 0:
            reason = "platform_risk_control" if body["code"] in (412, -412) else "platform_rejected"
            raise BilibiliError(reason, details={"operation": operation, "platform_code": body["code"]})
        if not isinstance(body.get("data"), dict):
            raise BilibiliError("login_response_invalid", details={"operation": operation})
        return body["data"]

    async def start(self) -> bytes:
        data = await self._api("generate", "login_start")
        if (not isinstance(data.get("qrcode_key"), str) or not data["qrcode_key"]
                or not isinstance(data.get("url"), str) or not data["url"]):
            raise BilibiliError("login_response_invalid", details={"operation": "login_start"})
        self._key = data["qrcode_key"]
        image = BytesIO()
        qrcode.make(data["url"]).save(image, format="PNG")
        return image.getvalue()

    async def poll(self) -> tuple[str, dict | None]:
        if self._credentials is not None:
            return "done", dict(self._credentials)
        if self._completed_poll is None:
            data = await self._api("poll", "login_poll", params={"qrcode_key": self._key,
                                                               "source": "main-fe-header"})
            state = data.get("code")
            if not isinstance(state, int):
                raise BilibiliError("login_response_invalid", details={"operation": "login_poll"})
            waiting = {86101: "scan", 86090: "confirm", 86038: "timeout"}
            if state in waiting:
                return waiting[state], None
            if state != 0:
                raise BilibiliError("login_state_unknown", details={"operation": "login_poll", "platform_code": state})
            # A successful poll consumes the QR key; never poll it again while
            # retrying an exchange. Neither URL nor refresh token leaves memory.
            self._completed_poll = {"url": data.get("url"), "refresh_token": data.get("refresh_token", "")}
            self._key = ""
        data = self._completed_poll
        url = data.get("url")
        if not isinstance(url, str):
            raise BilibiliError("login_response_invalid", details={"operation": "login_exchange"})
        try:
            parsed = urlparse(url)
            port = parsed.port
        except ValueError:
            raise BilibiliError("login_exchange_source_invalid") from None
        if (parsed.scheme != "https" or parsed.hostname != "passport.biligame.com"
                or port not in (None, 443) or parsed.username or parsed.password or parsed.fragment
                or parsed.path not in ("/crossDomain", "/x/passport-login/web/crossDomain")):
            raise BilibiliError("login_exchange_source_invalid")
        query = parse_qs(parsed.query)
        if "SESSDATA" in query:
            # Explicit support for the older externally supplied response format.
            cookies = {name: values[0] for name, values in query.items()}
        elif query.get("ticket"):
            response = await self._request(self._get(url), operation="login_exchange")
            cookies = dict(response.cookies)
        else:
            raise BilibiliError("login_response_invalid", details={"operation": "login_exchange"})
        credentials = {field: cookies.get(cookie, "") for cookie, field in _COOKIE_FIELDS.items()}
        if not all(credentials[field] for field in ("sessdata", "bili_jct", "dedeuserid")):
            raise BilibiliError("login_credential_incomplete", details={"operation": "login_exchange"})
        if not isinstance(data["refresh_token"], str):
            raise BilibiliError("login_response_invalid", details={"operation": "login_exchange"})
        credentials["ac_time_value"] = data["refresh_token"]
        self._credentials = credentials
        self._completed_poll = None
        return "done", dict(credentials)
