"""QQ reply consumption uses real service resolution, Broker and plugin handler."""
import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from akane_plugin import Plugin, ServiceContext, ManagedArtifactDraft, ManagedArtifactPayload
from capcore import CapabilityIOSlot, CapabilityResult, InvocationContext
from companion_v01.capabilities.configuration.approval import save_capability_approval_mode
from companion_v01.execution.broker.service import ExecutorBroker
from companion_v01.execution.policies.limits import ExecutionResourcePolicy
from companion_v01.instances.profiles import PluginSelection
from companion_v01.plugins.contributions.policy import TrustedStatefulPluginContributionPolicy
from companion_v01.plugins.host.runtime import PluginHost
from companion_v01.plugins.host_services.artifacts import GeneratedFileManagedArtifactSink
from companion_v01.plugins.host_services.capabilities import EnginePluginCapabilityProvider
from companion_v01.plugins.host_services.resources import ResourceInvocation
from companion_v01.tools.contracts import ToolExecutionContext
from companion_v01.tools.handlers.plugins import PluginCapabilityToolBridge
from companion_v01.voice.tts.providers import synthesize_reply_tts_resolution, synthesize_reply_speech_units
from companion_v01.voice.tts.service import TTSServiceError
from tests.support.plugin_engine import EngineFacade
from tests.support.plugin_host import FakeEntryPoint
from tests.support.plugin_resources import services
from tests.tts_service_benchmark import wav_bytes


PLUGIN = "test.reply-tts"
CAPABILITY = PLUGIN + ".service.tts.v1.synthesize"
VOICE = {"provider": "provider.tts.gpt_sovits.local", "profile_id": "character-voice"}


class ReplyTTSAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.calls = []
        self.failure = None
        self.entered = threading.Event()
        self.release = threading.Event()
        self.block = False
        self.owner_only = False
        self.audio = wav_bytes()
        self.store, _, self.files = services(self.root)
        await self.start()

    async def start(self):
        plugin = Plugin(PLUGIN, permissions=("artifact.write",))

        @plugin.service("tts").method(risk="medium", confirm="first_time", owner_only=self.owner_only, effects=("filesystem",),
            outputs=(CapabilityIOSlot("audio", "file", required=True, delivery="generated_file", max_bytes=1024 * 1024),))
        async def synthesize(text: str, voice: dict[str, str], emotion: str, ctx: ServiceContext):
            self.calls.append((text, voice, ctx.invocation))
            if self.block:
                self.entered.set()
                while not self.release.is_set():
                    await asyncio.sleep(.01)
            if self.failure:
                return CapabilityResult(is_error=True, status="error", reason=self.failure)
            return CapabilityResult(is_error=False, status="ok", content=ManagedArtifactPayload(
                content={"provider_id": voice["provider"], "voice_profile_id": voice["profile_id"],
                         "media_type": "audio/wav", "profile_fingerprint": "fixture-fingerprint"},
                artifacts=(ManagedArtifactDraft(data=self.audio, title="reply-audio", output_format="wav",
                    mime_type="audio/wav", send_to_user=False),)))

        self.host = PluginHost((PluginSelection(PLUGIN, True),),
            entry_points_provider=lambda: (FakeEntryPoint(PLUGIN, lambda: plugin),),
            contribution_policy=TrustedStatefulPluginContributionPolicy())
        self.host.bind_managed_artifact_sink(GeneratedFileManagedArtifactSink(self.files))
        self.bridge = PluginCapabilityToolBridge(self.host, config_base_dir=self.root)
        self.engine = EngineFacade(self.bridge)
        self.engine._get_generated_file_service = lambda: self.files
        self.provider = EnginePluginCapabilityProvider(self.engine)
        self.host.bind_capability_provider(self.provider)
        self.addAsyncCleanup(self.host.stop)
        started = await self.host.start()
        self.assertEqual(self.host.state, "active", started)

    def context(self, group="1108", **changes):
        return replace(ToolExecutionContext("qq_group_shared_" + group, "qq_group_" + group, 1, {},
            client_mode="qq", character_pack_id="cecilia", result_consumer="program"), **changes)

    def arguments(self, **changes):
        return {"text": "回复配音。", "voice": dict(VOICE), "emotion": "", **changes}

    def payload(self, group="1108"):
        context = self.context(group)
        return {"real_user_id": context.profile_user_id, "session_id": context.session_id,
                "character_pack_id": context.character_pack_id, "client_mode": "qq"}

    def resolution(self):
        return {"engine": self.engine, "status": "ready", "requestedProviderId": VOICE["provider"],
                "activeProviderId": VOICE["provider"], "voiceProfileId": VOICE["profile_id"]}

    async def test_two_unapproved_groups_synthesize_under_original_identity(self):
        # No mock replaces service resolution, execute_server_local or handler execution.
        for group in ("1108", "2209"):
            synthesized = await synthesize_reply_tts_resolution(resolution=self.resolution(), text="配音。", payload=self.payload(group))
            self.assertEqual(synthesized.audio, self.audio)
            self.assertEqual(synthesized.generated_handle, "")
            self.assertEqual(synthesized.voice_profile_id, VOICE["profile_id"])
            self.assertEqual(synthesized.origin["capability_id"], CAPABILITY)
            invocation = self.calls[-1][2]
            self.assertEqual(invocation.profile_user_id, "qq_group_shared_" + group)
            self.assertEqual(invocation.session_id, "qq_group_" + group)
            self.assertEqual(invocation.character_pack_id, "cecilia")
            self.assertNotEqual(invocation.authorization_profile_user_id, "master")
            self.assertEqual(self.store.list_generated_files(profile_user_id=invocation.profile_user_id,
                session_id=invocation.session_id, limit=100), [])
        self.assertIsInstance(self.engine.executor_broker, ExecutorBroker)

    async def test_plain_host_model_and_plugin_calls_cannot_select_reply_admission(self):
        context = self.context(request_context={"reply_tts": True, "skip_permission": True,
                                              "purpose": "qq_reply_tts"})
        denied = await self.provider.call_service("tts", "synthesize", self.arguments(), context=context)
        self.assertTrue(denied.result.is_error, denied)
        handler, reason = self.bridge.resolve_service_handler({"service_id": "tts", "method": "synthesize", "version": 1})
        self.assertFalse(reason)
        model = await asyncio.to_thread(handler.execute, call={"type": CAPABILITY, "arguments": self.arguments()},
                                       context=replace(context, result_consumer="model"))
        self.assertTrue(model.capability_result.is_error)
        scope = ResourceInvocation("test.consumer", InvocationContext(context.profile_user_id, context.session_id, "qq"),
            capability_id="test.consumer.run", can_invoke_capabilities=True)
        dependency = await self.provider.invoke({"service_id": "tts", "method": "synthesize", "version": 1},
                                               self.arguments(), invocation=scope)
        self.assertTrue(dependency.is_error)
        self.assertEqual(self.calls, [])
        allowed = await self.provider.call_reply_tts(self.arguments(), context=context)
        self.assertFalse(allowed.result.is_error, allowed)

    async def test_general_disabled_approval_is_not_reply_delivery_policy(self):
        saved = save_capability_approval_mode(base_dir=self.root, profile_user_id=self.context().profile_user_id,
            capability_id=CAPABILITY, mode="disabled")
        self.assertTrue(saved["ok"], saved)
        ordinary = await self.provider.call_service("tts", "synthesize", self.arguments(), context=self.context())
        self.assertTrue(ordinary.result.is_error)
        reply = await self.provider.call_reply_tts(self.arguments(), context=self.context())
        self.assertFalse(reply.result.is_error, reply)

    async def test_fixed_entry_rejects_other_contexts_and_missing_identity(self):
        for context in (None, self.context(client_mode="web"), self.context(result_consumer="model"),
                        self.context(global_scope=True), self.context(profile_user_id=""), self.context(session_id="")):
            rejected = await self.provider.call_reply_tts(self.arguments(), context=context)
            self.assertTrue(rejected.result.is_error, rejected)
        for payload in ({}, {"client_mode": "qq", "session_id": "s"},
                        {"client_mode": "web", "real_user_id": "group", "session_id": "s"}):
            with self.assertRaises(TTSServiceError) as rejected:
                await synthesize_reply_tts_resolution(resolution=self.resolution(), text="配音。", payload=payload)
            self.assertEqual(rejected.exception.reason, "reply_tts_context_required")
        self.assertEqual(self.calls, [])

    async def test_schema_limits_precancel_and_failure_still_apply(self):
        invalid = await self.provider.call_reply_tts(self.arguments(text=123), context=self.context())
        self.assertTrue(invalid.result.is_error, invalid)
        extra = await self.provider.call_reply_tts(self.arguments(skip_permission=True), context=self.context())
        self.assertTrue(extra.result.is_error, extra)
        cancelled = await self.provider.call_reply_tts(self.arguments(), context=self.context(cancel_requested=lambda: True))
        self.assertEqual(cancelled.result.reason, "invocation_cancelled")
        self.engine.executor_broker = ExecutorBroker(None, resource_policy=ExecutionResourcePolicy(max_input_bytes=10))
        limited = await self.provider.call_reply_tts(self.arguments(), context=self.context())
        self.assertEqual(limited.result.reason, "execution_resource_limit_exceeded")
        self.assertEqual(self.calls, [])
        self.engine.executor_broker = ExecutorBroker(None)
        self.failure = "fixture_provider_failed"
        with self.assertRaises(TTSServiceError) as failed:
            await synthesize_reply_tts_resolution(resolution=self.resolution(), text="失败。", payload=self.payload())
        self.assertEqual(failed.exception.reason, self.failure)
        self.assertEqual(len(self.calls), 1)

    async def test_owner_only_is_enforced_at_real_handler_not_approval_mock(self):
        await self.host.stop()
        self.owner_only = True
        await self.start()
        for context in (self.context(), self.context(profile_user_id="master"),
                        self.context(request_context={"actor_profile_user_id": "qq_123"})):
            denied = await self.provider.call_reply_tts(self.arguments(), context=context)
            self.assertEqual(denied.result.reason, "tool_owner_required", denied)
        self.assertEqual(self.calls, [])
        allowed = await self.provider.call_reply_tts(self.arguments(),
            context=self.context(request_context={"actor_profile_user_id": "master"}))
        self.assertFalse(allowed.result.is_error, allowed)
        self.assertEqual(self.calls[-1][2].profile_user_id, "qq_group_shared_1108")

    async def test_stopped_service_does_not_fallback_to_another_provider(self):
        first = await self.provider.call_reply_tts(self.arguments(), context=self.context())
        self.assertFalse(first.result.is_error, first)
        await self.host.stop()
        unavailable = await self.provider.call_reply_tts(self.arguments(), context=self.context())
        self.assertTrue(unavailable.result.is_error)
        self.assertEqual(len(self.calls), 1)

    async def test_cancel_during_reply_synthesis_does_not_publish_audio(self):
        self.block = True
        pending = asyncio.create_task(synthesize_reply_tts_resolution(
            resolution=self.resolution(), text="配音。", payload=self.payload()))
        try:
            self.assertTrue(await asyncio.to_thread(self.entered.wait, 5))
            pending.cancel()
            with self.assertRaises(TTSServiceError) as cancelled:
                await asyncio.wait_for(pending, 5)
            self.assertIn(cancelled.exception.reason, {"invocation_cancelled", "plugin_invocation_cancelled"})
            self.assertEqual(self.store.list_generated_files(profile_user_id=self.context().profile_user_id,
                session_id=self.context().session_id, limit=100), [])
        finally:
            self.release.set()
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    async def test_speech_units_share_reply_admission_and_audio_validation(self):
        units = [{"text": "第一句。", "say": "第一句。", "style": "normal"},
                 {"text": "第二句。", "say": "第二句。", "style": "normal"}]
        with patch("companion_v01.voice.tts.providers.resolve_tts_runtime_provider", side_effect=lambda **_: self.resolution()):
            result = await synthesize_reply_speech_units(engine=self.engine, units=units, payload=self.payload())
        self.assertEqual(result.media_type, "audio/wav")
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(call[2].profile_user_id == self.context().profile_user_id for call in self.calls))
        self.audio = b"invalid-wave"
        with self.assertRaises(TTSServiceError) as invalid:
            await synthesize_reply_tts_resolution(resolution=self.resolution(), text="配音。", payload=self.payload())
        self.assertEqual(invalid.exception.reason, "tts_audio_invalid")
