"""Dependency setup resolves local SDK/provider metadata before its final checks."""
from contextlib import nullcontext
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import install_dependencies as installer

ROOT = Path(__file__).resolve().parents[1]


class LyricsDependencySetupTests(unittest.TestCase):
    def test_both_profile_supplies_include_provider_dependencies_and_build_tools(self):
        for name in ("requirements-runtime.txt", "requirements-backend-runtime.txt"):
            requirements = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("syncedlyrics>=1,<2", requirements)
            self.assertIn("setuptools>=77", requirements)

    def test_each_profile_and_supply_uses_resolver_before_checks(self):
        for profile in ("backend", "full"):
            for supply in ("index", "offline", "public"):
                with self.subTest(profile=profile, supply=supply):
                    events = []
                    def pip(*args):
                        events.append(("pip", args))
                        if args and args[0] == "wheel":
                            wheel_dir = Path(args[args.index("--wheel-dir") + 1])
                            (wheel_dir / "akane_lyrics_syncedlyrics-0.1.3-py3-none-any.whl").write_bytes(b"fixture")
                    def run(args, **kwargs):
                        events.append(("process", args))
                    with patch.object(installer, "_pip", side_effect=pip), \
                         patch.object(installer.subprocess, "run", side_effect=run), \
                         patch.object(installer, "validate_wheelhouse"), \
                         patch.object(installer, "public_wheelhouse", return_value=nullcontext(ROOT / "package_wheels")):
                        installer.install(profile=profile,
                            wheelhouse=ROOT / "package_wheels" if supply == "offline" else None,
                            index_url="https://example.invalid/simple" if supply == "index" else "")
                    commands = [args for kind, args in events if kind == "pip"]
                    wheel_build = next(args for args in commands if args and args[0] == "wheel")
                    self.assertIn("--no-deps", wheel_build)
                    self.assertIn("--no-build-isolation", wheel_build)
                    self.assertIn(str(ROOT / "plugins/akane_lyrics_syncedlyrics"), wheel_build)
                    local = next(args for args in commands if str(ROOT) in args)
                    lyrics_wheel_arg = next(arg for arg in local if arg.endswith(".whl"))
                    self.assertIn("akane_lyrics_syncedlyrics-", lyrics_wheel_arg)
                    self.assertNotIn("--no-deps", local)
                    self.assertIn("--no-build-isolation", local)
                    reinstall = next(args for args in commands if "--force-reinstall" in args and lyrics_wheel_arg in args)
                    self.assertIn("--no-deps", reinstall)
                    self.assertIn("--no-index", reinstall)
                    if supply == "index":
                        self.assertIn("--index-url", local)
                    else:
                        self.assertIn("--find-links", local)
                        self.assertEqual("--no-index" in local, supply == "offline")
                    self.assertLess(commands.index(wheel_build), commands.index(local))
                    self.assertLess(commands.index(local), commands.index(reinstall))
                    self.assertLess(commands.index(reinstall), commands.index(("check",)))
                    self.assertEqual(events[-1][0], "process")
                    self.assertTrue(events[-1][1][1].endswith("check_packaged_dependencies.py"))

    def test_missing_supply_fails_without_claiming_success_or_running_checks(self):
        def pip(*args):
            if args and args[0] == "wheel":
                wheel_dir = Path(args[args.index("--wheel-dir") + 1])
                (wheel_dir / "akane_lyrics_syncedlyrics-0.1.3-py3-none-any.whl").write_bytes(b"fixture")
                return
            if str(ROOT) in args:
                raise subprocess.CalledProcessError(1, "pip")
        with patch.object(installer, "_pip", side_effect=pip), patch.object(installer.subprocess, "run") as run:
            with self.assertRaises(subprocess.CalledProcessError):
                installer.install(profile="backend", index_url="https://example.invalid/simple")
        run.assert_not_called()

    def test_real_offline_resolver_repairs_and_repeats_in_clean_environments(self):
        # No system-site-packages: source imports or host dist-info cannot hide a
        # missing SDK. Reuse actual cached wheels, never fetch from the network.
        supplies = [ROOT / "work/dependency-supply-wheelhouse", ROOT / "package_wheels"]
        if not any(list(p.glob("syncedlyrics-*.whl")) for p in supplies):
            self.skipTest("requires preprovisioned syncedlyrics dependency wheels")
        with tempfile.TemporaryDirectory(prefix="akane-lyrics-dependencies-") as temporary:
            root = Path(temporary)
            checkout = root / "checkout"
            checkout.mkdir()
            for name in ("pyproject.toml",):
                shutil.copy2(ROOT / name, checkout / name)
            for name in ("akane_plugin", "plugins/akane_lyrics_syncedlyrics"):
                shutil.copytree(ROOT / name, checkout / name,
                    ignore=shutil.ignore_patterns("build", "*.egg-info", "__pycache__"))
            options = ["--no-index"]
            for supply in supplies:
                options += ["--find-links", str(supply)]
            environment = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
                               PIP_CONFIG_FILE=os.devnull)
            def execute(python, *args, success=True):
                result = subprocess.run([str(python), *args], cwd=ROOT, env=environment,
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                if success:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result
            for profile in ("backend", "full"):
                with self.subTest(profile=profile):
                    venv = root / profile
                    execute(sys.executable, "-m", "venv", str(venv))
                    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                    execute(python, "-m", "pip", "install", *options, "setuptools>=77", "wheel>=0.41")
                    # Start with exactly the former broken installation: the
                    # provider installed, but its SDK/query dependencies absent.
                    execute(python, "-m", "pip", "install", "--no-deps", "--no-build-isolation",
                            str(checkout / "plugins/akane_lyrics_syncedlyrics"))
                    broken = execute(python, "-m", "pip", "check", success=False)
                    self.assertNotEqual(broken.returncode, 0)
                    self.assertIn("akane-plugin", broken.stdout + broken.stderr)
                    requirements = root / (profile + ".txt")
                    # Only the affected closure is exercised here, not full host
                    # installation. Profile/source/order are covered above.
                    requirements.write_text("capcore==0.1.3\nsetuptools>=77\nwheel>=0.41\n", encoding="utf-8")
                    code = ("from pathlib import Path; import scripts.install_dependencies as m; "
                            f"m.ROOT=Path({str(checkout)!r}); "
                            f"m._install_runtime(Path({str(requirements)!r}), *{options!r})")
                    for _ in range(2):
                        execute(python, "-c", code)
                        execute(python, "-m", "pip", "check")
                    receipt = execute(python, "-c", "import importlib.metadata as m; "
                        "from companion_v01.distribution_artifacts import audit_distribution_artifact; "
                        "d=m.distribution('akane-lyrics-syncedlyrics'); audit=audit_distribution_artifact(d); "
                        "assert audit.ok, audit; "
                        "print([(n,m.version(n)) for n in ('akane-plugin','syncedlyrics','akane-lyrics-syncedlyrics')])")
                    self.assertIn("akane-plugin", receipt.stdout)
                    print("LYRICS_DEPENDENCY_CLOSURE", profile, receipt.stdout.strip())


if __name__ == "__main__":
    unittest.main()
