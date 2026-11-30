"""Install the bundled default provider locally, without a runtime source import.

Called by dependency setup and the Windows launcher. It builds only the checked-in
plugin wheel, performs no network request and does not alter plugin enablement.
Third-party query dependencies belong to the plugin and the full runtime supply.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "plugins" / "akane_lyrics_syncedlyrics"
DISTRIBUTION = "akane-lyrics-syncedlyrics"
PLUGIN_ID = "akane.lyrics.syncedlyrics"


def _has_valid_artifact_metadata(distribution: importlib.metadata.Distribution) -> bool:
    """Mirror host distribution auditing without importing companion_v01."""
    try:
        raw_direct_url = distribution.read_text("direct_url.json")
    except Exception:
        return False
    if not raw_direct_url:
        return True
    try:
        direct_url = json.loads(raw_direct_url)
    except (TypeError, json.JSONDecodeError):
        return False
    if not isinstance(direct_url, dict):
        return False
    url = direct_url.get("url")
    if not isinstance(url, str) or not url.strip():
        return False
    if "dir_info" in direct_url:
        return False
    return True


def installed_version() -> str:
    try:
        distribution = importlib.metadata.distribution(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return ""
    if not any(ep.group == "akane.plugins.v1" and ep.name == PLUGIN_ID for ep in distribution.entry_points):
        return ""
    if not _has_valid_artifact_metadata(distribution):
        return ""
    return distribution.version


def ensure_installed(*, check_only: bool = False) -> bool:
    expected = tomllib.loads((SOURCE / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if installed_version() == expected:
        return True
    if check_only:
        return False
    with tempfile.TemporaryDirectory(prefix="akane-bundled-lyrics-") as temporary:
        subprocess.run([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check",
                        "--no-deps", "--no-build-isolation", "--wheel-dir", temporary, str(SOURCE)], check=True)
        wheels = tuple(Path(temporary).glob("akane_lyrics_syncedlyrics-*.whl"))
        if len(wheels) != 1:
            raise RuntimeError("bundled_lyrics_wheel_missing")
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "--no-deps", "--no-index", "--force-reinstall", str(wheels[0])], check=True)
    importlib.invalidate_caches()
    if installed_version() != expected:
        raise RuntimeError("bundled_lyrics_install_unconfirmed")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Read only; missing/older provider returns 1.")
    args = parser.parse_args()
    return 0 if ensure_installed(check_only=args.check) else 1


if __name__ == "__main__":
    raise SystemExit(main())
