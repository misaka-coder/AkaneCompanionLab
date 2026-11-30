"""Policy selection, rejection details and shared JSON value copy."""

from dataclasses import dataclass
import json

from akane_plugin import ServiceDependency
from akane_plugin.policies import policy_service_id


@dataclass(frozen=True)
class PolicySelection:
    policy_id: str
    options: dict

    @property
    def dependency(self):
        return ServiceDependency(policy_service_id(self.policy_id), 1)


class ExecutionPolicyRejected(Exception):
    def __init__(self, policy_id, target, reason, *, decision=False, phase="before",
                 execution_status="not_started", scope="target_call", retryable=False,
                 execution_receipt=None):
        self.details = {"policy_id": policy_id, "phase": phase, "target": target,
            "reason": reason, "execution_status": execution_status, "scope": scope,
            "retryable": bool(retryable)}
        if execution_receipt is not None:
            self.details["execution_receipt"] = execution_receipt
        self.status = "policy_rejected" if decision else "policy_failed"
        super().__init__("execution_policy_rejected" if decision else "execution_policy_failed")


def _json_copy(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
