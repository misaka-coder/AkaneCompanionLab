# Changelog

All notable public changes will be documented here.

The project uses Semantic Versioning where practical. Pre-release versions may
change APIs and local data formats without migration guarantees.

## Windows public alpha update — 2026-11-30

- **Her Desk:** browse the chronological memory journal, attach a memory with `@`, or preload a skill with `/`. Character and work sessions can use different context windows.
- **Collaboration rooms:** give persistent assistants a shared conversation. Public posts, mentions, quoted replies and private messages have distinct delivery rules.
- **Long-running work:** the workbench shows when visible model output pauses and preserves partial output on failure. Failed command cards can point back to the original run instead of asking users to repeat it.
- **Local project previews:** the managed browser can open a registered project's static HTML without a dev server and test a bounded key hold with a second key tap. Projects that need a backend still require that service.
- **Upgrading:** back up user data before migrating from the October snapshot. Keep personal character packs, credentials and databases outside the application folder. Optional QQ, speech and image-generation services are not required for a basic desktop setup.

## [0.1.0-alpha.1] - Unreleased

### Added

- Initial public learning and research preview.
- FastAPI companion backend.
- Windows-first Tauri desktop-pet prototype.
- Character workshop and creator-kit tooling.
- Optional QQ/NapCat, voice, visual context, retrieval, and local capability
  integrations.
- Public release exporter that omits private history and unverified media.

### Known Limitations

- The project is not plug-and-play and may require manual or AI-assisted setup.
- Desktop-pet support is primarily tested on Windows.
- Several integrations require separately installed tools or services.
- Public exports use placeholder art until redistributable assets are supplied.
- Some features remain partial, deferred, or experimental.
