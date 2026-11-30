"""Tests for room_artifact_grants interval authorization and working-session archive/delete lifecycle."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from companion_v01.collaboration.models import CollaborationError, Principal
from companion_v01.collaboration.service import CollaborationService
from companion_v01.conversation.references import ConversationReferenceAuthority
from companion_v01.jobs.contracts import HostJobOwner
from companion_v01.jobs.store.service import HostJobStore
from companion_v01.store.core import MemoryStore


class _ArtifactTestEngine:
    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.store = MemoryStore(base_dir)
        self.job_store = HostJobStore(self.store.db_path)
        self.host_subagent_jobs = type("Jobs", (), {"store": self.job_store})()
        self.refs = ConversationReferenceAuthority(base_dir / "conv_ref.key", instance_id="bot-1")
        self.collaboration = CollaborationService(
            self.store.db_path,
            bot_id="bot-1",
            engine=self,
            store=self.store.collaboration_store,
            reference_resolver=self.refs.resolve,
        )
        self.generated_files: dict[tuple[str, str, str], tuple[dict, Path]] = {}
        self.attachment_files: dict[tuple[str, str, str], tuple[dict, Path]] = {}

    def _resolve_turn_speaker_identity(self, _client, character):
        return {"assistant_name": "塞西莉亚" if character == "cecilia" else character}

    def add_generated(self, profile: str, session: str, handle: str, path: Path, *, title: str = "report.txt") -> None:
        item = {
            "generated_handle": handle,
            "output_title": title,
            "mime_type": "text/plain",
            "sha256": "abc123",
        }
        self.generated_files[(profile, session, handle)] = (item, path)

    def add_attachment(self, profile: str, session: str, character: str, handle: str, path: Path,
                       *, name: str = "notes.md") -> None:
        item = {
            "attachment_handle": handle,
            "origin_name": name,
            "mime_type": "text/markdown",
            "detail": {"character_pack_id": character},
        }
        self.attachment_files[(profile, session, handle)] = (item, path)

    def resolve_desktop_pet_generated_file(self, *, profile_user_id: str, session_id: str, target: str):
        return self.generated_files.get((profile_user_id, session_id, target))

    def resolve_desktop_pet_attachment_file(self, *, profile_user_id: str, session_id: str, target: str):
        return self.attachment_files.get((profile_user_id, session_id, target))


def _seed_subagent(job_store: HostJobStore, agent_id: str, label: str) -> None:
    res = job_store.create(
        owner=HostJobOwner("master", "desk-1"),
        capability_source="subagent_session",
        capability_id="register_subagent",
        idempotency_key=f"seed:{agent_id}",
        argument_fingerprint=agent_id,
        payload={"child_session_id": agent_id, "label": label, "working_directory": "."},
        character_pack_id="cecilia",
        channel="desktop_pet",
        delivery_target="",
        completion_mode="silent",
        memory_mode="current_turn",
    )
    assert res["ok"], res
    job_id = res["job_id"]
    claimed = job_store.claim(job_id, worker_id="seed")
    assert claimed["ok"], claimed
    job_store.succeed(job_id, claim_token=claimed["claim_token"], result={"ok": True})


class CollaborationArtifactsAndLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.engine = _ArtifactTestEngine(self.root / "data")
        self.human = Principal("bot-1", "master", "desk-1", "cecilia", "human")
        self.role = Principal("bot-1", "master", "desk-1", "cecilia", "parent_model")
        self.agent_a = "subagent_" + "a" * 32
        self.agent_b = "subagent_" + "b" * 32
        self.agent_c = "subagent_" + "c" * 32
        _seed_subagent(self.engine.job_store, self.agent_a, "文档专员")
        _seed_subagent(self.engine.job_store, self.agent_b, "评审员")
        _seed_subagent(self.engine.job_store, self.agent_c, "独立房主")
        self.principal_a = Principal("bot-1", "master", "desk-1", "cecilia", self.agent_a)
        self.principal_b = Principal("bot-1", "master", "desk-1", "cecilia", self.agent_b)
        self.principal_c = Principal("bot-1", "master", "desk-1", "cecilia", self.agent_c)
        self.owner = HostJobOwner("master", "desk-1")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_artifact_grants_interval_boundaries_and_no_host_path_leak(self):
        gen_path = self.root / "secret_host_dir" / "architecture.txt"
        gen_path.parent.mkdir(parents=True, exist_ok=True)
        gen_path.write_text("design doc v1", encoding="utf-8")
        att_path = self.root / "secret_host_dir" / "notes.md"
        att_path.write_text("# meeting notes", encoding="utf-8")
        other_char_path = self.root / "secret_host_dir" / "other.md"
        other_char_path.write_text("other char", encoding="utf-8")

        self.engine.add_generated("master", "desk-1", "gen_001", gen_path, title="architecture.txt")
        self.engine.add_attachment("master", "desk-1", "cecilia", "file_001", att_path, name="notes.md")
        self.engine.add_attachment("master", "desk-1", "other_char", "file_999", other_char_path, name="other.md")

        created = self.engine.collaboration.create_room(
            self.human, request_id="r-art", title="材料评审群", participants=[self.agent_a],
        )
        room_id = created["room_id"]

        # Reject invalid aliases, traversal paths, unknown handles, and cross-character handles
        for bad_handle, expected_code, expected_reason in (
            ("latest", 422, "invalid_artifact_handle"),
            ("../secret.txt", 422, "invalid_artifact_handle"),
            ("gen_missing", 404, "room_artifact_not_found"),
            ("file_999", 404, "room_artifact_not_found"),
        ):
            with self.assertRaises(CollaborationError) as err:
                self.engine.collaboration.post_message(
                    self.human, room_id, request_id=f"bad-{bad_handle}", body="非法附件",
                    artifact_handles=[bad_handle],
                )
            self.assertEqual((err.exception.status_code, err.exception.reason), (expected_code, expected_reason))

        # Valid post with both generated & attachment handles
        posted = self.engine.collaboration.post_message(
            self.human, room_id, request_id="good-art", body="请查收两份材料",
            artifact_handles=["gen_001", "file_001"],
        )
        self.assertEqual(len(posted["artifacts"]), 2)
        for art in posted["artifacts"]:
            self.assertTrue(art["grant_ref"].startswith("rgrant_"))
            self.assertNotIn("secret_host_dir", str(art))
            self.assertNotIn("source_scope", art)
        grant_gen = posted["artifacts"][0]["grant_ref"]
        grant_att = posted["artifacts"][1]["grant_ref"]

        # RoomEvent exposes sanitized artifacts list
        events = self.engine.collaboration.read_messages(self.principal_a, room_id)["events"]
        msg_event = next(e for e in events if e["kind"] == "message")
        self.assertEqual([a["grant_ref"] for a in msg_event["artifacts"]], [grant_gen, grant_att])

        # Active member who joined BEFORE post can resolve both grants
        resolved_a = self.engine.collaboration.resolve_artifact_grant(self.principal_a, room_id, grant_gen)
        self.assertEqual(resolved_a["path"], gen_path)
        self.assertEqual(resolved_a["kind"], "generated")
        resolved_human = self.engine.collaboration.resolve_artifact_grant(self.human, room_id, grant_att)
        self.assertEqual(resolved_human["path"], att_path)

        # Newly invited agent_b joined AFTER event_seq -> CANNOT download pre-join file!
        self.engine.collaboration.invite_members(
            self.human, room_id, request_id="inv-b", expected_revision=posted["revision"],
            participants=[self.agent_b],
        )
        with self.assertRaises(CollaborationError) as err:
            self.engine.collaboration.resolve_artifact_grant(self.principal_b, room_id, grant_gen)
        self.assertEqual((err.exception.status_code, err.exception.reason), (403, "room_artifact_forbidden"))

        # Remove agent_a -> agent_a CANNOT download anymore after leaving!
        detail = self.engine.collaboration.get_room(self.human, room_id)
        mem_a = next(m["membership_id"] for m in detail["members"] if m["participant_ref"] == self.agent_a)
        rem = self.engine.collaboration.remove_member(
            self.human, room_id, mem_a, request_id="rem-a", expected_revision=detail["room"]["revision"],
        )
        with self.assertRaises(CollaborationError) as err:
            self.engine.collaboration.resolve_artifact_grant(self.principal_a, room_id, grant_gen)
        self.assertEqual((err.exception.status_code, err.exception.reason), (404, "room_not_found"))

        # Archive room -> human owner can still read archived grant; missing disk file -> 404 unavailable
        arch = self.engine.collaboration.archive_room(
            self.human, room_id, request_id="arch-art", expected_revision=rem["revision"],
        )
        self.assertEqual(self.engine.collaboration.resolve_artifact_grant(self.human, room_id, grant_gen)["path"], gen_path)
        gen_path.unlink()
        with self.assertRaises(CollaborationError) as err:
            self.engine.collaboration.resolve_artifact_grant(self.human, room_id, grant_gen)
        self.assertEqual((err.exception.status_code, err.exception.reason), (404, "room_artifact_unavailable"))

        # Dissolved room -> denied even for human
        created2 = self.engine.collaboration.create_room(self.human, request_id="r-art-2", title="即将解散")
        room2 = created2["room_id"]
        p2 = self.engine.collaboration.post_message(
            self.human, room2, request_id="p2", body="附文件", artifact_handles=["file_001"],
        )
        self.engine.collaboration.dissolve_room(
            self.human, room2, request_id="diss-2", expected_revision=p2["revision"],
        )
        with self.assertRaises(CollaborationError) as err:
            self.engine.collaboration.resolve_artifact_grant(self.human, room2, p2["artifacts"][0]["grant_ref"])
        self.assertEqual((err.exception.status_code, err.exception.reason), (403, "room_artifact_forbidden"))

    def test_archive_keeps_membership_and_delete_closes_cancels_transfers_or_archives(self):
        # Room 1: human owns, agent_a and agent_b are members with serial wake A -> B
        room1 = self.engine.collaboration.create_room(
            self.human, request_id="r1", title="主群", participants=[self.agent_a, self.agent_b],
        )["room_id"]
        members1 = {m["participant_ref"]: m["membership_id"]
                    for m in self.engine.collaboration.get_room(self.human, room1)["members"]}
        wake1 = self.engine.collaboration.wake_members(
            self.human, room1, request_id="w1",
            membership_ids=[members1[self.agent_a], members1[self.agent_b]],
            order="serial", body="依次处理",
        )

        # Archiving agent_a must NOT kick agent_a from room1 and must NOT cancel its pending wake!
        self.engine.job_store.set_agent_view_preference(
            owner=self.owner, character_pack_id="cecilia", channel="desktop_pet",
            agent_id=self.agent_a, archived=True,
        )
        active_refs = [m["participant_ref"] for m in self.engine.collaboration.get_room(self.human, room1)["members"]]
        self.assertIn(self.agent_a, active_refs)
        wakes_after_archive = {w["wake_id"]: w["state"]
                               for w in self.engine.collaboration.list_wakes(self.human, room1)["wakes"]}
        self.assertEqual(wakes_after_archive[wake1["wakes"][0]["wake_id"]], "pending")
        # Default participant invite roster filters archived working session; include_archived=True shows it.
        default_roster = [p["participant_ref"] for p in self.engine.collaboration.list_participants(self.human)["participants"]]
        all_roster = [p["participant_ref"] for p in self.engine.collaboration.list_participants(
            self.human, include_archived=True
        )["participants"]]
        self.assertNotIn(self.agent_a, default_roster)
        self.assertIn(self.agent_a, all_roster)

        # Room 2: agent_a is OWNER, with human also a member -> deleting agent_a transfers owner to human!
        room2 = self.engine.collaboration.create_room(
            self.principal_a, request_id="r2", title="A创建的群", participants=["human", self.agent_b],
        )["room_id"]

        # Room 3: agent_c is SOLE member & owner -> deleting agent_c archives room3!
        room3 = self.engine.collaboration.create_room(
            self.principal_c, request_id="r3", title="C的独角戏", participants=[],
        )["room_id"]

        # Delete agent_a along begin_subagent_deletion fence
        self.engine.job_store.begin_subagent_deletion(
            self.agent_a, owner=self.owner, character_pack_id="cecilia", channel="desktop_pet",
        )
        # Room 1: agent_a removed, member_left emitted, wake A cancelled (subagent_deleted) and serial B cancelled (predecessor_cancelled)!
        r1_detail = self.engine.collaboration.get_room(self.human, room1)
        self.assertNotIn(self.agent_a, [m["participant_ref"] for m in r1_detail["members"]])
        r1_events = self.engine.collaboration.read_messages(self.human, room1)["events"]
        left_ev = [e for e in r1_events if e["kind"] == "member_left"]
        self.assertEqual(len(left_ev), 1)
        self.assertEqual(left_ev[0]["data"]["reason"], "subagent_deleted")
        wakes_after_del = {w["wake_id"]: (w["state"], w["reason"])
                           for w in self.engine.collaboration.list_wakes(self.human, room1)["wakes"]}
        self.assertEqual(wakes_after_del[wake1["wakes"][0]["wake_id"]], ("cancelled", "subagent_deleted"))
        self.assertEqual(wakes_after_del[wake1["wakes"][1]["wake_id"]], ("cancelled", "predecessor_cancelled"))

        # Room 2: still active, ownership transferred to human!
        r2_detail = self.engine.collaboration.get_room(self.human, room2)
        self.assertEqual(r2_detail["room"]["status"], "active")
        self.assertEqual(r2_detail["room"]["owner_ref"], "human")
        human_m = next(m for m in r2_detail["members"] if m["participant_ref"] == "human")
        self.assertEqual(human_m["role"], "owner")

        # Delete agent_c -> Room 3 has zero remaining members -> auto-archived!
        self.engine.job_store.begin_subagent_deletion(
            self.agent_c, owner=self.owner, character_pack_id="cecilia", channel="desktop_pet",
        )
        r3_detail = self.engine.collaboration.get_room(self.human, room3)
        self.assertEqual(r3_detail["room"]["status"], "archived")
        r3_kinds = [e["kind"] for e in self.engine.collaboration.read_messages(self.human, room3)["events"]]
        self.assertEqual(r3_kinds[-2:], ["member_left", "archived"])


if __name__ == "__main__":
    unittest.main()
