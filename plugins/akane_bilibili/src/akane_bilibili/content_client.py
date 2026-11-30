"""Pinned SDK adapters for public content, dynamic posts and typed comments."""

from __future__ import annotations

from .client_errors import BilibiliError


class ContentClient:
    """Uses SdkClient's authenticated transport and bounded error boundary."""

    async def dynamic_feed(self, uid: str, offset: str, credentials: dict) -> dict:
        from bilibili_api import dynamic
        credential = self.Credential(**credentials)
        if uid:
            request = self.user.User(int(uid), credential).get_dynamics_new(offset=offset)
        else:
            request = dynamic.get_dynamic_page_info(credential, _type=dynamic.DynamicType.ALL,
                                                   offset=int(offset) if offset else None)
        return await self._request(request, operation="dynamic_feed")

    async def dynamic_info(self, dynamic_id: str, credentials: dict) -> dict:
        from bilibili_api import dynamic
        return await self._request(dynamic.Dynamic(int(dynamic_id), self.Credential(**credentials)).get_info(),
                                   operation="dynamic_detail")

    async def dynamic_reactions(self, dynamic_id: str, kind: str, page: int, offset: str, credentials: dict):
        from bilibili_api import dynamic
        item = dynamic.Dynamic(int(dynamic_id), self.Credential(**credentials))
        request = item.get_likes(pn=page, ps=20) if kind == "likes" else item.get_reposts(offset=offset or "0")
        return await self._request(request, operation="dynamic_" + kind)

    async def publish_dynamic(self, request: dict, images: list[bytes], credentials: dict):
        from bilibili_api import dynamic
        info = dynamic.BuildDynamic.empty()
        if request["text"]:
            info.add_plain_text(request["text"])
        for uid in request["mention_uids"]:
            info.add_plain_text(" ").add_at(uid=int(uid))
        for data in images:
            info.add_image(self.picture(data))
        if request["topic_id"]:
            info.set_topic(int(request["topic_id"]))
        return await self._request(dynamic.send_dynamic(info, self.Credential(**credentials)), operation="dynamic_publish")

    @staticmethod
    def picture(data: bytes):
        from io import BytesIO
        from bilibili_api import Picture
        from PIL import Image, UnidentifiedImageError
        try:
            with Image.open(BytesIO(data)) as image:
                if image.format not in ("PNG", "JPEG", "MPO", "WEBP") or image.width * image.height > 36_000_000:
                    raise BilibiliError("image_format_unsupported")
                image.verify()
            with Image.open(BytesIO(data)) as image:
                image.load()
                format = "jpg" if image.format in ("JPEG", "MPO") else image.format.lower()
                return Picture(height=image.height, width=image.width, imageType=format,
                               size=int(round(len(data) / 1024)), url="bytes://", content=data)
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            raise BilibiliError("image_invalid") from None

    async def change_dynamic(self, dynamic_id: str, action: str, credentials: dict, *, text: str = ""):
        from bilibili_api import dynamic
        item = dynamic.Dynamic(int(dynamic_id), self.Credential(**credentials))
        calls = {"like": lambda: item.set_like(True), "unlike": lambda: item.set_like(False),
                 "save": lambda: item.set_favorite(True), "unsave": lambda: item.set_favorite(False),
                 "delete": item.delete, "pin": item.set_top, "unpin": item.remove_top,
                 "repost": lambda: item.repost(text=text)}
        return await self._request(calls[action](), operation="dynamic_" + action)

    async def comments_for(self, oid: int, resource_type: int, page: int, order: str, credentials: dict):
        return await self._request(self.comment.get_comments(oid, self.comment.CommentResourceType(resource_type),
            page_index=page, order=self.comment.OrderType.LIKE if order == "likes" else self.comment.OrderType.TIME,
            credential=self.Credential(**credentials)), operation="comments_read")

    async def comment_detail_for(self, oid: int, resource_type: int, rpid: int, credentials: dict):
        from bilibili_api.utils.network import Api
        raw = await self._request(Api(url="https://api.bilibili.com/x/v2/reply/detail", method="GET",
            credential=self.Credential(**credentials)).update_params(type=resource_type, oid=oid, root=rpid).result,
            operation="comment_detail")
        if not isinstance(raw, dict) or not isinstance(raw.get("root"), dict):
            raise BilibiliError("comment_detail_response_invalid")
        candidates = [raw["root"], *(raw["root"].get("replies") or [])]
        row = next((row for row in candidates if str(row["rpid"]) == str(rpid)), None)
        if row is None:
            raise BilibiliError("comment_not_in_detail")
        return row

    async def comment_thread_for(self, oid: int, resource_type: int, root: int, page: int, credentials: dict):
        return await self._request(self.comment.Comment(oid, self.comment.CommentResourceType(resource_type), root,
            credential=self.Credential(**credentials)).get_sub_comments(page_index=page, page_size=20),
            operation="comment_thread")

    async def send_comment_for(self, oid: int, resource_type: int, text: str, root: int, parent: int,
                               credentials: dict, images: list[bytes] | None = None):
        return await self._request(self.comment.send_comment(text, oid, self.comment.CommentResourceType(resource_type),
            root=root or None, parent=parent or None, credential=self.Credential(**credentials),
            pic=[self.picture(data) for data in images or []] or None), operation="comment_submit")

    async def change_comment(self, oid: int, resource_type: int, rpid: int, action: str, credentials: dict):
        item = self.comment.Comment(oid, self.comment.CommentResourceType(resource_type), rpid,
                                    credential=self.Credential(**credentials))
        calls = {"like": lambda: item.like(True), "unlike": lambda: item.like(False),
                 "dislike": lambda: item.hate(True), "undislike": lambda: item.hate(False),
                 "pin": lambda: item.pin(True), "unpin": lambda: item.pin(False), "delete": item.delete}
        return await self._request(calls[action](), operation="comment_" + action)

    async def user_info(self, uid: str, kind: str, page: int, credentials: dict):
        item = self.user.User(int(uid), self.Credential(**credentials))
        calls = {"profile": item.get_user_info, "videos": lambda: item.get_videos(pn=page, ps=20),
                 "articles": lambda: item.get_articles(pn=page, ps=20), "stats": item.get_relation_info,
                 "notice": item.get_space_notice}
        return await self._request(calls[kind](), operation="user_" + kind)

    async def search_content(self, query: str, kind: str, page: int, credentials: dict):
        types = {"users": self.search.SearchObjectType.USER, "articles": self.search.SearchObjectType.ARTICLE,
                 "videos": self.search.SearchObjectType.VIDEO, "live_rooms": self.search.SearchObjectType.LIVE}
        return await self._request(self.search.search_by_type(query, search_type=types[kind], page=page, page_size=20),
                                   operation="search_" + kind)

    async def article_info(self, article_id: str, credentials: dict):
        from bilibili_api import article
        return await self._request(article.Article(int(article_id), credential=self.Credential(**credentials)).get_all(),
                                   operation="article_read")

    async def recommended_videos(self, bvid: str, credentials: dict):
        from bilibili_api import homepage
        credential = self.Credential(**credentials)
        request = self.video.Video(bvid=bvid, credential=credential).get_related() if bvid else homepage.get_videos(credential)
        return await self._request(request, operation="related_videos" if bvid else "home_recommendations")

    async def danmakus(self, bvid: str, part: int, segment: int, credentials: dict):
        item = self.video.Video(bvid=bvid, credential=self.Credential(**credentials))
        rows = await self._request(item.get_danmakus(page_index=part - 1, from_seg=segment, to_seg=segment),
                                   operation="danmaku_read")
        return [{"danmaku_id": str(row.id_), "text": row.text, "at_seconds": row.dm_time,
                 "sent_at": row.send_time, "mode": row.mode.value if hasattr(row.mode, "value") else row.mode}
                for row in rows]

    async def send_danmaku(self, bvid: str, part: int, text: str, at_seconds: float, credentials: dict):
        from bilibili_api import Danmaku
        return await self._request(self.video.Video(bvid=bvid, credential=self.Credential(**credentials)).send_danmaku(
            page_index=part - 1, danmaku=Danmaku(text, dm_time=at_seconds)), operation="danmaku_send")

    async def recall_danmaku(self, bvid: str, part: int, danmaku_id: str, credentials: dict):
        return await self._request(self.video.Video(bvid=bvid, credential=self.Credential(**credentials)).recall_danmaku(
            page_index=part - 1, dmid=int(danmaku_id)), operation="danmaku_recall")

    async def personal_data(self, kind: str, cursor: dict, credentials: dict):
        from bilibili_api import user
        credential = self.Credential(**credentials)
        if kind == "history":
            from bilibili_api.user import HistoryBusinessType, HistoryType
            business = HistoryBusinessType(cursor["business"]) if cursor.get("business") else None
            history_type = HistoryType(cursor["type"]) if cursor.get("type") else HistoryType.ALL
            return await self._request(user.get_self_history_new(credential, history_type, ps=20,
                view_at=cursor.get("view_at"), max=cursor.get("max"), business=business), operation=kind)
        if kind == "watch_later":
            return await self._request(user.get_toview_list(credential), operation=kind)
        if kind == "coins":
            return {"coins": await self._request(user.get_self_coins(credential), operation=kind)}
        if kind == "likes_received":
            from bilibili_api import session
            return await self._request(session.get_likes(credential, last_id=cursor.get("id"),
                                                        like_time=cursor.get("time")), operation=kind)
        raise BilibiliError("personal_data_kind_invalid")

    async def account_write(self, action: str, values: dict, credentials: dict):
        from bilibili_api import favorite_list
        credential = self.Credential(**credentials)
        if action == "watch_later_add" or action == "watch_later_remove":
            video = self.video.Video(bvid=values["bvid"], credential=credential)
            request = video.add_to_toview() if action == "watch_later_add" else video.delete_from_toview()
        elif action == "favorite_create":
            request = favorite_list.create_video_favorite_list(values["title"], values.get("introduction", ""),
                private=values.get("private", False), credential=credential)
        elif action == "favorite_update":
            request = favorite_list.modify_video_favorite_list(int(values["folder_id"]), values["title"],
                values.get("introduction", ""), private=values.get("private", False), credential=credential)
        elif action == "favorite_delete":
            request = favorite_list.delete_video_favorite_list([int(values["folder_id"])], credential)
        elif action in ("favorite_remove_video", "favorite_copy_video", "favorite_move_video"):
            media_id = int(values["folder_id"])
            aids = [int(values["aid"])]
            if action == "favorite_remove_video":
                request = favorite_list.delete_video_favorite_list_content(media_id, aids, credential)
            elif action == "favorite_copy_video":
                request = favorite_list.copy_video_favorite_list_content(
                    media_id, int(values["target_folder_id"]), aids, credential)
            else:
                request = favorite_list.move_video_favorite_list_content(
                    media_id, int(values["target_folder_id"]), aids, credential)
        else:
            raise BilibiliError("account_action_invalid")
        return await self._request(request, operation=action)
