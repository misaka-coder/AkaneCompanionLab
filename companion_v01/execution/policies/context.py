"""Single policy ContextVar owners and host result handoff."""

from contextvars import ContextVar


policy_evaluation = ContextVar("execution_policy_evaluation", default=False)

_result_transform = ContextVar("execution_policy_result_transform", default=None)

_result_presentation = ContextVar("execution_policy_result_presentation", default=None)


def present_execution_result(tool_id, spec, result, rendered):
    presenter = _result_presentation.get()
    if presenter is None or policy_evaluation.get():
        return rendered
    return presenter(tool_id, spec, result, rendered)


def transform_execution_result(tool_id, spec, result):
    """Host-only pre-projection handoff; policy dependency calls cannot inherit it."""
    transform = _result_transform.get()
    if transform is None or policy_evaluation.get():
        return result
    return transform(tool_id, spec, result)
