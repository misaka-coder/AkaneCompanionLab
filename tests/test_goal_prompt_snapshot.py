"""Tests for per-generation decoupled goal anchoring (`prompt-context:goal:*`)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from companion_v01.jobs.store.service import HostJobStore
from companion_v01.memcore_integration.runtime import MemcoreManager
from companion_v01.memcore_integration.projection.tool_instructions import (
    GOAL_SNAPSHOT_KIND,
    GOAL_SNAPSHOT_PREFIX,
    bookmark_scope_key,
    instructions_visible,
)
from companion_v01.prompts.context.goals import (
    EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY,
    GOAL_MARKER,
    GOAL_STATUS_MARKER,
    publish_goal_snapshot,
    resolve_goal_snapshot,
)
from companion_v01.prompts.context.injection import INJECTIONS_BY_KEY


def goal(**updates):
    base = {
        "goal_id": "goal_internal_0123456789abcdef",
        "revision": 1,
        "status": "active",
        "objective": "Ship decoupled goal anchoring",
        "completion_criteria": "All goal and compaction tests pass",
        "progress": "Implemented reconcile_goal_snapshot",
        "next_step": "Run verification suite",
        "blocker": "",
        "checklist": [{"text": "Reconcile per generation", "done": True}],
        "profile_user_id": "master",
        "session_id": "subagent_worker",
        "character_pack_id": "cecilia",
        "created_at": 1700000000,
        "updated_at": 1700000100,
    }
    base.update(updates)
    return base


class _StubGoalService:
    def __init__(self, current=None, error: Exception | None = None):
        self.current = current
        self.error = error
        self.calls = 0

    def get_current(self, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return None if self.current is None else dict(self.current)


def _new_request(
    *,
    profile_user_id: str = "master",
    session_id: str = "subagent_worker",
    character_pack_id: str = "cecilia",
    current_user_source_id: str = "",
    current_input_transient: bool = False,
    agent_config=None,
):
    return NS(
        profile_user_id=profile_user_id,
        session_id=session_id,
        character_pack_id=character_pack_id,
        current_user_source_id=current_user_source_id,
        current_input_transient=current_input_transient,
        request_projection_state={},
        agent_config=agent_config,
    )


class GoalPromptSnapshotTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="akane-goal-anchor-")
        self.addCleanup(self._tmp.cleanup)
        self.base_dir = Path(self._tmp.name)
        self.job_store = HostJobStore(self.base_dir / "jobs.db")
        self.db_path = self.base_dir / "memcore_goal_test.db"
        self.manager = MemcoreManager(
            backend="memcore",
            storage_path=self.db_path,
            visible_scope="conversation",
            enable_flavor=False,
            shadow_compare=False,
            llm=None,
            embedding_provider=None,
        )
        close_fn = getattr(self.manager, "close", None)
        if callable(close_fn):
            self.addCleanup(close_fn)
        self.coords = {
            "profile_user_id": "master",
            "session_id": "subagent_worker",
            "character_pack_id": "cecilia",
        }

    def _engine(self, service: _StubGoalService | None, *, with_memcore: bool = True):
        return NS(
            goal_service=service,
            job_store=self.job_store,
            _memcore_manager_if_enabled=(lambda: self.manager) if with_memcore else (lambda: None),
        )

    def _begin_turn(self, source_id: str, text: str = "继续推进任务", **coords_override) -> str:
        coords = {**self.coords, **coords_override}
        res = self.manager.begin_input_turn(
            {"source_id": source_id, "content": text, "timestamp": 1700000000},
            profile_user_id=coords["profile_user_id"],
            session_id=coords["session_id"],
            character_pack_id=coords["character_pack_id"],
        )
        self.assertTrue(res.get("ok"), res)
        return str(res["turn_id"])

    def _goal_entries(self, **coords_override):
        coords = {**self.coords, **coords_override}
        system = self.manager._get_system_or_none(operation="test", **coords)
        assert system is not None
        entries = list(system.store.list_prompt_visible_entries(namespace=system.namespace))
        return [
            entry
            for entry in entries
            if str(getattr(entry, "source_id", "") or "").startswith(GOAL_SNAPSHOT_PREFIX)
        ]

    def _advance_generation(self, **coords_override) -> int:
        from memcore.store import generations as sql_generations

        coords = {**self.coords, **coords_override}
        system = self.manager._get_system_or_none(operation="test", **coords)
        assert system is not None
        with system.store._db._lock:
            next_gen = sql_generations._increment_compaction_generation_locked(
                system.store._db, system.namespace
            )
            system.store._db._conn.commit()
        return int(next_gen)

    def _advance_projection_generation(self, **coords_override) -> int:
        from memcore.store import generations as sql_generations

        coords = {**self.coords, **coords_override}
        system = self.manager._get_system_or_none(operation="test", **coords)
        assert system is not None
        with system.store._db._lock:
            next_proj = sql_generations._increment_projection_generation_locked(
                system.store._db, system.namespace
            )
            system.store._db._conn.commit()
        return int(next_proj)

    def test_removed_legacy_l1_injections_from_registry(self):
        self.assertNotIn("goal_snapshot", INJECTIONS_BY_KEY)
        self.assertNotIn("turn_requirements_replay", INJECTIONS_BY_KEY)

    def test_same_generation_full_vs_status_delta_vs_noop_and_l1_stability(self):
        self._begin_turn("u-turn-1", "开始做目标解耦")
        service = _StubGoalService(goal(revision=1, status="active", progress="step 1"))
        engine = self._engine(service)
        req = _new_request(current_user_source_id="u-turn-1", **self.coords)

        # 1. Initial anchor writes full snapshot (status + full body), with short handle.
        r1 = publish_goal_snapshot(engine, req)
        self.assertTrue(r1["ok"] and r1["written"], r1)
        self.assertEqual(r1["snapshot_kind"], "full")
        entries = self._goal_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].kind, GOAL_SNAPSHOT_KIND)
        self.assertFalse(entries[0].semanticize)
        self.assertEqual(entries[0].retrieval_policy.value, "never")
        self.assertEqual(entries[0].retrieval_visibility.value, "never")
        self.assertIn(GOAL_MARKER, entries[0].semantic_text)
        self.assertIn('"goal_id": "goal1"', entries[0].semantic_text)
        self.assertNotIn("goal_internal_0123456789abcdef", entries[0].semantic_text)
        self.assertNotIn("profile_user_id", entries[0].semantic_text)
        self.assertNotIn("created_at", entries[0].semantic_text)

        # 2. Unchanged retry writes nothing (idempotent, preserves KV-Cache).
        r2 = publish_goal_snapshot(engine, req)
        self.assertTrue(r2["ok"] and not r2["written"], r2)
        self.assertEqual(r2["reason"], "matches_anchor")
        self.assertEqual(len(self._goal_entries()), 1)

        # 3. Stage-1 tool-card compaction only increments projection_generation:
        # prompt-context:goal:* stays visible and MUST NOT re-inject anything.
        self._advance_projection_generation()
        r_l1 = publish_goal_snapshot(engine, req)
        self.assertTrue(r_l1["ok"] and not r_l1["written"], r_l1)
        self.assertEqual(r_l1["reason"], "matches_anchor")
        self.assertEqual(len(self._goal_entries()), 1)

        # 4. External pause changes ONLY status/revision (body unchanged) -> compact 1-line delta.
        service.current = goal(revision=2, status="paused", progress="step 1")
        r3 = publish_goal_snapshot(engine, req)
        self.assertTrue(r3["ok"] and r3["written"], r3)
        self.assertEqual(r3["snapshot_kind"], "status_delta")
        entries = self._goal_entries()
        self.assertEqual(len(entries), 2)
        delta_text = entries[-1].semantic_text
        self.assertIn(GOAL_STATUS_MARKER, delta_text)
        self.assertIn("goal1 (rev=2): status -> paused", delta_text)
        self.assertNotIn("Ship decoupled goal anchoring", delta_text)

        # 5. Resume back to active with unchanged body -> compact 1-line delta.
        service.current = goal(revision=3, status="active", progress="step 1")
        r4 = publish_goal_snapshot(engine, req)
        self.assertTrue(r4["ok"] and r4["written"], r4)
        self.assertEqual(r4["snapshot_kind"], "status_delta")
        self.assertIn("goal1 (rev=3): status -> active", self._goal_entries()[-1].semantic_text)

        # 6. Content patch updates progress -> full merged snapshot appended.
        service.current = goal(revision=4, status="active", progress="step 2 verified")
        r5 = publish_goal_snapshot(engine, req)
        self.assertTrue(r5["ok"] and r5["written"], r5)
        self.assertEqual(r5["snapshot_kind"], "full")
        full_text = self._goal_entries()[-1].semantic_text
        self.assertIn(GOAL_MARKER, full_text)
        self.assertIn("step 2 verified", full_text)
        self.assertIn("Ship decoupled goal anchoring", full_text)

        # 7. Closing the anchored goal (even with final progress note) -> compact 1-line terminal delta.
        service.current = goal(revision=5, status="complete", progress="all done", next_step="")
        r6 = publish_goal_snapshot(engine, req)
        self.assertTrue(r6["ok"] and r6["written"], r6)
        self.assertEqual(r6["snapshot_kind"], "status_delta")
        closed_text = self._goal_entries()[-1].semantic_text
        self.assertIn(GOAL_STATUS_MARKER, closed_text)
        self.assertIn("goal1 (rev=5): status -> complete", closed_text)
        self.assertNotIn("Ship decoupled goal anchoring", closed_text)

        # 8. Unchanged terminal goal does not repeat.
        r7 = publish_goal_snapshot(engine, req)
        self.assertTrue(r7["ok"] and not r7["written"], r7)
        self.assertEqual(r7["reason"], "matches_anchor")

    def test_cross_generation_reanchors_non_terminal_and_skips_terminal(self):
        self._begin_turn("u-gen0", "第一代任务")
        service = _StubGoalService(goal(revision=1, status="paused", progress="waiting"))
        engine = self._engine(service)
        req0 = _new_request(current_user_source_id="u-gen0", **self.coords)
        r0 = publish_goal_snapshot(engine, req0)
        self.assertTrue(r0["written"] and r0["snapshot_kind"] == "full")
        gen0_source_id = r0["source_id"]

        # Simulate stage-2 compaction advancing compaction_generation to 1.
        next_gen = self._advance_generation()
        self.assertEqual(next_gen, 1)

        # Old generation entry is filtered out by instructions_visible, new gen stays visible.
        system = self.manager._get_system_or_none(operation="test", **self.coords)
        assert system is not None
        scope_key = bookmark_scope_key(system.namespace)
        self.assertFalse(
            instructions_visible([gen0_source_id], generation=1, client_mode="desktop", bookmark_scope=scope_key)
        )
        self.assertTrue(
            instructions_visible([gen0_source_id], generation=0, client_mode="qq", bookmark_scope=scope_key)
        )

        # Non-terminal (paused) goal re-anchors combined status + full body once in gen 1.
        self._begin_turn("u-gen1", "压缩后继续")
        req1 = _new_request(current_user_source_id="u-gen1", **self.coords)
        r1 = publish_goal_snapshot(engine, req1)
        self.assertTrue(r1["ok"] and r1["written"], r1)
        self.assertEqual(r1["compaction_generation"], 1)
        self.assertEqual(r1["snapshot_kind"], "full")
        self.assertTrue(
            instructions_visible([r1["source_id"]], generation=1, client_mode="desktop", bookmark_scope=scope_key)
        )
        gen1_entry = self._goal_entries()[-1]
        self.assertIn('"status": "paused"', gen1_entry.semantic_text)
        self.assertIn("Ship decoupled goal anchoring", gen1_entry.semantic_text)

        # Advance to gen 2 after goal completes -> MUST NOT re-anchor terminal goal.
        service.current = goal(revision=2, status="complete", progress="done")
        self._advance_generation()
        self._begin_turn("u-gen2", "闲聊新话题")
        req2 = _new_request(current_user_source_id="u-gen2", **self.coords)
        r2 = publish_goal_snapshot(engine, req2)
        self.assertTrue(r2["ok"] and not r2["written"], r2)
        self.assertEqual(r2["reason"], "terminal_no_reanchor")
        self.assertNotIn(EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY, req2.request_projection_state)

    def test_unavailable_goal_service_failure_is_safe_deduped_and_recovers(self):
        self._begin_turn("u-err", "检查目标")
        service = _StubGoalService(error=RuntimeError("sqlite:///secret/path.db token=xyz"))
        engine = self._engine(service)
        req = _new_request(current_user_source_id="u-err", **self.coords)

        r1 = publish_goal_snapshot(engine, req)
        self.assertTrue(r1["ok"] and r1["written"], r1)
        self.assertEqual(r1["snapshot_kind"], "unavailable")
        err_text = self._goal_entries()[-1].semantic_text
        self.assertIn("goal_state_unavailable", err_text)
        self.assertNotIn("secret/path.db", err_text)
        self.assertNotIn("token=xyz", err_text)

        # Repeated failure in same generation does not spam.
        r2 = publish_goal_snapshot(engine, req)
        self.assertTrue(r2["ok"] and not r2["written"], r2)
        self.assertEqual(r2["reason"], "matches_anchor")

        # Recovery writes full snapshot.
        service.error = None
        service.current = goal(revision=1, status="active")
        r3 = publish_goal_snapshot(engine, req)
        self.assertTrue(r3["ok"] and r3["written"], r3)
        self.assertEqual(r3["snapshot_kind"], "full")
        self.assertIn('"goal_id": "goal1"', self._goal_entries()[-1].semantic_text)

    def test_ephemeral_fallback_for_transient_turn_and_without_memcore(self):
        service = _StubGoalService(goal(revision=1, status="active"))

        # Transient turn with MemCore enabled -> ephemeral snapshot, zero MemCore writes.
        req_transient = _new_request(current_user_source_id="", current_input_transient=True, **self.coords)
        r_tr = publish_goal_snapshot(self._engine(service, with_memcore=True), req_transient)
        self.assertEqual(r_tr["status"], "ephemeral")
        self.assertFalse(r_tr["written"])
        self.assertIn(GOAL_MARKER, req_transient.request_projection_state[EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY])

        # Without MemCore: active uses ephemeral, terminal stays silent.
        req_nomem = _new_request(**self.coords)
        publish_goal_snapshot(self._engine(service, with_memcore=False), req_nomem)
        self.assertIn(GOAL_MARKER, req_nomem.request_projection_state[EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY])

        service.current = goal(revision=2, status="cancelled")
        publish_goal_snapshot(self._engine(service, with_memcore=False), req_nomem)
        self.assertNotIn(EPHEMERAL_GOAL_SNAPSHOT_STATE_KEY, req_nomem.request_projection_state)

        # Optional missing goal_service returns None safely.
        self.assertIsNone(resolve_goal_snapshot(self._engine(None, with_memcore=False), req_nomem))

    def test_visibility_isolated_across_namespaces(self):
        self._begin_turn("u-ns1", "会话 A", session_id="subagent_a")
        service = _StubGoalService(goal(revision=1, status="active"))
        engine = self._engine(service)
        req_a = _new_request(current_user_source_id="u-ns1", profile_user_id="master", session_id="subagent_a", character_pack_id="cecilia")
        res_a = publish_goal_snapshot(engine, req_a)
        self.assertTrue(res_a["written"])

        self._begin_turn("u-ns2", "会话 B", session_id="subagent_b")
        sys_b = self.manager._get_system_or_none(
            operation="test",
            profile_user_id="master",
            session_id="subagent_b",
            character_pack_id="cecilia",
        )
        assert sys_b is not None
        scope_b = bookmark_scope_key(sys_b.namespace)
        self.assertFalse(
            instructions_visible([res_a["source_id"]], generation=0, client_mode="desktop", bookmark_scope=scope_b)
        )


if __name__ == "__main__":
    unittest.main()
