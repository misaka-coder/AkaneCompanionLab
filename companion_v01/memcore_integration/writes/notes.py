"""Accept model-authored notes durably and publish after their real turn settles."""

from __future__ import annotations

import logging
import time

from ...conversation.private.scope import memory_scope

logger = logging.getLogger("akane.memcore")


class MemcoreExperienceNotesMixin:
    @memory_scope
    def accept_experience_note(self, *, profile_user_id, session_id, character_pack_id,
                               turn_id, invocation_id, content, sources, author, timestamp):
        system = self._get_system_or_none(operation="accept_experience_note", profile_user_id=profile_user_id,
                                          session_id=session_id, character_pack_id=character_pack_id)
        if system is None or self.note_store is None:
            return {"ok": False, "status": "unavailable", "reason": "memory_note_storage_unavailable"}
        turn = system.get_turn(turn_id)
        if turn is None or turn.status is not self._memcore_module.TurnStatus.OPEN:
            return {"ok": False, "status": "failed", "reason": "memory_note_turn_not_open"}
        try:
            result = self.note_store.accept_memory_note(profile_user_id=profile_user_id, session_id=session_id,
                character_pack_id=character_pack_id, turn_id=turn_id, invocation_id=invocation_id,
                content=content, sources=sources, author=author, timestamp=timestamp)
            return {"ok": True, **result}
        except Exception as exc:
            reason = str(exc) if isinstance(exc, ValueError) else "memory_note_accept_failed"
            return {"ok": False, "status": "failed", "reason": reason}

    @memory_scope
    def publish_experience_notes(self, *, profile_user_id, session_id, character_pack_id, turn_id=""):
        try:
            return self._publish_experience_notes(profile_user_id=profile_user_id, session_id=session_id,
                character_pack_id=character_pack_id, turn_id=turn_id)
        except Exception as exc:
            logger.warning("memory note settlement failed type=%s", type(exc).__name__)
            return {"ok": False, "published": 0, "pending": None, "reason": "memory_note_settlement_failed"}

    def _publish_experience_notes(self, *, profile_user_id, session_id, character_pack_id, turn_id):
        if self.note_store is None:
            return {"ok": True, "published": 0, "pending": 0}
        coordinates = dict(profile_user_id=profile_user_id, session_id=session_id, character_pack_id=character_pack_id)
        rows = self.note_store.pending_memory_notes(**coordinates, turn_id=turn_id)
        if not rows:
            return {"ok": True, "published": 0, "pending": 0}
        system = self._get_system_or_none(operation="publish_experience_notes", **coordinates)
        if system is None:
            return {"ok": False, "published": 0, "pending": len(rows)}
        published = 0
        core = self._memcore_module
        for row in rows:
            turn = system.get_turn(row["turn_id"])
            if turn is None or not turn.status.terminal:
                continue
            try:
                note = row["payload"]
                # Existing activity outbox entries retain their original target;
                # all newly accepted notes belong to their calling conversation.
                target = note.get("target_coordinates") or coordinates
                destination = system if target == coordinates else self._get_system_or_none(
                    operation="publish_activity_experience", **target)
                if destination is None:
                    raise RuntimeError("memory_note_target_unavailable")
                # This is an assistant-authored recollection, not a user instruction
                # or a trace whose raw text needs an explicit-only retrieval query.
                entry = core.TimelineEntryInput(
                    source_id=row["source_id"], kind="memory.experience", origin=core.EntryOrigin.ASSISTANT, turn_role=None,
                    semantic_text="经历笔记（模型自述）：\n" + note["content"],
                    timestamp=row["created_at"],
                    payload={"text": note["content"], "sources": note["sources"], "author": note["author"],
                             "origin_turn_id": row["turn_id"], "turn_outcome": str(turn.status),
                             **({"origin_memory_coordinates": coordinates} if target != coordinates else {})},
                    annotation_status=core.AnnotationStatus.PLAIN, retrieval_policy=core.RetrievalPolicy.AUTO,
                    retrieval_visibility=core.RetrievalVisibility.DEFAULT, semanticize=True,
                )
                destination.append_standalone_entry(entry)
                self.note_store.settle_memory_note(row["source_id"], published_at=int(time.time()))
                published += 1
            except Exception as exc:
                self.note_store.settle_memory_note(row["source_id"], error="memory_note_publish_failed")
                logger.warning("memory note publish failed type=%s", type(exc).__name__)
        return {"ok": published == len(rows), "published": published, "pending": len(rows) - published}

    def recover_experience_notes(self):
        if self.note_store is None or not self.available:
            return
        try:
            scopes = self.note_store.pending_memory_note_scopes()
        except Exception as exc:
            logger.warning("memory note recovery failed type=%s", type(exc).__name__)
            return
        for coordinates in scopes:
            # _get_system performs existing once-per-runtime orphan recovery first.
            self.publish_experience_notes(**coordinates)
