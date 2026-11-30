"""Keep Windows HTTP listeners alive when a peer resets a pending accept.

CPython's Proactor accept loop closes its listener on WinError 64 (gh-93821).
Retry that connection-level failure while retaining IOCP subprocess support.
"""
from __future__ import annotations

import asyncio
import logging
import sys


logger = logging.getLogger("akane.host.windows_event_loop")


def new_event_loop() -> asyncio.AbstractEventLoop:
    """Uvicorn loop factory; do not change the process-wide asyncio policy."""
    if sys.platform != "win32":
        return asyncio.new_event_loop()
    return asyncio.ProactorEventLoop(proactor=_AcceptRetryProactor())


if sys.platform == "win32":
    import _overlapped
    import socket
    import struct
    from asyncio.windows_events import IocpProactor

    class _AcceptRetryProactor(IocpProactor):
        def accept(self, listener):
            return self._loop.create_task(self._accept_connected_peer(listener))

        async def _accept_connected_peer(self, listener):
            while True:
                try:
                    return await self._accept_once(listener)
                except OSError as error:
                    if error.winerror != _overlapped.ERROR_NETNAME_DELETED or listener.fileno() == -1:
                        raise
                    logger.debug("Peer disconnected during accept; keeping the listener open.")
                    await asyncio.sleep(0)

        async def _accept_once(self, listener):
            # Keep CPython's IOCP registration and accepted-socket setup. Own the
            # socket in this coroutine so errors and cancellation both close it.
            self._register_with_iocp(listener)
            connection = self._get_accept_socket(listener.family)
            try:
                operation = _overlapped.Overlapped(0)
                operation.AcceptEx(listener.fileno(), connection.fileno())

                def finish_accept(_transferred, _key, completed):
                    completed.getresult()
                    connection.setsockopt(
                        socket.SOL_SOCKET,
                        _overlapped.SO_UPDATE_ACCEPT_CONTEXT,
                        struct.pack("@P", listener.fileno()),
                    )
                    connection.settimeout(listener.gettimeout())
                    return connection, connection.getpeername()

                return await self._register(operation, listener, finish_accept)
            except BaseException:
                connection.close()
                raise
