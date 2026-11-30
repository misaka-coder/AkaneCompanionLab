"""Keep realtime wire types independent from transport and production clients."""

from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class VoiceRealtimeBoundaryTests(unittest.TestCase):
    def test_wire_types_are_lazy_and_keep_public_aliases_identical(self):
        code = """
import sys
from companion_v01.voice import VoiceRealtimeOpenRequest, VoiceRealtimeCoordinatorResolution
from companion_v01.voice.realtime.protocol import VoiceRealtimeOpenRequest as Direct
assert VoiceRealtimeOpenRequest is Direct
for name in ('realtime.dispatch', 'runtime.service', 'asr.providers'):
    assert 'companion_v01.voice.' + name not in sys.modules, name
from companion_v01.voice.realtime.protocol import VoiceRealtimeOpenRequest as Protocol
assert Protocol is Direct
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0)

    def test_session_and_dispatch_exports_use_their_implementations_directly(self):
        code = """
import sys
from companion_v01.voice import (
    VoiceRealtimeWebSocketSession, VoiceRealtimeCallWebSocketSession, handle_voice_realtime_websocket,
)
from companion_v01.voice.realtime.turn import VoiceRealtimeWebSocketSession as Turn
from companion_v01.voice.realtime.call import VoiceRealtimeCallWebSocketSession as Call
from companion_v01.voice.realtime.dispatch import handle_voice_realtime_websocket as Dispatch
assert VoiceRealtimeWebSocketSession is Turn
assert VoiceRealtimeCallWebSocketSession is Call
assert handle_voice_realtime_websocket is Dispatch
for name in ('runtime.service', 'asr.providers'):
    assert 'companion_v01.voice.' + name not in sys.modules, name
import companion_v01.voice.realtime.dispatch as dispatcher
assert dispatcher.VoiceRealtimeWebSocketSession is Turn
assert dispatcher.VoiceRealtimeCallWebSocketSession is Call
assert dispatcher.handle_voice_realtime_websocket is Dispatch
"""
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0)

    def test_package_marker_has_no_implementation_or_reverse_facade_dependencies(self):
        runtime = ROOT / "companion_v01" / "voice" / "realtime"
        facade = ast.parse((runtime / "__init__.py").read_text(encoding="utf-8"))
        self.assertTrue(all(isinstance(node, (ast.Expr, ast.ImportFrom)) for node in facade.body))
        for path in runtime.glob("*.py"):
            if path.name == "__init__.py":
                continue
            with self.subTest(module=path.stem):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotEqual((node.module or "").split(".")[-1], "realtime_transport")
                    elif isinstance(node, ast.Import):
                        self.assertFalse(any(alias.name.endswith(".realtime_transport") for alias in node.names))


if __name__ == "__main__":
    unittest.main()
