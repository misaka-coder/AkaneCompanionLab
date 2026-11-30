"""Prepare notification sources for ordinary initiative turns; retire old Jobs."""
from __future__ import annotations

import json
from ..initiative.targets import ActivityPreparation


class ActivityRuleAdapter:
    def __init__(self, activities):
        self.activities = activities

    @property
    def store(self):
        return self.activities.engine.store

    @staticmethod
    def scope(decision):
        return {key: decision[key] for key in (
            "profile_user_id", "session_id", "character_pack_id", "channel")}

    def prepare_notifications(self, *, scope, options, decision_id):
        """Check platform sources, without creating a separate model or memory scope."""
        character = scope["character_pack_id"]
        row = self.activities.ensure(character)
        account = self.activities.call_plugin(character, "bilibili_account", {"action": "status"})
        if account.get("status") != "authenticated" or str(account.get("uid")) != row["account_uid"]:
            raise ValueError("activity_account_changed")
        for kind in ("replies", "mentions"):
            page = self.activities.call_plugin(character, "bilibili_notifications",
                {"kind": kind, "action": "poll", "page_cursor": row["cursors"].get(kind, {})},
                invocation_id=decision_id + ":" + kind)
            if not all(key in page for key in ("source_ids", "unread_source_ids", "next_cursor")):
                raise ValueError("activity_notification_protocol_unavailable")
            self.activities.store.capture_activity_notifications(row, kind=kind, source_ids=page["source_ids"],
                unread_ids=page["unread_source_ids"], next_cursor=page["next_cursor"])
        sources = self.activities.store.claim_conversation_notifications(row, decision_id=decision_id)
        return ActivityPreparation(wake=bool(sources), context=("待查看的 B 站外部通知来源（用 bilibili_notifications open 读取原文）：\n"
                + json.dumps(sources, ensure_ascii=False)) if sources else "",
                silent_note="没有新通知，未唤醒模型。")

    def reconcile(self, *, now_ts):
        """A pre-upgrade pending Job is history, never authority to restart an Agent."""
        for decision in self.store.pending_initiative_activities():
            self.activities.stop(decision["character_pack_id"], decision_id=decision["decision_id"])
            self.store.settle_initiative_fire(**self.scope(decision), rule_id=decision["rule_id"],
                decision_id=decision["decision_id"], expected_revision=decision["execution"]["revision"],
                outcome="superseded", note="activity_background_retired_use_conversation", now_ts=now_ts)
        return []

    def withdraw(self, *, scope, rule_id=""):
        for decision in self.store.pending_initiative_activities():
            if self.scope(decision) == scope and (not rule_id or decision["rule_id"] == rule_id):
                self.activities.stop(decision["character_pack_id"], decision_id=decision["decision_id"])
