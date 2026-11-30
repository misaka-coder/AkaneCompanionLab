"""Resolve configured policy selections and existing service descriptors."""

import json

from akane_plugin.policies import (
    POLICY_DECISION_SCHEMA,
    POLICY_OBSERVATION_SCHEMA,
    POLICY_PRESENTATION_RESULT_SCHEMA,
    POLICY_PRESENTATION_SCHEMA,
    POLICY_REQUEST_SCHEMA,
    POLICY_SERVICE_PREFIX,
    POLICY_TRANSFORM_SCHEMA,
    POLICY_WRAP_REQUEST_SCHEMA,
    POLICY_WRAP_RESULT_SCHEMA,
    policy_service_id,
)
from akane_plugin.service_contracts import service_method_info
from capcore import build_tool_spec

from companion_v01.execution.policies.contracts import PolicySelection, _json_copy


def policy_tool_spec(handler):
    getter = getattr(handler, "tool_spec", None)
    return getter() if callable(getter) else None


def valid_policy_descriptor(descriptor):
    info = service_method_info(descriptor)
    if not info or not info["service_id"].startswith(POLICY_SERVICE_PREFIX) or info["version"] != 1:
        return False
    if descriptor.effects or descriptor.risk != "low" or descriptor.confirm != "never" or descriptor.outputs:
        return False
    schemas = {"before": (POLICY_REQUEST_SCHEMA, POLICY_DECISION_SCHEMA),
               "wrap": (POLICY_WRAP_REQUEST_SCHEMA, POLICY_WRAP_RESULT_SCHEMA),
               "transform": (POLICY_OBSERVATION_SCHEMA, POLICY_TRANSFORM_SCHEMA),
               "present": (POLICY_PRESENTATION_SCHEMA, POLICY_PRESENTATION_RESULT_SCHEMA),
               "observe": (POLICY_OBSERVATION_SCHEMA, {"type": "null"})}
    if info["method"] not in schemas:
        return False
    spec = build_tool_spec(descriptor)
    return (spec.input_schema, spec.output_schema) == schemas[info["method"]]


def load_execution_policies(value):
    try:
        raw = json.loads(value) if isinstance(value, str) else value
        if not isinstance(raw, list):
            raise ValueError
        selected, ids = [], set()
        for item in raw:
            if not isinstance(item, dict) or set(item) - {"policy_id", "options"}:
                raise ValueError
            policy_id = item["policy_id"]
            policy_service_id(policy_id)
            if policy_id in ids or not isinstance(item.get("options", {}), dict):
                raise ValueError
            ids.add(policy_id)
            selected.append(PolicySelection(policy_id, _json_copy(item.get("options", {}))))
        return tuple(selected)
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise ValueError("execution_policy_configuration_invalid") from None
