"""Target receipts, offer-source protocol and original broker results."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from capcore import CapabilityToolSpec


@dataclass(frozen=True)
class ExecutionReceipt:
    instance_id: str
    tool_id: str
    offer_id: str
    lease_epoch: str
    offer_expires_at: float
    spec_version: str
    schema_version: int
    schema_hash: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "tool_id": self.tool_id,
            "offer_id": self.offer_id,
            "lease_epoch": self.lease_epoch,
            "offer_expires_at": self.offer_expires_at,
            "spec_version": self.spec_version,
            "schema_version": self.schema_version,
            "schema_hash": self.schema_hash,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "ExecutionReceipt | None":
        if not isinstance(value, Mapping):
            return None
        try:
            receipt = cls(
                instance_id=str(value.get("instance_id") or "").strip(),
                tool_id=str(value.get("tool_id") or "").strip(),
                offer_id=str(value.get("offer_id") or "").strip(),
                lease_epoch=str(value.get("lease_epoch") or "").strip(),
                offer_expires_at=float(value.get("offer_expires_at") or 0),
                spec_version=str(value.get("spec_version") or "").strip(),
                schema_version=int(value.get("schema_version") or 0),
                schema_hash=str(value.get("schema_hash") or "").strip().lower(),
            )
        except (TypeError, ValueError):
            return None
        if not all(
            (
                receipt.instance_id,
                receipt.tool_id,
                receipt.offer_id,
                receipt.lease_epoch,
                receipt.spec_version,
                receipt.schema_hash,
            )
        ):
            return None
        return receipt


@dataclass(frozen=True)
class BrokerExecutionResult:
    status: str
    reason: str = ""
    model_feedback: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ServerLocalBrokerResult:
    status: str
    reason: str = ""
    result: Any = None
    resource_limit: dict[str, Any] | None = None
    policy_failure: dict[str, Any] | None = None
    diagnostic: dict[str, str] | None = None


class CapabilityOfferSource(Protocol):
    instance_id: str

    def resolve_receipt(self, spec: CapabilityToolSpec) -> ExecutionReceipt | None: ...

    def validate_receipt(self, spec: CapabilityToolSpec, receipt: ExecutionReceipt) -> str: ...

    def dispatch(
        self,
        *,
        spec: CapabilityToolSpec,
        receipt: ExecutionReceipt,
        invocation_id: str,
        arguments: Mapping[str, Any],
        timeout_seconds: float,
    ) -> BrokerExecutionResult: ...
