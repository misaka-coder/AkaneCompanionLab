from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUNNER = r'''
param([string]$Bootstrap, [string]$Root, [string]$Scenario)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$Mode = "Desktop"
$PackageWheelhouse = ""
$PackageIndexUrl = ""
$env:AKANE_PACKAGE_WHEELHOUSE = ""
$env:AKANE_PACKAGE_INDEX_URL = ""
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($Bootstrap, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw "bootstrap_parse_failed" }
$ast.FindAll({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -in @("Resolve-PackageInstallSource", "Assert-PackageWheelhouse", "Get-FileSha256")
}, $false) | ForEach-Object { Invoke-Expression $_.Extent.Text }
$script:warnings = @()
function Write-AkaneStep { param($Level, $Message) $script:warnings += "$Level`: $Message" }
if ($Scenario -eq "explicit") { $PackageWheelhouse = Join-Path $Root "package_wheels" }
if ($Scenario -eq "env-explicit") { $env:AKANE_PACKAGE_WHEELHOUSE = Join-Path $Root "package_wheels" }
if ($Scenario -eq "index") { $PackageIndexUrl = "https://example.invalid/simple" }
try {
    $source = Resolve-PackageInstallSource -Root $Root
    @{ source = $source; warnings = @($script:warnings); error = "" } | ConvertTo-Json -Depth 5 -Compress
} catch {
    @{ source = $null; warnings = @($script:warnings); error = $_.Exception.Message } | ConvertTo-Json -Depth 5 -Compress
}
'''


@unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 is unavailable")
class WindowsPackageSourceTests(unittest.TestCase):
    def resolve(self, *, scenario="default", closure=True, version="0.1.2", tampered=False,
                profile="full", manifest=True) -> dict:
        with tempfile.TemporaryDirectory(prefix="akane-package-source-") as temporary:
            folder = Path(temporary)
            (folder / "requirements-packages.txt").write_text("channelcore-onebot==0.1.2\n", encoding="utf-8")
            wheelhouse = folder / "package_wheels"
            wheelhouse.mkdir()
            artifact = f"channelcore_onebot-{version}-py3-none-any.whl"
            content = b"source-selection-fixture"
            (wheelhouse / artifact).write_bytes(content + (b"tampered" if tampered else b""))
            if manifest:
                (wheelhouse / "akane-package-wheelhouse.json").write_text(json.dumps({
                    "schema": "akane.package-wheelhouse.v1", "version": "0.1.0", "profile": profile,
                    "runtime_dependencies_downloaded": closure,
                    "internal_packages": [{"name": "channelcore-onebot", "version": version,
                                           "file": artifact, "sha256": hashlib.sha256(content).hexdigest()}],
                }), encoding="utf-8")
            runner = folder / "run.ps1"
            runner.write_text(RUNNER, encoding="utf-8")
            result = subprocess.run([
                shutil.which("pwsh"), "-NoLogo", "-NoProfile", "-File", str(runner),
                "-Bootstrap", str(ROOT / "scripts/bootstrap_akane_windows.ps1"),
                "-Root", str(folder), "-Scenario", scenario,
            ], capture_output=True, text=True, encoding="utf-8", timeout=15, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout.splitlines()[-1])

    def test_complete_current_bundle_remains_offline(self):
        report = self.resolve()
        self.assertEqual(report["source"]["Kind"], "wheelhouse")
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["error"], "")

    def test_ignored_old_or_incomplete_bundle_uses_official_supply(self):
        for kwargs in ({"closure": False}, {"version": "0.1.1"}, {"profile": "backend"}, {"tampered": True}):
            with self.subTest(kwargs=kwargs):
                report = self.resolve(**kwargs)
                self.assertEqual(report["source"]["Kind"], "public")
                self.assertEqual(len(report["warnings"]), 1)
                self.assertEqual(report["error"], "")

    def test_explicit_invalid_source_is_rejected(self):
        for scenario in ("explicit", "env-explicit"):
            with self.subTest(scenario=scenario):
                report = self.resolve(scenario=scenario, closure=False)
                self.assertIsNone(report["source"])
                self.assertIn("runtime_dependency_closure_missing", report["error"])
                self.assertEqual(report["warnings"], [])

    def test_configured_index_takes_precedence_over_ignored_bundle(self):
        report = self.resolve(scenario="index", closure=False)
        self.assertEqual(report["source"]["Kind"], "index")
        self.assertEqual(report["error"], "")
        self.assertEqual(report["warnings"], [])

    def test_source_clone_without_bundle_uses_official_supply(self):
        report = self.resolve(manifest=False)
        self.assertEqual(report["source"]["Kind"], "public")
        self.assertEqual(report["warnings"], [])

    def test_explicit_missing_manifest_does_not_switch_sources(self):
        report = self.resolve(scenario="explicit", manifest=False)
        self.assertIsNone(report["source"])
        self.assertEqual(report["warnings"], [])


if __name__ == "__main__":
    unittest.main()
