"""Bind the production program port to small engine test doubles."""
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.plugins.host_services.program import ProgramCapabilityCaller


def program_caller(engine):
    # Most integration fixtures own their broker already. Tiny handler-only
    # fixtures explicitly get a local test broker, never a production fallback.
    broker = getattr(engine, "executor_broker", None) or ExecutorBroker(None)
    return ProgramCapabilityCaller(
        resolve_handlers=lambda **kwargs: engine._resolve_tool_handlers(**kwargs),
        resolve_selection=lambda **kwargs: engine._resolve_capability_selection(**kwargs),
        broker=broker,
    )
