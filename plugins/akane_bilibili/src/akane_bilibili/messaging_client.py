"""Private-message protocol for the pinned SDK; no polling loop or retries."""

from __future__ import annotations


class MessagingClient:
    async def private_sessions(self, before_ts: int, credentials: dict) -> dict:
        from bilibili_api.utils.network import Api

        params = dict(session_type=4, group_fold=1, unfollow_fold=0, sort_rule=2,
                      size=20, build=0, mobi_app="web")
        if before_ts:
            params["end_ts"] = before_ts
        return await self._request(Api(**self.session.API["session"]["get"],
            credential=self.Credential(**credentials)).update_params(**params).result,
            operation="private_sessions")

    async def private_messages(self, uid: str, before_seqno: int, credentials: dict) -> dict:
        from bilibili_api.utils.network import Api

        params = dict(talker_id=int(uid), session_type=1, size=30, begin_seqno=0)
        if before_seqno:
            params["end_seqno"] = before_seqno
        return await self._request(Api(**self.session.API["session"]["fetch"],
            credential=self.Credential(**credentials)).update_params(**params).result,
            operation="private_messages")

    async def send_private_message(self, uid: str, text: str, image: bytes | None, credentials: dict) -> dict:
        credential = self.Credential(**credentials)
        content = self.picture(image) if image is not None else text
        kind = self.session.EventType.PICTURE if image is not None else self.session.EventType.TEXT
        return await self._request(self.session.send_msg(credential, int(uid), kind, content),
                                   operation="private_message_submit")
