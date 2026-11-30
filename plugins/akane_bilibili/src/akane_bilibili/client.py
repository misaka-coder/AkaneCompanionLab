"""The pinned bilibili-api-python protocol boundary and sanitized failures."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable
from urllib.parse import urlparse
from .client_errors import BilibiliError
from .content_client import ContentClient
from .messaging_client import MessagingClient


@dataclass
class LoginTicket:
    provider: Any
    image: bytes


class SdkClient(ContentClient, MessagingClient):
    """All external calls are bounded; SDK exception messages stay private."""

    def __init__(self, *, timeout: float = 20):
        from bilibili_api import Credential, comment, favorite_list, hot, search, select_client, session, user, video
        from bilibili_api.utils.network import get_client

        select_client("httpx")
        self.Credential = Credential
        self.comment, self.hot = comment, hot
        self.search, self.session, self.user, self.video = search, session, user, video
        self.favorite_list = favorite_list
        self.get_client = get_client
        self.timeout = timeout

    async def _request(self, request: Awaitable, *, operation: str = "request"):
        try:
            return await asyncio.wait_for(request, timeout=self.timeout)
        except asyncio.CancelledError:
            raise
        except BilibiliError:
            raise
        except TimeoutError:
            raise BilibiliError("bilibili_timeout", retryable=True,
                                details={"operation": operation}) from None
        except Exception as exc:
            import httpx
            from bilibili_api.exceptions import NetworkException, ResponseCodeException

            # Only controlled diagnostic fields cross this boundary. Provider
            # messages and response bodies may contain credentials or signed URLs.
            details = {"operation": operation, "exception_type": type(exc).__name__}
            if isinstance(exc, ResponseCodeException):
                code = exc.code
                if code == -1 and isinstance(exc.raw, dict) and "code" not in exc.raw and "OK" not in exc.raw:
                    # SDK synthesizes -1 for a malformed successful HTTP body.
                    # It is not evidence that a write was rejected by Bilibili.
                    raise BilibiliError("bilibili_protocol_failed", details=details) from None
                details["platform_code"] = code
                if code == -401 and isinstance(exc.raw, dict):
                    data = exc.raw.get("data")
                    ga_data = data.get("ga_data") if isinstance(data, dict) else None
                    decisions = ga_data.get("decisions") if isinstance(ga_data, dict) else None
                    if isinstance(decisions, list) and any(
                        decision in {"verify_captcha", "verify_captcha_level1", "verify_captcha_level2"}
                        for decision in decisions if isinstance(decision, str)
                    ):
                        # Keep the verification fact, never its voucher, IP or device context.
                        details["platform_verification_required"] = True
                reason = {-101: "login_expired", -111: "csrf_rejected", -412: "platform_risk_control",
                          412: "platform_risk_control", -401: "platform_access_rejected",
                          -404: "content_not_found"}.get(code, "platform_rejected")
                raise BilibiliError(reason, details=details) from None
            if isinstance(exc, (NetworkException, httpx.HTTPStatusError)):
                status = exc.status if isinstance(exc, NetworkException) else exc.response.status_code
                details["http_status"] = status
                reason = "platform_risk_control" if status == 412 else "bilibili_http_failed"
                raise BilibiliError(reason, retryable=status == 429 or status >= 500,
                                    details=details) from None
            if isinstance(exc, httpx.TimeoutException):
                raise BilibiliError("bilibili_timeout", retryable=True, details=details) from None
            if isinstance(exc, httpx.TransportError):
                raise BilibiliError("bilibili_transport_failed", retryable=True, details=details) from None
            raise BilibiliError("bilibili_protocol_failed", details=details) from None

    async def start_login(self) -> LoginTicket:
        from .qr_login import WebQrLogin

        login = WebQrLogin(self._request)
        return LoginTicket(login, await login.start())

    async def poll_login(self, ticket: LoginTicket) -> tuple[str, dict[str, str] | None]:
        return await ticket.provider.poll()

    async def me(self, credentials: dict) -> dict:
        # Authenticated self endpoint; looking up a public UID does not validate login.
        return await self._request(self.user.get_self_info(self.Credential(**credentials)), operation="account_verify")

    async def discover(self, source: str, query: str, page: int, limit: int) -> dict:
        if source == "search":
            return await self._request(self.search.search_by_type(
                query, search_type=self.search.SearchObjectType.VIDEO, page=page, page_size=limit))
        return await self._request(self.hot.get_hot_videos(pn=page, ps=limit))

    async def video_info(self, bvid: str, credentials: dict) -> dict:
        return await self._request(self.video.Video(bvid=bvid, credential=self.Credential(**credentials)).get_info())

    async def subtitles(self, bvid: str, cid: int, credentials: dict) -> dict:
        video = self.video.Video(bvid=bvid, credential=self.Credential(**credentials))
        return await self._request(video.get_subtitle(cid=cid))

    async def subtitle_body(self, url: str) -> dict:
        if url.startswith("//"):
            url = "https:" + url
        parsed = urlparse(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or not (parsed.hostname == "hdslb.com" or parsed.hostname.endswith(".hdslb.com"))):
            raise BilibiliError("subtitle_source_invalid")
        from bilibili_api.exceptions import NetworkException
        from bilibili_api.utils.network import HEADERS

        async def fetch():
            response = await self.get_client().request(method="GET", url=url, headers=HEADERS.copy())
            if response.code != 200:
                # The SDK raw client does not reject HTTP errors itself. Do not
                # parse a CDN denial page as a malformed subtitle document.
                raise NetworkException(response.code, "")
            return response

        response = await self._request(fetch(), operation="subtitle_fetch")
        try:
            body = response.json()
        except (ValueError, TypeError):
            raise BilibiliError("subtitle_response_invalid") from None
        if not isinstance(body, dict):
            raise BilibiliError("subtitle_response_invalid")
        return body

    async def comments(self, aid: int, page: int, credentials: dict) -> dict:
        return await self._request(self.comment.get_comments(
            aid, self.comment.CommentResourceType.VIDEO, page_index=page,
            credential=self.Credential(**credentials)))

    async def notifications(self, kind: str, cursor: dict, credentials: dict) -> dict:
        credential = self.Credential(**credentials)
        if kind == "replies":
            return await self._request(self.session.get_replies(
                credential, last_reply_id=cursor.get("id"), reply_time=cursor.get("time")))
        return await self._request(self.session.get_at(
            credential, last_id=cursor.get("id"), at_time=cursor.get("time")))

    async def favorite_folders(self, uid: str, bvid: str, credentials: dict) -> dict:
        credential = self.Credential(**credentials)
        video = self.video.Video(bvid=bvid, credential=credential) if bvid else None
        return await self._request(self.favorite_list.get_video_favorite_list(int(uid), video=video, credential=credential),
                                   operation="favorite_folders")

    async def favorite_videos(self, folder_id: int, page: int, credentials: dict) -> dict:
        return await self._request(self.favorite_list.get_video_favorite_list_content(
            folder_id, page=page, credential=self.Credential(**credentials)), operation="favorite_videos")

    async def social_list(self, kind: str, uid: str, page: int, credentials: dict) -> dict:
        user = self.user.User(int(uid), credential=self.Credential(**credentials))
        request = user.get_followings(pn=page, ps=20) if kind == "following" else user.get_followers(pn=page, ps=20)
        return await self._request(request, operation=kind)

    async def video_relation(self, bvid: str, credentials: dict) -> dict:
        return await self._request(self.video.Video(bvid=bvid, credential=self.Credential(**credentials)).get_relation(),
                                   operation="video_relation")

    async def set_like(self, bvid: str, liked: bool, credentials: dict):
        return await self._request(self.video.Video(bvid=bvid, credential=self.Credential(**credentials)).like(liked),
                                   operation="like_submit")

    async def set_favorite(self, bvid: str, folder_id: int, saved: bool, credentials: dict):
        video = self.video.Video(bvid=bvid, credential=self.Credential(**credentials))
        return await self._request(video.set_favorite(add_media_ids=[folder_id] if saved else [],
                                                     del_media_ids=[] if saved else [folder_id]), operation="favorite_submit")

    async def user_relation(self, uid: str, credentials: dict) -> dict:
        return await self._request(self.user.User(int(uid), credential=self.Credential(**credentials)).get_relation(),
                                   operation="user_relation")

    async def set_follow(self, uid: str, followed: bool, credentials: dict):
        user = self.user.User(int(uid), credential=self.Credential(**credentials))
        relation = self.user.RelationType.SUBSCRIBE if followed else self.user.RelationType.UNSUBSCRIBE
        return await self._request(user.modify_relation(relation), operation="follow_submit")

    async def social_action(self, uid: str, action: str, credentials: dict):
        from bilibili_api.user import RelationType
        relations = {"block": RelationType.BLOCK, "unblock": RelationType.UNBLOCK,
                     "remove_follower": RelationType.REMOVE_FANS}
        if action not in relations:
            raise BilibiliError("social_action_invalid")
        user = self.user.User(int(uid), credential=self.Credential(**credentials))
        return await self._request(user.modify_relation(relations[action]), operation="social_" + action)

    async def pay_coins(self, bvid: str, coins: int, credentials: dict):
        from bilibili_api.utils.network import Api

        credential = self.Credential(**credentials)
        video = self.video.Video(bvid=bvid, credential=credential)
        # SDK 17.4.2's pay_coin uses `like`; its endpoint contract is `select_like`.
        request = Api(**self.video.API["operate"]["coin"], credential=credential).update_data(
            aid=video.get_aid(), bvid=video.get_bvid(), multiply=coins, select_like=0)
        return await self._request(request.result, operation="coin_submit")

    async def comment_detail(self, aid: int, rpid: int, credentials: dict) -> dict:
        # The pinned SDK has no detail wrapper; use its ordinary API transport.
        from bilibili_api.utils.network import Api
        raw = await self._request(Api(url="https://api.bilibili.com/x/v2/reply/detail", method="GET",
            credential=self.Credential(**credentials)).update_params(type=1, oid=aid, root=rpid).result,
            operation="comment_detail")
        if not isinstance(raw, dict) or not isinstance(raw.get("root"), dict):
            raise BilibiliError("comment_detail_response_invalid")
        root = raw["root"]
        candidates = [root, *(root.get("replies") or [])]
        row = next((row for row in candidates if str(row.get("rpid")) == str(rpid)), None)
        if row is None:
            raise BilibiliError("comment_not_in_detail")
        return row

    async def comment_thread(self, aid: int, root: int, page: int, credentials: dict) -> dict:
        return await self._request(self.comment.Comment(aid, self.comment.CommentResourceType.VIDEO, root,
            credential=self.Credential(**credentials)).get_sub_comments(page_index=page, page_size=20),
            operation="comment_thread")

    async def recent_comments(self, aid: int, credentials: dict) -> dict:
        return await self._request(self.comment.get_comments(aid, self.comment.CommentResourceType.VIDEO,
            page_index=1, order=self.comment.OrderType.TIME, credential=self.Credential(**credentials)),
            operation="recent_comments")

    async def send_comment(self, aid: int, text: str, root: int, parent: int, mention_names: dict, credentials: dict) -> dict:
        if mention_names:
            # Structured mention support is not in SDK 17.4.2's send wrapper.
            # Keep it unavailable until its wire contract has been verified.
            raise BilibiliError("mention_unavailable")
        return await self._request(self.comment.send_comment(text, aid, self.comment.CommentResourceType.VIDEO,
            root=root or None, parent=parent or None, credential=self.Credential(**credentials)), operation="comment_submit")

    async def comment_image(self, url: str) -> tuple[bytes, str]:
        """Read a saved comment/private-message CDN image, without login cookies."""
        from io import BytesIO
        import httpx
        from PIL import Image, UnidentifiedImageError

        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("http://"):
            # Comment APIs still return HTTP CDN URLs; fetch those over HTTPS.
            url = "https://" + url[7:]
        parsed = urlparse(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.port not in (None, 443) or not (
                    parsed.hostname.endswith(".hdslb.com") or parsed.hostname == "message.biliimg.com")):
            raise BilibiliError("comment_image_source_invalid")
        limit = 8 * 1024 * 1024

        async def fetch():
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
                async with client.stream("GET", url, headers={"Referer": "https://www.bilibili.com/"}) as response:
                    response.raise_for_status()
                    if response.status_code != 200:
                        raise BilibiliError("comment_image_http_failed", details={"http_status": response.status_code})
                    data = bytearray()
                    async for part in response.aiter_bytes():
                        data.extend(part)
                        if len(data) > limit:
                            raise BilibiliError("comment_image_too_large", details={"max_bytes": limit})
                    return bytes(data)

        data = await self._request(fetch(), operation="comment_image")
        try:
            with Image.open(BytesIO(data)) as image:
                if image.format not in ("PNG", "JPEG", "MPO", "WEBP", "GIF") or image.width * image.height > 36_000_000:
                    raise BilibiliError("comment_image_format_unsupported")
                # Phone JPEGs may include an MPO gain map; the primary stream is JPEG.
                format = "jpeg" if image.format in ("JPEG", "MPO") else image.format.lower()
                image.verify()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise BilibiliError("comment_image_invalid") from None
        return data, format
