"""Signed QQ routing validation shared by business tools and memory policy."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from companion_v01.conversation.references import ConversationReferenceAuthority, verified_qq_origin
from companion_v01.tools.contracts import ToolExecutionContext


class VerifiedQQOriginTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.authority = ConversationReferenceAuthority(self.root / "key", instance_id="a")

    def context(self, *, user=10002, group=0):
        profile = f"qq_group_shared_{group}" if group else "master" if user == 10002 else f"qq_{user}"
        session = profile if group or user == 10002 else f"qq_pri_{user}"
        reference = self.authority.issue_qq(profile_user_id=profile, session_id=session,
            character_pack_id="service:shopkeeper:cecilia", user_id=user, group_id=group,
            actor_stable_id=f"qq:{user}")
        return ToolExecutionContext(profile_user_id=profile, session_id=session, now_ts=1, visual_payload={},
            character_pack_id="service:shopkeeper:cecilia", client_mode="qq_text",
            request_context={"_memory_qq_ref": reference})

    def verify(self, context, *, authority=None, master="10002"):
        return verified_qq_origin(context, master_qq=master,
                                  resolve_origin=(authority or self.authority).resolve)

    def test_live_direct_owner_other_and_group_keep_original_identity(self):
        for user, group in ((10002, 0), (10003, 0), (10002, 42), (10003, 42)):
            with self.subTest(user=user, group=group):
                origin = self.verify(self.context(user=user, group=group))
                self.assertEqual(origin["actor"], f"qq:{user}" if group else "")
                self.assertEqual(origin["kind"], "group" if group else "direct")
                self.assertEqual(origin["recipient"], f"group:{group}" if group else f"user:{user}")

    def test_signed_context_cannot_be_reused_for_another_profile_session_or_character(self):
        ctx = self.context()
        for key, value in (("profile_user_id", "qq_10003"), ("session_id", "other"),
                           ("character_pack_id", "service:shopkeeper:reimu")):
            with self.subTest(key=key):
                self.assertIsNone(self.verify(replace(ctx, **{key: value})))

    def test_group_session_must_match_signed_recipient_even_for_valid_signature(self):
        ctx = self.context(group=42)
        reference = self.authority.issue_qq(profile_user_id=ctx.profile_user_id, session_id="wrong",
            character_pack_id=ctx.character_pack_id, user_id=10002, group_id=42)
        self.assertIsNone(self.verify(replace(ctx, session_id="wrong", request_context={"_memory_qq_ref": reference})))

    def test_direct_route_and_owner_change_reject_previous_master_mapping(self):
        self.assertIsNone(self.verify(self.context(), master="10003"))
        self.assertIsNone(self.verify(self.context(user=10003), master="10003"))

    def test_opaque_reference_requires_original_instance_key_and_signature(self):
        ctx = self.context()
        other = ConversationReferenceAuthority(self.root / "other", instance_id="a")
        self.assertIsNone(self.verify(ctx, authority=other))
        other_instance = ConversationReferenceAuthority(self.root / "key", instance_id="b")
        self.assertIsNone(self.verify(ctx, authority=other_instance))
        ref = ctx.request_context["_memory_qq_ref"]
        damaged = ref[:16] + ("A" if ref[16] != "A" else "B") + ref[17:]
        self.assertIsNone(self.verify(replace(ctx, request_context={"_memory_qq_ref": damaged})))

    def test_client_actor_markers_and_delivery_do_not_replace_host_reference(self):
        ctx = self.context()
        for request in (None, {}, {"actor_stable_id": "qq:10002", "qq_delivery_context": {"user_id": 10002}},
                        {"_memory_qq_ref": 42}, {"_memory_qq_ref": "not-a-reference"}):
            with self.subTest(request=request):
                self.assertIsNone(self.verify(replace(ctx, request_context=request)))

    def test_desktop_reference_is_not_a_qq_business_authority(self):
        ctx = self.context()
        reference = self.authority.issue_desktop(profile_user_id=ctx.profile_user_id,
            session_id=ctx.session_id, character_pack_id=ctx.character_pack_id)
        self.assertIsNone(self.verify(replace(ctx, request_context={"_memory_qq_ref": reference})))


if __name__ == "__main__":
    unittest.main()
