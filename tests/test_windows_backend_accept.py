"""Real Windows listeners with deterministic IOCP accept-completion failures."""
from __future__ import annotations

import asyncio
import sys
import unittest

import uvicorn

from companion_v01.host.windows_event_loop import new_event_loop


@unittest.skipUnless(sys.platform == "win32", "Windows IOCP is required")
class WindowsBackendAcceptTests(unittest.TestCase):
    def make_loop(self, *error_codes):
        loop = new_event_loop()
        proactor = loop._proactor
        register = proactor._register
        get_socket = proactor._get_accept_socket
        remaining = list(error_codes)
        accepted_sockets = []
        errors = []

        def register_with_failure(operation, obj, callback=None):
            if callback is not None and callback.__name__ == "finish_accept" and remaining:
                code = remaining.pop(0)

                def fail_completed_accept(_transferred, _key, completed):
                    completed.getresult()
                    raise OSError(22, "fixture accept completion failure", None, code)

                callback = fail_completed_accept
            return register(operation, obj, callback)

        def record_socket(family):
            connection = get_socket(family)
            accepted_sockets.append(connection)
            return connection

        proactor._register = register_with_failure
        proactor._get_accept_socket = record_socket
        loop.set_exception_handler(lambda _loop, context: errors.append(context))
        return loop, accepted_sockets, errors

    async def start_http_server(self):
        async def respond(_reader, writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        return await asyncio.start_server(respond, "127.0.0.1", 0)

    async def read_response(self, port):
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 3)
        try:
            return await asyncio.wait_for(reader.read(), 3)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    def test_peer_resets_keep_real_listener_serving_and_close_failed_sockets(self):
        loop, sockets, errors = self.make_loop(64, 64)

        async def exercise():
            server = await self.start_http_server()
            port = server.sockets[0].getsockname()[1]
            try:
                for _ in range(2):
                    try:
                        self.assertEqual(await self.read_response(port), b"")
                    except ConnectionError:
                        pass
                for _ in range(3):
                    self.assertIn(b"200 OK", await self.read_response(port))
                self.assertTrue(server.is_serving())
                self.assertTrue(all(connection.fileno() == -1 for connection in sockets[:2]))
            finally:
                server.close()
                await server.wait_closed()
                await asyncio.sleep(0)

        with asyncio.Runner(loop_factory=lambda: loop) as runner:
            runner.run(exercise())
        self.assertEqual(errors, [])
        self.assertTrue(all(connection.fileno() == -1 for connection in sockets))

    def test_other_accept_errors_remain_visible_and_close_the_listener(self):
        loop, sockets, errors = self.make_loop(10013)

        async def exercise():
            server = await self.start_http_server()
            listener = server.sockets[0]
            try:
                try:
                    await self.read_response(listener.getsockname()[1])
                except ConnectionError:
                    pass
                await asyncio.sleep(0)
                self.assertEqual(listener.fileno(), -1)
            finally:
                server.close()
                await server.wait_closed()

        with asyncio.Runner(loop_factory=lambda: loop) as runner:
            runner.run(exercise())
        self.assertEqual(len(errors), 1, errors)
        self.assertEqual(errors[0]["message"], "Accept failed on a socket")
        self.assertEqual(errors[0]["exception"].winerror, 10013)
        self.assertTrue(all(connection.fileno() == -1 for connection in sockets))

    def test_closing_server_cancels_pending_accept_and_closes_its_socket(self):
        loop, sockets, errors = self.make_loop()

        async def exercise():
            server = await self.start_http_server()
            await asyncio.sleep(0)
            self.assertEqual(len(sockets), 1)
            server.close()
            await server.wait_closed()
            await asyncio.sleep(0)

        with asyncio.Runner(loop_factory=lambda: loop) as runner:
            runner.run(exercise())
        self.assertEqual(errors, [])
        self.assertTrue(all(connection.fileno() == -1 for connection in sockets))

    def test_uvicorn_factory_keeps_async_subprocess_pipes_working(self):
        config = uvicorn.Config("unused:app", loop="companion_v01.host.windows_event_loop:new_event_loop")
        self.assertIs(config.get_loop_factory(), new_event_loop)

        async def exercise():
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "print('subprocess-ready')",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                output, errors = await asyncio.wait_for(process.communicate(), 5)
                self.assertEqual(process.returncode, 0, errors)
                self.assertEqual(output.strip(), b"subprocess-ready")
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

        with asyncio.Runner(loop_factory=config.get_loop_factory()) as runner:
            self.assertIsInstance(runner.get_loop(), asyncio.ProactorEventLoop)
            runner.run(exercise())


if __name__ == "__main__":
    unittest.main()
