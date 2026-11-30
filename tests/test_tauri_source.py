"""Keep the native-source checker on Rust's real out-of-line module paths."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests import tauri_source


class TauriSourceTests(unittest.TestCase):
    def test_explicit_paths_are_relative_to_containing_source_not_module_stem(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.rs").write_text("mod session;\n", encoding="utf-8")
            (root / "session.rs").write_text('#[path = "tabs.rs"]\nmod tabs;\n', encoding="utf-8")
            (root / "tabs.rs").write_text("pub fn production_tabs() {\n}\n", encoding="utf-8")
            with patch.object(tauri_source, "ROOT", root):
                sources = tauri_source.production_sources()
                self.assertEqual([p.name for p, _ in sources], ["main.rs", "session.rs", "tabs.rs"])
                self.assertIn("production_tabs", tauri_source.read_tauri_function("production_tabs"))

    def test_ordinary_file_and_directory_modules_keep_test_modules_out(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.rs").write_text("mod directory;\n#[cfg(test)]\nmod absent;\n", encoding="utf-8")
            (root / "directory").mkdir()
            (root / "directory/mod.rs").write_text("mod leaf;\nmod tests;\n", encoding="utf-8")
            (root / "directory/leaf.rs").write_text("const REAL: u8 = 1;\n", encoding="utf-8")
            with patch.object(tauri_source, "ROOT", root):
                self.assertEqual([p.relative_to(root).as_posix() for p, _ in tauri_source.production_sources()],
                                 ["main.rs", "directory/mod.rs", "directory/leaf.rs"])

    def test_missing_explicit_production_source_is_an_error_not_a_silent_skip(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.rs").write_text('#[path = "missing.rs"]\nmod actual;\n', encoding="utf-8")
            with patch.object(tauri_source, "ROOT", root), self.assertRaises(FileNotFoundError):
                tauri_source.production_sources()


if __name__ == "__main__":
    unittest.main()
