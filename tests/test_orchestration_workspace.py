"""Unit and concurrency tests for the orchestration session workspace."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import math
import unittest

from companion_v01.agent.contracts import AgentSessionScope
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.orchestration import (
    DEFAULT_WORKSPACE_BUDGET,
    OrchestrationWorkspaceScope,
    OrchestrationWorkspaceStore,
    WorkspaceBudget,
    WorkspaceBudgetExceededError,
    WorkspaceCancelledError,
    WorkspaceConflictError,
    WorkspaceKeyError,
    WorkspaceScopeError,
    WorkspaceTransactionClosedError,
    WorkspaceValueError,
)


def _scope(
    *,
    bot_id: str = "bot_main",
    character_pack_id: str = "cecilia",
    profile_user_id: str = "master",
    session_id: str = "desktop_s1",
    agent_id: str = "",
    actor_id: str = "",
) -> OrchestrationWorkspaceScope:
    return OrchestrationWorkspaceScope(
        bot_id=bot_id,
        character_pack_id=character_pack_id,
        profile_user_id=profile_user_id,
        session_id=session_id,
        agent_id=agent_id,
        actor_id=actor_id,
    )


class OrchestrationWorkspaceTests(unittest.TestCase):
    def test_scope_construction_and_strict_isolation(self):
        base = _scope()
        other_scopes = [
            replace(base, bot_id="bot_other"),
            replace(base, character_pack_id="akane"),
            replace(base, profile_user_id="guest"),
            replace(base, session_id="desktop_s2"),
            replace(base, agent_id="agent_1"),
            replace(base, actor_id="qq:1001"),
        ]
        store = OrchestrationWorkspaceStore()
        res = store.set(base, "secret", {"token": "base-only"})
        self.assertTrue(res.ok)
        self.assertEqual(res.status, "committed")
        self.assertFalse(res.durable_across_restart)

        self.assertEqual(store.get(base, "secret"), {"token": "base-only"})
        for other in other_scopes:
            with self.subTest(other=other):
                self.assertFalse(store.has(other, "secret"))
                self.assertIsNone(store.get(other, "secret"))
                self.assertEqual(store.list_index(other).entry_count, 0)
                # Clearing or deleting in another scope never touches base.
                store.clear(other)
                self.assertEqual(store.get(base, "secret"), {"token": "base-only"})

        # Untrusted / unbound scopes fail closed.
        with self.assertRaises(WorkspaceScopeError):
            OrchestrationWorkspaceScope(bot_id="b", character_pack_id="c", profile_user_id="u")
        with self.assertRaises(WorkspaceScopeError):
            OrchestrationWorkspaceScope(session_id=123)  # type: ignore[arg-type]
        for bad_scope in ("desktop_s1", {"session_id": "desktop_s1"}, None):
            with self.assertRaises(WorkspaceScopeError):
                store.list_index(bad_scope)  # type: ignore[arg-type]
            with self.assertRaises(WorkspaceScopeError):
                store.begin_transaction(bad_scope)  # type: ignore[arg-type]

    def test_from_tool_context_derives_trusted_host_coordinates(self):
        ctx = ToolExecutionContext(
            profile_user_id="master",
            session_id="qq_group_shared_888",
            now_ts=100,
            visual_payload={},
            character_pack_id="cecilia",
            request_context={"actor_stable_id": "qq:10001"},
        )
        s1 = OrchestrationWorkspaceScope.from_tool_context(ctx, bot_id="bot_a")
        s2 = OrchestrationWorkspaceScope.from_tool_context(
            replace(ctx, request_context={"actor_stable_id": "qq:10002"}),
            bot_id="bot_a",
        )
        s_agent = OrchestrationWorkspaceScope.from_tool_context(
            replace(ctx, agent_session=AgentSessionScope("sub_1", "worker", "master", ctx.session_id, "cecilia")),
            bot_id="bot_a",
        )
        self.assertEqual(s1.actor_id, "qq:10001")
        self.assertNotEqual(s1.scope_key(), s2.scope_key())
        self.assertNotEqual(s1.scope_key(), s_agent.scope_key())
        self.assertEqual(s_agent.agent_id, "sub_1")

        # Non-shared desktop session does not split on missing actor unless requested.
        desktop_ctx = ToolExecutionContext("master", "desktop_main", 100, {}, character_pack_id="cecilia")
        d_scope = OrchestrationWorkspaceScope.from_tool_context(desktop_ctx, bot_id="bot_a")
        self.assertEqual(d_scope.actor_id, "")

        # Shared QQ group missing actor_stable_id (or disabling isolation) must fail closed,
        # never collapsing different unknown authors into an empty-actor bucket.
        for bad_group_ctx in (
            ToolExecutionContext("qq_group_shared_888", "qq_group_shared_888", 100, {}, character_pack_id="cecilia"),
            ToolExecutionContext(
                "qq_group_shared_888",
                "qq_group_shared_888",
                100,
                {},
                character_pack_id="cecilia",
                request_context={"actor_stable_id": "   "},
            ),
        ):
            with self.assertRaises(WorkspaceScopeError):
                OrchestrationWorkspaceScope.from_tool_context(bad_group_ctx, bot_id="bot_a")
        with self.assertRaises(WorkspaceScopeError):
            OrchestrationWorkspaceScope.from_tool_context(ctx, bot_id="bot_a", isolate_actor=False)
        with self.assertRaises(WorkspaceScopeError):
            OrchestrationWorkspaceScope.from_tool_context(desktop_ctx, bot_id="bot_a", isolate_actor=True)

        with self.assertRaises(WorkspaceScopeError):
            OrchestrationWorkspaceScope.from_tool_context({"session_id": "fake"})  # type: ignore[arg-type]

    def test_persists_across_multiple_executions_and_compaction_without_coupling(self):
        store = OrchestrationWorkspaceStore()
        scope = _scope()

        # Exec 1 writes cursor and findings.
        with store.transaction(scope, execution_id="exec_1") as tx1:
            tx1.set("cursor", "page_2")
            tx1.set("hits", [{"id": "m1", "text": "hello"}])

        # Simulate context compaction clearing model history; workspace is untouched.
        model_history = ["turn1", "turn2"]
        model_history.clear()
        compaction_index = store.list_index(scope).to_dict()

        # Compaction index contains metadata only, never values, and marks non-durability.
        self.assertFalse(compaction_index["durable_across_restart"])
        self.assertEqual(compaction_index["entry_count"], 2)
        serialized_index = json.dumps(compaction_index, ensure_ascii=False)
        self.assertNotIn("page_2", serialized_index)
        self.assertNotIn("hello", serialized_index)
        self.assertEqual(
            [e["name"] for e in compaction_index["entries"]],
            ["cursor", "hits"],
        )

        # Exec 2 reads state written by Exec 1 and extends it.
        with store.transaction(scope, execution_id="exec_2") as tx2:
            self.assertEqual(tx2.get("cursor"), "page_2")
            hits = tx2.get("hits")
            hits.append({"id": "m2", "text": "world"})
            tx2.set("hits", hits)
            tx2.delete("cursor")

        # Exec 3 observes Exec 2's committed updates.
        self.assertFalse(store.has(scope, "cursor"))
        self.assertEqual(
            store.get(scope, "hits"),
            [{"id": "m1", "text": "hello"}, {"id": "m2", "text": "world"}],
        )

    def test_json_validation_types_deep_copy_and_index_metadata(self):
        store = OrchestrationWorkspaceStore()
        scope = _scope()

        source_obj = {"nested": [1, 2], "text": "你好"}
        with store.transaction(scope) as tx:
            tx.set("null_val", None)
            tx.set("bool_val", True)
            tx.set("num_val", 42.5)
            tx.set("str_val", "abc")
            tx.set("arr_val", [1, "two", False])
            tx.set("obj_val", source_obj)
            # Mutate input after set: must not affect stored entry.
            source_obj["nested"].append(999)

        # Null value is distinct from missing key.
        self.assertTrue(store.has(scope, "null_val"))
        self.assertIsNone(store.get(scope, "null_val", "MISSING"))
        self.assertEqual(store.get(scope, "absent_val", "MISSING"), "MISSING")
        null_entry = store.get_entry(scope, "null_val")
        self.assertIsNotNone(null_entry)
        assert null_entry is not None
        self.assertIsNone(null_entry.value)
        self.assertEqual(null_entry.value_type, "null")

        # Mutate retrieved value: must not mutate store.
        fetched = store.get(scope, "obj_val")
        self.assertEqual(fetched, {"nested": [1, 2], "text": "你好"})
        fetched["nested"].append(888)
        self.assertEqual(store.get(scope, "obj_val"), {"nested": [1, 2], "text": "你好"})

        index = store.list_index(scope)
        by_name = {entry.name: entry for entry in index.entries}
        self.assertEqual(by_name["null_val"].value_type, "null")
        self.assertEqual(by_name["bool_val"].value_type, "boolean")
        self.assertEqual(by_name["num_val"].value_type, "number")
        self.assertEqual(by_name["str_val"].value_type, "string")
        self.assertEqual(by_name["arr_val"].value_type, "array")
        self.assertEqual(by_name["obj_val"].value_type, "object")
        self.assertEqual(
            by_name["obj_val"].size_bytes,
            len(json.dumps({"nested": [1, 2], "text": "你好"}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
        )
        self.assertTrue(all(entry.revision == 1 for entry in index.entries))

        # Invalid JSON values and keys are rejected.
        circular_list: list = []
        circular_list.append(circular_list)
        circular_dict: dict = {}
        circular_dict["self"] = circular_dict

        for bad_val in (
            {1, 2},
            b"bytes",
            object(),
            math.nan,
            math.inf,
            -math.inf,
            {1: "int-key"},
            circular_list,
            circular_dict,
        ):
            with self.subTest(bad_val=repr(bad_val)):
                with self.assertRaises(WorkspaceValueError):
                    store.set(scope, "bad", bad_val)

        for bad_key in ("", "   ", "\x00bad", 123):
            with self.assertRaises(WorkspaceKeyError):
                store.set(scope, bad_key, 1)  # type: ignore[arg-type]

    def test_snapshot_isolation_and_discard_on_exception_or_cancel(self):
        store = OrchestrationWorkspaceStore()
        scope = _scope()
        store.set(scope, "counter", 1)
        store.set(scope, "keep", "original")

        # Uncommitted writes visible inside tx, hidden outside.
        tx = store.begin_transaction(scope)
        tx.set("counter", 2)
        tx.set("temp", [1, 2, 3])
        tx.delete("keep")
        self.assertEqual(tx.get("counter"), 2)
        self.assertFalse(tx.has("keep"))
        tx_index = tx.list()
        self.assertTrue(tx_index.has_uncommitted_changes)
        self.assertEqual(tx_index.entry_count, 2)
        # Store still shows old snapshot.
        self.assertEqual(store.get(scope, "counter"), 1)
        self.assertEqual(store.get(scope, "keep"), "original")
        self.assertFalse(store.has(scope, "temp"))

        # Concurrent transaction started before tx commits sees committed snapshot, not tx's writes.
        tx_other = store.begin_transaction(scope)
        self.assertEqual(tx_other.get("counter"), 1)
        tx_other.discard()

        # Exception inside transaction() discards all writes.
        tx.discard()
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with store.transaction(scope) as failing_tx:
                failing_tx.set("counter", 99)
                failing_tx.clear()
                raise RuntimeError("boom")
        self.assertEqual(store.get(scope, "counter"), 1)
        self.assertEqual(store.get(scope, "keep"), "original")

        # Explicit discard is idempotent and prevents further mutation/commit.
        tx_d = store.begin_transaction(scope)
        tx_d.set("counter", 50)
        tx_d.discard()
        tx_d.discard()
        self.assertEqual(tx_d.state, "discarded")
        with self.assertRaises(WorkspaceTransactionClosedError):
            tx_d.set("x", 1)
        with self.assertRaises(WorkspaceTransactionClosedError):
            tx_d.commit()
        self.assertEqual(store.get(scope, "counter"), 1)

        # Cancellation discards pending writes instead of publishing.
        cancelled = False
        tx_c = store.begin_transaction(scope, cancel_requested=lambda: cancelled)
        tx_c.set("counter", 77)
        cancelled = True
        commit_res = tx_c.commit()
        self.assertFalse(commit_res.ok)
        self.assertEqual(commit_res.status, "cancelled")
        self.assertEqual(commit_res.error_code, "workspace_cancelled")
        self.assertEqual(tx_c.state, "cancelled")
        self.assertEqual(store.get(scope, "counter"), 1)

        # Context manager raises WorkspaceCancelledError on clean exit if cancelled.
        cancelled2 = False
        with self.assertRaises(WorkspaceCancelledError):
            with store.transaction(scope, cancel_requested=lambda: cancelled2) as tx_cm:
                tx_cm.set("counter", 88)
                cancelled2 = True
        self.assertEqual(store.get(scope, "counter"), 1)

    def test_conflicts_fail_clearly_without_overwriting_and_revisions_are_monotonic(self):
        store = OrchestrationWorkspaceStore()
        scope = _scope()
        store.set(scope, "a", 1)
        store.set(scope, "b", 2)

        # 1. Same-key concurrent write conflict.
        tx1 = store.begin_transaction(scope)
        tx2 = store.begin_transaction(scope)
        tx1.set("a", 10)
        tx2.set("a", 20)
        self.assertTrue(tx1.commit().ok)
        conflict_res = tx2.commit()
        self.assertFalse(conflict_res.ok)
        self.assertEqual(conflict_res.status, "conflict")
        self.assertEqual(conflict_res.error_code, "workspace_conflict")
        self.assertEqual(len(conflict_res.conflicts), 1)
        self.assertEqual(conflict_res.conflicts[0].key, "a")
        self.assertEqual(store.get(scope, "a"), 10)
        with self.assertRaises(WorkspaceConflictError):
            conflict_res.raise_for_status()

        # 2. Disjoint-key concurrent writes succeed without false conflicts.
        tx3 = store.begin_transaction(scope)
        tx4 = store.begin_transaction(scope)
        tx3.set("a", 11)
        tx4.set("b", 22)
        self.assertTrue(tx3.commit().ok)
        self.assertTrue(tx4.commit().ok)
        self.assertEqual(store.get(scope, "a"), 11)
        self.assertEqual(store.get(scope, "b"), 22)

        # 3. Concurrent creation of the same new key conflicts.
        tx5 = store.begin_transaction(scope)
        tx6 = store.begin_transaction(scope)
        tx5.set("new_key", "first")
        tx6.set("new_key", "second")
        self.assertTrue(tx5.commit().ok)
        res6 = tx6.commit()
        self.assertFalse(res6.ok)
        self.assertEqual(res6.status, "conflict")
        self.assertEqual(store.get(scope, "new_key"), "first")

        # 4. Delete vs modify conflicts in both directions, and recreate gets higher revision.
        old_rev = store.get_entry(scope, "new_key").revision  # type: ignore[union-attr]
        tx7 = store.begin_transaction(scope)
        tx8 = store.begin_transaction(scope)
        tx7.delete("new_key")
        tx8.set("new_key", "edited")
        self.assertTrue(tx7.commit().ok)
        self.assertEqual(tx8.commit().status, "conflict")
        self.assertFalse(store.has(scope, "new_key"))

        store.set(scope, "new_key", "recreated")
        new_rev = store.get_entry(scope, "new_key").revision  # type: ignore[union-attr]
        self.assertGreater(new_rev, old_rev)

        # 5. Clear vs concurrent write conflicts.
        tx_clear = store.begin_transaction(scope)
        tx_write = store.begin_transaction(scope)
        tx_clear.clear()
        tx_write.set("c", 3)
        self.assertTrue(tx_write.commit().ok)
        clear_conflict = tx_clear.commit()
        self.assertFalse(clear_conflict.ok)
        self.assertEqual(clear_conflict.status, "conflict")
        self.assertEqual(store.get(scope, "c"), 3)

        # Write after concurrent clear also conflicts.
        tx_clear2 = store.begin_transaction(scope)
        tx_write2 = store.begin_transaction(scope)
        tx_clear2.clear()
        tx_write2.set("d", 4)
        self.assertTrue(tx_clear2.commit().ok)
        write_after_clear = tx_write2.commit()
        self.assertFalse(write_after_clear.ok)
        self.assertEqual(write_after_clear.status, "conflict")
        self.assertFalse(store.has(scope, "d"))

        # 6. Explicit expected_revision guard.
        store.set(scope, "guarded", "v1")
        rev = store.get_entry(scope, "guarded").revision  # type: ignore[union-attr]
        with self.assertRaises(WorkspaceConflictError):
            store.set(scope, "guarded", "v2", expected_revision=rev + 10)
        self.assertEqual(store.get(scope, "guarded"), "v1")

        # 7. Read-only transaction stays unchanged and does not allocate empty buckets.
        fresh_scope = _scope(session_id="never_written")
        tx_ro = store.begin_transaction(fresh_scope)
        ro_res = tx_ro.commit()
        self.assertTrue(ro_res.ok)
        self.assertEqual(ro_res.status, "unchanged")
        self.assertEqual(store.active_scope_count(), 1)

    def test_configurable_budgets_and_unlimited_default(self):
        # Default budget imposes no arbitrary small cap.
        self.assertIsNone(DEFAULT_WORKSPACE_BUDGET.max_entries_per_scope)
        self.assertIsNone(DEFAULT_WORKSPACE_BUDGET.max_entry_bytes)
        self.assertIsNone(DEFAULT_WORKSPACE_BUDGET.max_scope_bytes)
        unlimited_store = OrchestrationWorkspaceStore()
        scope = _scope()
        large_payload = "x" * 200_000
        self.assertTrue(unlimited_store.set(scope, "large", large_payload).ok)
        self.assertEqual(len(unlimited_store.get(scope, "large")), 200_000)

        # Invalid budget values fail clearly.
        for bad in (0, -5, True):
            with self.assertRaises(ValueError):
                WorkspaceBudget(max_entry_bytes=bad)  # type: ignore[arg-type]

        # Configured budget enforces entry, count, key length, and scope bytes.
        budgeted = OrchestrationWorkspaceStore(
            budget=WorkspaceBudget(
                max_entries_per_scope=2,
                max_entry_bytes=32,
                max_scope_bytes=40,
                max_key_length=12,
            )
        )
        with self.assertRaises(WorkspaceKeyError):
            budgeted.set(scope, "k" * 13, 1)
        with self.assertRaises(WorkspaceBudgetExceededError):
            budgeted.set(scope, "big", "a" * 40)

        # Concurrent commit exceeding scope budget is rejected cleanly without partial overwrite.
        self.assertTrue(budgeted.set(scope, "k1", "123456789012345678").ok)  # 20 bytes
        tx_a = budgeted.begin_transaction(scope)
        tx_b = budgeted.begin_transaction(scope)
        tx_a.set("k2", "123456789012345678")  # +20 bytes = 40 (ok)
        tx_b.set("k3", "123456789012345678")  # alone = 40 (ok), after tx_a = 60 (>40)
        self.assertTrue(tx_a.commit().ok)
        over = tx_b.commit()
        self.assertFalse(over.ok)
        self.assertEqual(over.status, "budget_exceeded")
        self.assertEqual(over.error_code, "workspace_budget_exceeded")
        self.assertFalse(budgeted.has(scope, "k3"))

    def test_thread_safety_concurrent_disjoint_and_contended_commits(self):
        store = OrchestrationWorkspaceStore()
        scope = _scope()
        store.set(scope, "shared", 0)

        def write_disjoint(idx: int) -> bool:
            with store.transaction(scope) as tx:
                tx.set(f"worker_{idx}", {"idx": idx})
            return True

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(write_disjoint, range(32)))
        self.assertTrue(all(results))
        index = store.list_index(scope)
        self.assertEqual(index.entry_count, 33)

        def contend_shared(idx: int) -> str:
            tx = store.begin_transaction(scope)
            tx.set("shared", idx)
            return tx.commit().status

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(contend_shared, range(16)))
        self.assertGreaterEqual(statuses.count("committed"), 1)
        self.assertTrue(all(s in {"committed", "conflict"} for s in statuses))
        self.assertIsInstance(store.get(scope, "shared"), int)


if __name__ == "__main__":
    unittest.main()
