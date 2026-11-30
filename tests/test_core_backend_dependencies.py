from __future__ import annotations

import subprocess
import sys
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CoreBackendDependencyTests(unittest.TestCase):
    def test_core_engine_starts_without_optional_chroma_or_local_ml(self) -> None:
        script = '''
import importlib.abc, os, sys, tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
class WithoutOptionalML(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        root = fullname.split('.')[0]
        if root in {'chromadb', 'torch', 'sentence_transformers'}:
            raise ModuleNotFoundError(root, name=root)
sys.meta_path.insert(0, WithoutOptionalML())
with tempfile.TemporaryDirectory() as tmp:
    for name in list(os.environ):
        if name.startswith(('AKANE_', 'CHAT_', 'TEXT_', 'AUX_', 'VISION_', 'MEMCORE_', 'EMBEDDING_', 'QQ_')):
            os.environ.pop(name)
    empty = Path(tmp) / 'empty.env'
    empty.touch()
    os.environ.update(AKANE_ENV_FILE=str(empty), AKANE_DATA_ROOT=str(Path(tmp) / 'runtime'),
                      MEMCORE_RETRIEVAL_MODE='navigation', QQ_BRIDGE_ENABLED='false')
    from companion_v01.engine import AkaneMemoryEngine
    from companion_v01.engine_services import materials
    names = ('WorkspaceFileService', 'AttachmentInboxService', 'GeneratedFileService',
             'QQAttachmentIngestService', 'SessionImageMaterialResolver')
    with ExitStack() as stack:
        constructors = {name: stack.enter_context(patch.object(materials, name, wraps=getattr(materials, name)))
                        for name in names}
        engine = AkaneMemoryEngine(Path(tmp) / 'engine')
        for attr in ('workspace_file_service', 'attachment_inbox_service', 'generated_file_service',
                     'attachment_ingest_service', 'image_material_resolver'):
            getter = '_get_' + attr
            assert getattr(engine, getter)() is getattr(engine, attr)
            assert getattr(engine, getter)() is getattr(engine, attr)
        assert {name: spy.call_count for name, spy in constructors.items()} == dict.fromkeys(names, 1)
    assert engine.generated_file_service.attachment_service is engine.attachment_inbox_service
    assert engine.attachment_ingest_service.attachment_service is engine.attachment_inbox_service
    assert engine.attachment_ingest_service.vision_service is engine.vision_service
    assert engine.attachment_ingest_service.background_tasks is engine.background_tasks
    assert engine.memcore_manager.available
    assert engine.embedding_provider is None
    assert not hasattr(engine, 'vector_store')
    assert not hasattr(engine, '_embedding_reindex_thread')
    assert engine.close()['status'] == 'stopped'
    assert not {'chromadb', 'torch', 'sentence_transformers'}.intersection(sys.modules)
'''
        result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_backend_profile_excludes_heavy_optional_packages(self) -> None:
        runtime = (ROOT / "requirements-backend-runtime.txt").read_text(encoding="utf-8")
        packages = {line.split("#", 1)[0].strip().split("=")[0].split(">=")[0]
                    for line in runtime.splitlines() if line.strip() and not line.startswith("#")}
        self.assertTrue({"fastapi", "openai", "pydantic-settings"}.issubset(packages))
        self.assertFalse({"chromadb", "torch", "playwright", "edge-tts", "python-docx"} & packages)


if __name__ == "__main__":
    unittest.main()
