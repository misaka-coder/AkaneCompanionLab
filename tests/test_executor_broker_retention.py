"""Capacity pressure must never discard an in-flight dispatch reservation."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
import unittest

from capcore import CapabilityToolSpec

from companion_v01.execution.broker.contracts import BrokerExecutionResult, ExecutionReceipt
from companion_v01.execution.broker.service import ExecutorBroker


SPEC = CapabilityToolSpec(
    capability_id="test.dispatch", display_name="Test dispatch", description="Test dispatch",
    input_schema={"type": "object"}, risk="low", confirm="never", effects=(),
    visible_in=("desktop",), idempotency="effectful",
)
RECEIPT = ExecutionReceipt(
    instance_id="test", tool_id=SPEC.capability_id, offer_id="offer", lease_epoch="epoch",
    offer_expires_at=100, spec_version=SPEC.spec_version, schema_version=SPEC.schema_version,
    schema_hash=SPEC.schema_hash,
)


class _OfferSource:
    def validate_receipt(self, spec, receipt):
        return ""

    def dispatch(self, *, spec, receipt, invocation_id, arguments, timeout_seconds):
        return self.callback(invocation_id)


class BrokerRetentionTests(unittest.TestCase):
    def test_capacity_pressure_preserves_pending_replay_and_conflicts(self):
        for executor in ("server_local", "desktop_satellite"):
            with self.subTest(executor=executor):
                source = _OfferSource()
                broker = ExecutorBroker(source, clock=lambda: 0)
                entered = {name: threading.Event() for name in ("slow-a", "slow-b")}
                release = threading.Event()
                calls = []

                def dispatch(identifier):
                    calls.append(identifier)
                    if identifier in entered:
                        entered[identifier].set()
                        if not release.wait(10):
                            raise TimeoutError("test release not signalled")
                    return BrokerExecutionResult(status="succeeded", data={"id": identifier})

                source.callback = dispatch

                def execute(identifier, *, scope="scope", arguments=None, spec=SPEC):
                    arguments = {} if arguments is None else arguments
                    if executor == "server_local":
                        return broker.execute_server_local(
                            tool_id=spec.capability_id, invocation_id=identifier,
                            ledger_scope=scope, request_data=arguments,
                            dispatch=lambda: dispatch(identifier),
                        )
                    return broker.execute(
                        spec=spec, receipt_value=RECEIPT.as_dict(), invocation_id=identifier,
                        ledger_scope=scope, arguments=arguments,
                    )

                with ThreadPoolExecutor(max_workers=2) as workers:
                    pending = [workers.submit(execute, name) for name in entered]
                    try:
                        for event in entered.values():
                            self.assertTrue(event.wait(5))
                        # Cross the threshold repeatedly while both older calls remain blocked.
                        for index in range(700):
                            self.assertEqual(execute(f"fast-{index}").status, "succeeded")
                        ledger = broker._server_local_ledger if executor == "server_local" else broker._ledger
                        self.assertLessEqual(len(ledger), 512)
                        self.assertNotIn(("scope", "fast-0"), ledger)
                        for name in entered:
                            self.assertEqual(execute(name).reason, "duplicate_invocation_in_progress")
                            self.assertEqual(execute(name, arguments={"different": True}).reason,
                                             "invocation_id_request_conflict")
                        changed_tool = execute("slow-a", spec=replace(SPEC, capability_id="test.other"))
                        self.assertEqual(changed_tool.reason, "invocation_id_tool_conflict" if executor == "server_local"
                                         else "invocation_id_request_conflict")
                        if executor == "server_local":
                            conflict = broker.execute(spec=SPEC, receipt_value=RECEIPT.as_dict(),
                                invocation_id="slow-a", ledger_scope="scope", arguments={})
                        else:
                            conflict = broker.execute_server_local(tool_id=SPEC.capability_id,
                                invocation_id="slow-a", ledger_scope="scope", dispatch=lambda: dispatch("unexpected"))
                        self.assertEqual(conflict.reason, "invocation_id_executor_conflict")
                        self.assertEqual(calls.count("slow-a"), 1)
                        self.assertEqual(calls.count("slow-b"), 1)
                    finally:
                        release.set()
                    for name, future in zip(entered, pending):
                        completed = future.result(timeout=5)
                        self.assertEqual(completed.status, "succeeded")
                        self.assertIs(execute(name), completed)
                        self.assertEqual(calls.count(name), 1)
                    # A different scope is a different invocation, not a duplicate.
                    self.assertEqual(execute("slow-a", scope="other").status, "succeeded")
                    self.assertEqual(calls.count("slow-a"), 2)

    def test_pending_entries_can_exceed_cleanup_threshold(self):
        # Seed only live reservations to exercise capacity without spawning 513 threads.
        for executor in ("server_local", "desktop_satellite"):
            with self.subTest(executor=executor):
                broker = ExecutorBroker(None, clock=lambda: 0)
                if executor == "server_local":
                    ledger = broker._server_local_ledger
                    ledger.update({("scope", str(i)): (SPEC.capability_id, "fingerprint", None) for i in range(512)})
                    result = broker.execute_server_local(tool_id=SPEC.capability_id, invocation_id="new",
                        dispatch=lambda: {"ok": True})
                    current = broker._server_local_ledger
                    self.assertEqual(result.status, "succeeded")
                else:
                    ledger = broker._ledger
                    ledger.update({("scope", str(i)): ("fingerprint", None) for i in range(512)})
                    result = broker.execute(spec=SPEC, receipt_value=RECEIPT.as_dict(), invocation_id="new", arguments={})
                    current = broker._ledger
                    self.assertEqual(result.status, "unavailable_before_dispatch")
                self.assertEqual(len(current), 513)
                for index in range(512):
                    self.assertIsNone(current[("scope", str(index))][-1])


if __name__ == "__main__":
    unittest.main()
