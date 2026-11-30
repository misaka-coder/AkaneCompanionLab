"""Bundled distribution/default selection use ordinary installation and overlays."""
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from companion_v01.bots.bindings.plugins import default_plugin_selections
from companion_v01.instances.profiles import PluginSelection
from companion_v01.plugins.management.selections import PluginSelectionStore

import tomllib

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("install_bundled_lyrics", ROOT / "scripts/install_bundled_lyrics.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
PLUGIN_ID = "akane.lyrics.syncedlyrics"
EXPECTED_VERSION = tomllib.loads((ROOT / "plugins/akane_lyrics_syncedlyrics/pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def distribution(version=EXPECTED_VERSION, *, entry=True, direct_url=None):
    return SimpleNamespace(
        version=version,
        entry_points=(
            SimpleNamespace(group="akane.plugins.v1", name=PLUGIN_ID),) if entry else (),
        read_text=lambda name: direct_url if name == "direct_url.json" else None,
    )


class BundledLyricsInstallationTests(unittest.TestCase):
    def test_missing_distribution_is_explicit_and_read_only_has_no_install(self):
        with patch.object(installer.importlib.metadata, "distribution", side_effect=importlib.metadata.PackageNotFoundError), \
             patch.object(installer.subprocess, "run") as run:
            self.assertFalse(installer.ensure_installed(check_only=True))
            self.assertEqual(default_plugin_selections(()), ())
        run.assert_not_called()

    def test_current_installed_distribution_is_noop_and_first_selection_is_normal(self):
        with patch.object(installer.importlib.metadata, "distribution", return_value=distribution()), \
             patch.object(installer.subprocess, "run") as run:
            self.assertTrue(installer.ensure_installed())
            self.assertEqual(default_plugin_selections(()), (PluginSelection(PLUGIN_ID, True),))
        run.assert_not_called()

    def test_explicit_allowlist_disabled_and_saved_user_disable_survive_reload(self):
        with patch.object(installer.importlib.metadata, "distribution", return_value=distribution()):
            explicit = (PluginSelection(PLUGIN_ID, False),)
            self.assertEqual(default_plugin_selections(explicit), explicit)
            defaults = default_plugin_selections(())
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "plugins.json"
            store = PluginSelectionStore(path, defaults=defaults, instance_id="instance")
            self.assertEqual(store.load(), defaults)
            store.save((PluginSelection(PLUGIN_ID, False),))
            reopened = PluginSelectionStore(path, defaults=defaults, instance_id="instance")
            self.assertEqual(reopened.load(), (PluginSelection(PLUGIN_ID, False),))
            reopened.save(defaults)
            self.assertEqual(reopened.load(), defaults)

    def test_wrong_entry_point_does_not_claim_installed_or_enable(self):
        with patch.object(installer.importlib.metadata, "distribution", return_value=distribution(entry=False)):
            self.assertEqual(installer.installed_version(), "")
            self.assertEqual(default_plugin_selections(()), ())

    def test_source_directory_or_editable_install_is_rejected_and_repaired_with_wheel(self):
        for payload in (
            json.dumps({"dir_info": {}, "url": "file:///plugins/akane_lyrics_syncedlyrics"}),
            json.dumps({"dir_info": {"editable": True}, "url": "file:///plugins/akane_lyrics_syncedlyrics"}),
            "{not-json",
        ):
            with self.subTest(direct_url=payload):
                bad_dist = distribution(direct_url=payload)
                good_dist = distribution(direct_url=json.dumps({
                    "archive_info": {"hash": "sha256=abc"},
                    "url": "file:///tmp/akane_lyrics_syncedlyrics.whl",
                }))
                with patch.object(installer.importlib.metadata, "distribution", return_value=bad_dist), \
                     patch.object(installer.subprocess, "run") as run:
                    self.assertEqual(installer.installed_version(), "")
                    self.assertFalse(installer.ensure_installed(check_only=True))
                run.assert_not_called()

                calls = []
                def run_repair(command, *, check):
                    calls.append(command)
                    if "wheel" in command:
                        target = Path(command[command.index("--wheel-dir") + 1])
                        (target / f"akane_lyrics_syncedlyrics-{EXPECTED_VERSION}-py3-none-any.whl").write_bytes(b"fixture")

                with patch.object(installer.importlib.metadata, "distribution", side_effect=[bad_dist, good_dist]), \
                     patch.object(installer.subprocess, "run", side_effect=run_repair):
                    self.assertTrue(installer.ensure_installed())
                self.assertEqual(len(calls), 2)
                self.assertIn("--force-reinstall", calls[1])

    def test_new_install_builds_and_installs_only_local_wheel_and_checks_result(self):
        calls = []
        def run(command, *, check):
            calls.append(command)
            if "wheel" in command:
                target = Path(command[command.index("--wheel-dir") + 1])
                (target / f"akane_lyrics_syncedlyrics-{EXPECTED_VERSION}-py3-none-any.whl").write_bytes(b"fixture")
        with patch.object(installer, "installed_version", side_effect=["", EXPECTED_VERSION]), \
             patch.object(installer.subprocess, "run", side_effect=run):
            self.assertTrue(installer.ensure_installed())
        self.assertEqual(len(calls), 2)
        self.assertIn("--no-deps", calls[0])
        self.assertIn("--no-build-isolation", calls[0])
        self.assertIn("--no-index", calls[1])
        self.assertIn("--no-deps", calls[1])

    def test_failed_install_never_claims_success(self):
        with patch.object(installer, "installed_version", return_value=""), \
             patch.object(installer.subprocess, "run", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                installer.ensure_installed()

    def test_windows_first_run_upgrade_and_read_only_are_wired(self):
        text = (ROOT / "scripts/bootstrap_akane_windows.ps1").read_text(encoding="utf-8-sig")
        function = text.split("function Ensure-PythonEnvironment", 1)[1].split("function Get-EnvValue", 1)[0]
        self.assertIn('"scripts\\install_bundled_lyrics.py") --check', function)
        self.assertIn('& $venvPython $lyricsInstaller --check', function)
        self.assertIn('& $venvPython $lyricsInstaller\n', function)
        self.assertIn('if ($ReadOnly)', function)
        self.assertIn('bundled_lyrics_plugin_missing_run_prepare', function)
        dependency = (ROOT / "scripts/install_dependencies.py").read_text(encoding="utf-8")
        self.assertIn('str(ROOT / "plugins" / "akane_lyrics_syncedlyrics")', dependency)
        self.assertNotIn('"install_bundled_lyrics.py"', dependency)

    def test_real_offline_wheel_install_discovery_and_noop_in_isolated_environment(self):
        with tempfile.TemporaryDirectory(prefix="akane-lyrics-distribution-") as temporary:
            root = Path(temporary)
            checkout = root / "checkout"
            (checkout / "scripts").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts/install_bundled_lyrics.py", checkout / "scripts/install_bundled_lyrics.py")
            shutil.copytree(ROOT / "plugins/akane_lyrics_syncedlyrics", checkout / "plugins/akane_lyrics_syncedlyrics",
                            ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__"))
            environment = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
            subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", str(root / "venv")],
                           check=True, capture_output=True, env=environment)
            python = root / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            # Provision the same build tools declared by both runtime profiles,
            # reusing their already installed bytes rather than querying PyPI.
            site = root / "venv" / ("Lib/site-packages" if os.name == "nt" else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
            for package in ("setuptools", "wheel"):
                supplied = importlib.metadata.distribution(package)
                base = Path(supplied.locate_file("")).resolve()
                for record in supplied.files:
                    source = Path(supplied.locate_file(record)).resolve()
                    if source.is_file() and source.is_relative_to(base):
                        target = site / source.relative_to(base)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, target)
            script = checkout / "scripts/install_bundled_lyrics.py"
            missing = subprocess.run([str(python), str(script), "--check"], capture_output=True, env=environment)
            self.assertEqual(missing.returncode, 1)
            installed = subprocess.run([str(python), str(script)], capture_output=True, text=True, env=environment)
            self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
            subprocess.run([str(python), str(script), "--check"], check=True, capture_output=True, env=environment)
            receipt = subprocess.run([str(python), "-c", "import importlib.metadata as m,json;d=m.distribution('akane-lyrics-syncedlyrics');print(json.dumps({'version':d.version,'entry':[(e.group,e.name,e.value) for e in d.entry_points],'location':str(d.locate_file(''))}))"],
                check=True, capture_output=True, text=True, env=environment)
            value = json.loads(receipt.stdout)
            self.assertEqual(value["version"], EXPECTED_VERSION)
            self.assertEqual(value["entry"], [["akane.plugins.v1", PLUGIN_ID, "akane_lyrics_syncedlyrics:create_plugin"]])
            self.assertTrue(Path(value["location"]).is_relative_to(root / "venv"))
            audit_check = subprocess.run(
                [str(python), "-c",
                 "import importlib.metadata as m, json; d=m.distribution('akane-lyrics-syncedlyrics'); "
                 "raw=d.read_text('direct_url.json'); data=json.loads(raw) if raw else {}; "
                 "assert 'dir_info' not in data, data"],
                check=True, capture_output=True, text=True, env=environment)
            self.assertEqual(audit_check.returncode, 0)
            before = {p: p.stat().st_mtime_ns for p in Path(value["location"]).glob("akane_lyrics_syncedlyrics*/*") if p.is_file()}
            subprocess.run([str(python), str(script)], check=True, capture_output=True, env=environment)
            self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})
            from companion_v01.plugins.process.process import PluginGenerationProcess
            milliseconds = []
            for index in range(3):
                process = PluginGenerationProcess(project_root=ROOT, site_dir=Path(value["location"]),
                    plugin_id=PLUGIN_ID, work_dir=root / f"worker-{index}")
                try:
                    began = time.perf_counter()
                    process.start()
                    milliseconds.append(round((time.perf_counter() - began) * 1000, 3))
                    snapshot = process.public_status_snapshot()["contribution_snapshot"]
                    self.assertEqual(snapshot["capabilities"], [])
                    self.assertEqual(snapshot["services"][0]["service_id"], "music_lyrics")
                finally:
                    process.stop()
            print("BUNDLED_LYRICS_COLD_START " + json.dumps({"start_ms": milliseconds,
                "processes_per_active_provider": 1, "external_queries": 0}))


if __name__ == "__main__":
    unittest.main()
