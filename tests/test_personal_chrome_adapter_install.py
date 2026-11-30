"""Exercise the explicit PowerShell cache installer without network or Chrome."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/install_personal_chrome_adapter.ps1"


@unittest.skipUnless(os.name == "nt" and shutil.which("pwsh"), "Windows PowerShell 7 required")
class PersonalChromeAdapterInstallTests(unittest.TestCase):
    def invoke_installer(self, *, mode="", explicit_cache=True):
        with tempfile.TemporaryDirectory(prefix="chrome-cache-fixture-") as temporary:
            root = Path(temporary)
            node_dir = root / "node"
            npm_dir = node_dir / "node_modules/npm/bin"
            npm_dir.mkdir(parents=True)
            (npm_dir / "npm-cli.js").write_text("fixture", encoding="utf-8")
            (npm_dir / "npx-cli.js").write_text("fixture", encoding="utf-8")
            stub = node_dir / "fixture-node.ps1"
            stub.write_text('''
$call = @($args | ForEach-Object { [string]$_ })
ConvertTo-Json -InputObject $call -Compress | Add-Content -LiteralPath $env:FIXTURE_CALL_LOG
$global:LASTEXITCODE = 0
if ($call[0].EndsWith('npm-cli.js')) {
    if ($env:FIXTURE_MODE -eq 'cache_failure') { $global:LASTEXITCODE = 7; return }
    Write-Output $env:FIXTURE_DEFAULT_CACHE
    return
}
if ($env:FIXTURE_MODE -eq 'install_failure' -and -not ($call -contains '--offline')) {
    $global:LASTEXITCODE = 8; return
}
if ($env:FIXTURE_MODE -eq 'offline_failure' -and ($call -contains '--offline')) {
    $global:LASTEXITCODE = 9; return
}
Write-Output 'fixture adapter'
''', encoding="utf-8")
            wrapper = root / "invoke.ps1"
            wrapper.write_text('''
$ErrorActionPreference = 'Stop'
function Get-Command {
    param([string]$Name, [string]$ErrorAction)
    if ($Name -eq 'node.exe') { return [PSCustomObject]@{ Source = $env:FIXTURE_NODE } }
    throw 'Unexpected command lookup'
}
if ($env:FIXTURE_EXPLICIT -eq '1') {
    & $env:FIXTURE_INSTALLER -CacheDirectory $env:FIXTURE_SELECTED_CACHE
} else {
    & $env:FIXTURE_INSTALLER
}
''', encoding="utf-8")
            log = root / "calls.jsonl"
            cache = root / "cache with spaces"
            env = {**os.environ, "FIXTURE_NODE": str(stub), "FIXTURE_CALL_LOG": str(log),
                   "FIXTURE_DEFAULT_CACHE": str(cache), "FIXTURE_SELECTED_CACHE": str(cache),
                   "FIXTURE_EXPLICIT": "1" if explicit_cache else "0", "FIXTURE_MODE": mode,
                   "FIXTURE_INSTALLER": str(SCRIPT)}
            result = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-File", str(wrapper)],
                                    env=env, capture_output=True, text=True, timeout=25)
            calls = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines()] if log.exists() else []
            return result, calls, str(cache)

    def test_explicit_cache_is_shared_by_install_and_offline_check(self):
        result, calls, cache = self.invoke_installer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call[call.index("--cache") + 1], cache)
            self.assertIn("chrome-devtools-mcp@1.9.0", call)
        self.assertNotIn("--offline", calls[0])
        self.assertIn("--offline", calls[1])
        self.assertIn("--help", calls[1])
        self.assertIn("does not connect to Chrome", result.stdout)

    def test_default_cache_comes_from_current_npm_configuration(self):
        result, calls, cache = self.invoke_installer(explicit_cache=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0][1:], ["config", "get", "cache"])
        self.assertEqual(calls[1][calls[1].index("--cache") + 1], cache)
        self.assertEqual(calls[2][calls[2].index("--cache") + 1], cache)

    def test_failed_install_does_not_run_verification_or_claim_readiness(self):
        result, calls, _ = self.invoke_installer(mode="install_failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("offline startup is ready", result.stdout)

    def test_failed_offline_check_does_not_claim_readiness(self):
        result, calls, _ = self.invoke_installer(mode="offline_failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("offline startup is ready", result.stdout)

    def test_failed_cache_discovery_stops_before_installing(self):
        result, calls, _ = self.invoke_installer(mode="cache_failure", explicit_cache=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("offline startup is ready", result.stdout)


if __name__ == "__main__":
    unittest.main()
