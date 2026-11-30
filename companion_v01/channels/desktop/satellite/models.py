"""Private connection and receipt records for the shared desktop service."""
from __future__ import annotations

import asyncio
import concurrent.futures
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable
from companion_v01.execution.broker.contracts import BrokerExecutionResult


SATELLITE_PROTOCOL_VERSION = 1

SATELLITE_HEARTBEAT_SECONDS = 10

SATELLITE_LEASE_TTL_SECONDS = 30

SATELLITE_REGISTER_TIMEOUT_SECONDS = 8

_SAFE_DEVICE_SCOPE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass
class _PendingInvocation:
    connection_id: str = ""
    lease_epoch: str = ""
    offer_id: str = ""
    tool_id: str = ""
    cancelled: Callable[[], bool] | None = field(default=None, repr=False)
    event: threading.Event = field(default_factory=threading.Event)
    send_started: bool = False
    acknowledged: bool = False
    result: BrokerExecutionResult | None = None


@dataclass
class _SatelliteConnection:
    connection_id: str
    lease_epoch: str
    offer_id: str
    loop: asyncio.AbstractEventLoop
    outbound: asyncio.Queue[dict[str, Any]]
    expires_at: float
    connected_at: float
    bot_id: str
    tool_ids: frozenset[str]
    desktop_ui: bool = True
    presentation_only: bool = False


@dataclass
class _PendingAgentFrame:
    connection_id: str
    lease_epoch: str
    cancelled: Callable[[], bool] | None = field(default=None, repr=False)
    result: concurrent.futures.Future[dict[str, Any]] = field(
        default_factory=concurrent.futures.Future
    )
