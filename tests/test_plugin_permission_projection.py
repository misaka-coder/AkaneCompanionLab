"""The three process callback lanes share approval and identity boundaries."""
import unittest
from unittest.mock import AsyncMock, Mock

from capcore import InvocationContext
from companion_v01.plugins.process.process import PluginGenerationProcess
from companion_v01.plugins.callbacks.router import GenerationHostCallbackRouter
from companion_v01.plugins.process.protocol import PLUGIN_GENERATION_PROTOCOL
from companion_v01.plugins.host_services.connections import ScopedPluginConnectionPort
from companion_v01.plugins.host_services.resources import (
    ResourceInvocation, ScopedPluginResourcePort, current_resource_invocation,
)


class PluginPermissionProjectionTests(unittest.IsolatedAsyncioTestCase):
    def process(self, approved):
        process = PluginGenerationProcess.__new__(PluginGenerationProcess)
        process.plugin_id = "test.projection"
        process.generation_id = "generation"
        process._permissions = ("network.read", "connection.image_generation.read")
        process._approved_permissions = process._permissions if approved else None
        process._connection_specs = ()
        process._callback_router = Mock()
        process._callback_router.finish_invocation = AsyncMock()
        return process

    async def test_all_three_lanes_use_same_approved_permissions(self):
        for approved in (False, True):
            with self.subTest(approved=approved):
                process = self.process(approved)
                expected = process._permissions if approved else ("network.read",)
                process.begin_service_invocation()
                self.assertEqual(process._callback_router.begin_service_invocation.call_args.kwargs["permissions"], expected)
                async with process.background_service_scope_factory("service"):
                    self.assertEqual(process._callback_router.begin_service_invocation.call_args.kwargs["permissions"], expected)
                process._send_request = Mock(side_effect=RuntimeError("test-stop-before-worker"))
                with self.assertRaisesRegex(RuntimeError, "test-stop-before-worker"):
                    await process._invoke_scoped("invoke", {}, capability_id="test.projection.run",
                                                 context=InvocationContext("owner", "session", "web"))
                self.assertEqual(process._callback_router.begin_invocation.call_args.kwargs["permissions"], expected)

    async def test_unbound_connection_callback_never_calls_provider_even_when_approved(self):
        output = []
        router = GenerationHostCallbackRouter(generation_id="generation", start_timeout_seconds=0.1,
                                              write_response=output.append)
        self.addCleanup(router.close)
        provider = Mock(resolve=AsyncMock())
        router.bind_connection_provider(provider)
        process = self.process(True)
        process._callback_router = router
        process.begin_service_invocation()
        try:
            router.dispatch({"protocol": PLUGIN_GENERATION_PROTOCOL, "generation_id": "generation",
                             "callback_id": "a" * 32, "callback": "connection.resolve",
                             "invocation_id": process.service_scope_id, "name": "image_generation"})
            self.assertEqual(output[-1]["reason"], "connection_context_required")
            provider.resolve.assert_not_called()
        finally:
            await process.end_service_invocation()

    async def test_unbound_direct_ports_do_not_allocate_or_resolve(self):
        invocation = ResourceInvocation("test.projection", InvocationContext(), connection_names=("image_generation",))
        token = current_resource_invocation.set(invocation)
        self.addCleanup(current_resource_invocation.reset, token)
        provider = Mock(resolve=AsyncMock())
        connection = ScopedPluginConnectionPort("test.projection", provider)
        result = await connection.resolve("image_generation")
        self.assertEqual(result.reason, "connection_context_required")
        provider.resolve.assert_not_called()
        resources = ScopedPluginResourcePort("test.projection", Mock())
        with self.assertRaisesRegex(RuntimeError, "resource_context_required"):
            await resources.work_directory()
        self.assertIsNone(invocation.temporary)
