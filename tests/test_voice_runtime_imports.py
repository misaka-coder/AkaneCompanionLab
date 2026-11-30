"""Cold audio storage use must not initialize unrelated voice clients."""
import subprocess
import sys
import unittest
from pathlib import Path


class VoiceRuntimeImportTests(unittest.TestCase):
    def test_generation_codec_does_not_initialize_unrelated_channel_authority(self):
        code = """
import sys
import companion_v01.plugins.process.codec as codec
assert 'channelcore_onebot' not in sys.modules
from companion_v01.plugins.process.event_payload import event_payload_to_wire, event_payload_from_wire
assert event_payload_from_wire(event_payload_to_wire({'text': 'same payload'})) == {'text': 'same payload'}
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_service_contracts_do_not_load_model_tables_and_receipt_types_are_shared(self):
        code = """
import sys
from companion_v01.tools.contracts import ToolExecutionContext, BaseToolHandler
from companion_v01.execution.broker.service import ExecutorBroker
assert 'companion_v01.tools.definitions.builtins' not in sys.modules
assert 'companion_v01.tools.exposure.registry' not in sys.modules
assert 'memcore' not in sys.modules
from companion_v01.execution.broker.contracts import CapabilityOfferSource, ExecutionReceipt
from companion_v01.tools.exposure.registry import CapabilityOfferSource as RegistrySource, ExecutionReceipt as RegistryReceipt
assert RegistrySource is CapabilityOfferSource
assert RegistryReceipt is ExecutionReceipt
from companion_v01.tools.definitions.builtins import TOOL_SPEC_BY_TYPE, TOOL_METADATA_BY_TYPE
handler = BaseToolHandler()
handler.tool_type = 'web_search'
assert handler.tool_spec() is TOOL_SPEC_BY_TYPE['web_search']
assert handler.tool_metadata() is TOOL_METADATA_BY_TYPE['web_search']
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_audio_port_import_keeps_clients_cold_and_public_aliases_identical(self):
        code = """
import sys
from companion_v01.voice import FileVoiceAudioArtifactPort
from companion_v01.voice.storage.artifacts import FileVoiceAudioArtifactPort as Direct
assert FileVoiceAudioArtifactPort is Direct
for name in ('asr.providers', 'realtime.dispatch', 'thinking.executor', 'runtime.service'):
    assert 'companion_v01.voice.' + name not in sys.modules, name
import companion_v01.voice as voice
assert 'AkaneVoiceRuntimeService' in dir(voice)
from companion_v01.voice import AkaneVoiceRuntimeService
from companion_v01.voice.runtime.service import AkaneVoiceRuntimeService as Production
assert AkaneVoiceRuntimeService is Production
assert voice.AkaneVoiceRuntimeService is Production
try:
    voice.not_a_voice_port
except AttributeError:
    pass
else:
    raise AssertionError('unknown export accepted')
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
