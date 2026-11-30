# Open-Source Readiness V1

Updated: 2026-06-15

Reviewed: 2026-11-08 (source and documentation only). This is a release-checklist reference, not a record that an installer, clean-account migration or public release has passed acceptance. Current startup and platform behavior follows the [project README](../README.md) and [desktop map](../desktop_pet_next/README.md).

This document separates what is ready for a source Alpha from what still blocks
a normal end-user desktop release.

## Release Position

AkaneCompanionLab targets a history-free, audited source Alpha, subject to the
export and acceptance gates below; the presence of source tooling is not release approval.
It must not yet be described as a cross-platform desktop application or a
portable Windows installer.

The source Alpha export is a sanitization gate, not a product-completeness gate.
Before a public announcement, use `docs/productization_release_gate_v1.md` to
decide which already-built capabilities can be advertised as productized
features and which must remain Alpha or experimental.

## Current Support

| Surface | Status | Boundary |
| --- | --- | --- |
| Windows source bootstrap | Source entry available | Supports Auto/Desktop/Backend; prepares `.venv` and the selected dependency profile, then launches the requested runtime |
| Backend-served Web chat / preview | Retired | Not a desktop fallback; browser automation and development previews are separate tools |
| Windows Tauri desktop | Source-build Alpha | Requires a build made inside the current checkout |
| QQ adapter | Optional Alpha | Requires an external NapCat/OneBot deployment |
| Linux/macOS backend | Manual/best effort | No first-class bootstrap or CI matrix yet |
| Linux/macOS desktop | Unsupported | No release promise |

## Source Entry and Configuration Baseline

- One public Windows entry: `启动_Akane.bat`.
- ASCII entry for terminals and automation: `start_akane.bat`.
- Repeatable bootstrap: `scripts/bootstrap_akane_windows.ps1`.
- First-run `.venv`, dependency, and advanced `.env` preparation.
- Visible model configuration in the Tauri control center.
- Provider presets, model discovery, connection test, redacted reads, and
  runtime reload without a second launch.
- Desktop and backend startup modes are explicit; the retired Web client is not a fallback.
- Public export and audit tooling exists; run it on the actual candidate before release.
- README platform matrix and honest local-model boundary.

## P0 Blockers Before A Desktop Installer

### 1. Shared per-user character data root

The shared path contract is implemented. Python and Tauri now default to
`%LOCALAPPDATA%\Akane\` on Windows, honor `AKANE_DATA_ROOT`, and use the same
`characters`, `users_data`, `state`, and `logs` subdirectories. The Windows
launcher copies only missing legacy files and never deletes or overwrites user
data. Tauri also embeds the new-character JSON template instead of reading it
from the source checkout.

This is the local-default baseline, not a universal path for every Bot. The
public launcher resolves an active profile and instance data root; each Bot's
runtime layout owns its private configuration. Confirm the selected target via
the [runtime update guide](source_to_runtime_update_v1.md), not a hard-coded
`users_data/_local` path or a process name.

Remaining release work:

- package at least one redistributable starter character or first-run import
  flow with the installer;
- exercise migration and uninstall/data-preservation behavior on a clean
  Windows account;
- keep `_local` memory private and excluded from character-pack export.

### 2. Backend distribution boundary

The desktop app currently expects a separately running Python backend.

Choose and document one supported release shape:

- installer bundles a managed Python/backend runtime; or
- installer requires a separately installed backend and diagnoses it clearly.

Do not ship an exe that silently depends on a source checkout.

### 3. Dependency profiles

Dependency profiles now exist: `requirements-backend.txt` includes the pinned
internal packages and `requirements-backend-runtime.txt` for the CPU-only text
chat/MemCore backend; `requirements.txt` and `requirements-runtime.txt` select
the full profile. The Windows bootstrap chooses backend requirements in
Backend mode and full requirements otherwise. The old host Chroma index has
retired; current memory belongs to MemCore. Optional capability and clean
environment behavior still needs validation against the actual release artifact.

Akane pins versioned
package releases in `requirements-packages.txt`; the bootstrap selects an
explicit wheelhouse or package index, a valid default cache, or checksum-verified
official release packages. Source-selection failures and missing-manifest branches
must retain their real result; an invalid default cache is not an explicitly
selected source. The source-blind
cross-package smoke remains a release verification entry, not proof that the
current candidate has been installed successfully on a clean machine.

Release checks to retain:

- make optional capabilities import-safe when their package is absent;
- verify the existing backend-only profile in a clean environment;
- keep document/media/vector/local-ML extras explicit;
- keep the release wheelhouse/index populated with every exact internal version
  pinned by `requirements-packages.txt`;
- keep `scripts/verify_extracted_package_independence.py` green in release CI;
- test core-only startup in CI.

## P1 After Installer Blockers

- Add Linux backend CI and a shell bootstrap.
- Add a clean-machine Windows installer smoke test.
- Add signed checksums and release notes for generated artifacts.
- Add update/uninstall and data-preservation behavior.
- Measure cold start, dependency installation time, and first successful reply.

## Release Acceptance

A public source Alpha is acceptable when:

- `scripts/export_public_alpha.ps1` and the audit pass;
- the Windows bootstrap check passes in the exported snapshot;
- no private history, keys, databases, logs, research corpora, or unlicensed
  media are present;
- README calls the desktop path Windows-first and source-build;
- unsupported features return structured unavailable states.

Code and media have separate licensing boundaries: [LICENSE](../LICENSE) covers
source code within the contributors' rights to license; [ASSETS_LICENSE.md](../ASSETS_LICENSE.md)
records asset-specific terms, including bundled-use-only starter portraits,
scenes and UI art. Source Apache-2.0 licensing does not relicense those assets.
Each exported candidate needs its own asset/license audit; this source review is
not legal clearance or a successful public export.

Run the [current source Alpha smoke](public_alpha_smoke_test_v1.md) on that
candidate in an authorized clean test environment. Auto remains Desktop and
reports missing prerequisites; Backend is explicit and is not a Web/chat UI
fallback. Candidate export, audit, dependencies, UI, model persistence and a real
reply are separate checks, not implied by this checklist or by static tests.

A Windows installer is acceptable only after the shared data-root and backend
distribution blockers above are resolved.
