"""Public voice ports, loaded only when their owning module is requested.

Reading a durable audio artifact must not initialize ASR, realtime transport or
the thinking agent. Public names remain aliases of the original definitions.
"""
from __future__ import annotations

from importlib import import_module

_EXPORT_MODULES = {
    'AkaneVoiceRuntimeHost': 'companion_v01.voice.host.runtime',
    'AkaneVoicePlaybackCommandExecutor': 'companion_v01.voice.playback.executor',
    'AkaneVoiceTTSCommandExecutor': 'companion_v01.voice.tts.executor',
    'FileVoiceAudioArtifactPort': 'companion_v01.voice.storage.artifacts',
    'FileVoiceTextArtifactPort': 'companion_v01.voice.storage.artifacts',
    'FUN_ASR_REALTIME_PROVIDER_ID': 'companion_v01.voice.asr.providers',
    'SqliteVoiceRuntimeJournal': 'companion_v01.voice.storage.journal',
    'VoiceCommandExecutionResult': 'companion_v01.voice.host.contracts',
    'VoiceCommandExecutor': 'companion_v01.voice.host.contracts',
    'VoiceCommandRouterExecutor': 'companion_v01.voice.tts.commands',
    'VoiceCommandReceiptDrainResult': 'companion_v01.voice.host.contracts',
    'VoiceCommandReceiptLoadResult': 'companion_v01.voice.host.contracts',
    'VoiceCommandReceiptRecord': 'companion_v01.voice.host.contracts',
    'VoiceHostDispatchResult': 'companion_v01.voice.host.contracts',
    'VoiceHostDriveResult': 'companion_v01.voice.host.contracts',
    'VoiceHostPortResult': 'companion_v01.voice.host.contracts',
    'VoiceASRBridgeResult': 'companion_v01.voice.asr.bridge',
    'VoiceASREarlyCandidate': 'companion_v01.voice.asr.realtime_turn',
    'VoiceASRProviderResolution': 'companion_v01.voice.asr.providers',
    'VoiceASRRealtimeTurnCoordinator': 'companion_v01.voice.asr.realtime_turn',
    'VoiceASRRealtimeTurnResult': 'companion_v01.voice.asr.realtime_turn',
    'VoiceASRSessionBridge': 'companion_v01.voice.asr.bridge',
    'VoiceAudioArtifactPort': 'companion_v01.voice.tts.commands',
    'VoiceAudioArtifactReadResult': 'companion_v01.voice.storage.contracts',
    'VoiceAudioArtifactResult': 'companion_v01.voice.storage.contracts',
    'VoiceProjectionDrainResult': 'companion_v01.voice.host.contracts',
    'VoiceProjectionOutboxLoadResult': 'companion_v01.voice.host.contracts',
    'VoiceProjectionPort': 'companion_v01.voice.host.contracts',
    'VoicePlaybackDeliveryChannel': 'companion_v01.voice.playback.channel',
    'VoicePlaybackControlRequest': 'companion_v01.voice.playback.contracts',
    'VoicePlaybackDeliveryRequest': 'companion_v01.voice.playback.contracts',
    'VoicePlaybackDeliveryResult': 'companion_v01.voice.playback.contracts',
    'VoiceReadableTextArtifactPort': 'companion_v01.voice.tts.commands',
    'VoiceRuntimeJournal': 'companion_v01.voice.host.contracts',
    'AkaneVoiceEventFactory': 'companion_v01.voice.runtime.events',
    'AkaneVoiceRuntimeCall': 'companion_v01.voice.runtime.sessions',
    'AkaneVoiceRuntimeService': 'companion_v01.voice.runtime.service',
    'AkaneVoiceCandidateValidationCommandExecutor': 'companion_v01.voice.thinking.candidate',
    'AkaneVoiceSemanticPulseCommandExecutor': 'companion_v01.voice.thinking.semantic_pulse',
    'MemcoreVoiceProjectionPort': 'companion_v01.voice.runtime.events',
    'VoiceRuntimeCallOpenResult': 'companion_v01.voice.runtime.sessions',
    'AkaneThinkingAgentCommandExecutor': 'companion_v01.voice.thinking.executor',
    'VoiceThinkingStartResult': 'companion_v01.voice.thinking.context',
    'VOICE_REALTIME_MAX_FRAME_BYTES': 'companion_v01.voice.realtime.protocol',
    'VOICE_REALTIME_CALL_PROTOCOL_VERSION': 'companion_v01.voice.realtime.protocol',
    'VOICE_REALTIME_PROTOCOL_VERSION': 'companion_v01.voice.realtime.protocol',
    'VOICE_PLAYBACK_OUTPUT_MODE': 'companion_v01.voice.playback.contracts',
    'VoiceRealtimeCallFactory': 'companion_v01.voice.realtime.protocol',
    'VoiceRealtimeCallWebSocketSession': 'companion_v01.voice.realtime.call',
    'VoiceRealtimeCoordinatorFactory': 'companion_v01.voice.realtime.protocol',
    'VoiceRealtimeCoordinatorResolution': 'companion_v01.voice.realtime.protocol',
    'VoiceRealtimeOpenRequest': 'companion_v01.voice.realtime.protocol',
    'VoiceRealtimeWebSocketSession': 'companion_v01.voice.realtime.turn',
    'VoiceJournalLoadResult': 'companion_v01.voice.storage.contracts',
    'VoiceJournalReplayResult': 'companion_v01.voice.storage.contracts',
    'VoiceResponseStreamBridge': 'companion_v01.voice.thinking.stream_bridge',
    'VoiceStreamBridgeResult': 'companion_v01.voice.thinking.stream_bridge',
    'VoiceStreamEventFactory': 'companion_v01.voice.thinking.stream_bridge',
    'VoiceTextArtifactPort': 'companion_v01.voice.thinking.stream_bridge',
    'VoiceTextArtifactReadResult': 'companion_v01.voice.storage.contracts',
    'VoiceTextArtifactResult': 'companion_v01.voice.thinking.stream_bridge',
    'build_voice_asr_provider': 'companion_v01.voice.asr.providers',
    'handle_voice_realtime_websocket': 'companion_v01.voice.realtime.dispatch',
}

__all__ = list(_EXPORT_MODULES)


def __getattr__(name):
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
