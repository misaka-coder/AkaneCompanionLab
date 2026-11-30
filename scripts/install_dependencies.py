"""Install an explicit backend/full profile using verified official artifacts."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.package_supply import exact_pins, public_wheelhouse, validate_wheelhouse

ROOT = Path(__file__).resolve().parents[1]


def _pip(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "pip", "--disable-pip-version-check", *args], check=True)


def _build_bundled_lyrics_wheel(wheel_dir: Path) -> Path:
    _pip("wheel", "--no-deps", "--no-build-isolation", "--wheel-dir", str(wheel_dir),
         str(ROOT / "plugins" / "akane_lyrics_syncedlyrics"))
    wheels = tuple(sorted(wheel_dir.glob("akane_lyrics_syncedlyrics-*.whl")))
    if len(wheels) != 1:
        raise RuntimeError("bundled_lyrics_wheel_missing")
    return wheels[0]


def _install_runtime(requirements: Path, *source_options: str) -> None:
    _pip("install", *source_options, "-r", str(requirements))
    # Build the bundled lyrics plugin into a local wheel so pip records an archive
    # direct_url.json instead of dir_info (which host distribution auditing forbids),
    # then resolve both local artifacts together with full third-party dependencies.
    with tempfile.TemporaryDirectory(prefix="akane-bundled-lyrics-") as temporary:
        lyrics_wheel = _build_bundled_lyrics_wheel(Path(temporary))
        _pip("install", "--no-build-isolation", *source_options,
             str(ROOT), str(lyrics_wheel))
        # Replace any pre-existing same-version source-directory install cleanly offline
        # without re-installing third-party packages.
        _pip("install", "--no-deps", "--no-index", "--force-reinstall", str(lyrics_wheel))


def install(*, profile: str, wheelhouse: Path | None = None, index_url: str = "") -> None:
    if profile not in {"backend", "full"}:
        raise ValueError("dependency_profile_invalid")
    pins_file = ROOT / "requirements-packages.txt"
    requirements = ROOT / ("requirements-backend.txt" if profile == "backend" else "requirements.txt")
    if index_url and wheelhouse:
        raise ValueError("dependency_supply_sources_conflict")
    if index_url:
        _pip("install", "--force-reinstall", "--no-deps", "--index-url", index_url, "-r", str(pins_file))
        _install_runtime(requirements, "--index-url", index_url)
    else:
        if wheelhouse:
            wheelhouse = wheelhouse.resolve()
            validate_wheelhouse(wheelhouse, exact_pins(pins_file), offline_profile=profile)
            source = nullcontext(wheelhouse)
        else:
            source = public_wheelhouse(ROOT)
        with source as verified:
            _pip("install", "--force-reinstall", "--no-deps", "--no-index", "--find-links", str(verified),
                 "-r", str(pins_file))
            # A supplied complete wheelhouse is entirely offline. The official
            # internal-only bundle uses PyPI for ordinary third-party packages.
            options = ["--no-index"] if wheelhouse else []
            _install_runtime(requirements, *options, "--find-links", str(verified))
    _pip("check")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "check_packaged_dependencies.py")], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("backend", "full"), default="backend")
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--index-url", default="")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        print("AKANE_DEPENDENCIES_FAILED:python_3_11_required", file=sys.stderr)
        return 1
    try:
        supplied = args.wheelhouse or (Path(os.environ["AKANE_PACKAGE_WHEELHOUSE"])
                                      if os.environ.get("AKANE_PACKAGE_WHEELHOUSE") else None)
        install(profile=args.profile, wheelhouse=supplied,
                index_url=args.index_url or os.environ.get("AKANE_PACKAGE_INDEX_URL", ""))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        # Do not print configured URLs: custom package indexes may carry secrets.
        reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        print(f"AKANE_DEPENDENCIES_FAILED:{reason}", file=sys.stderr)
        if reason == "package_supply_public_lock_version_mismatch":
            print("The published package bundle does not match requirements-packages.txt. "
                  "Refresh the complete package_wheels bundle or select a matching bundle with "
                  "AKANE_PACKAGE_WHEELHOUSE / --wheelhouse.", file=sys.stderr)
        return 1
    print(f"AKANE_DEPENDENCIES_OK:profile={args.profile}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
