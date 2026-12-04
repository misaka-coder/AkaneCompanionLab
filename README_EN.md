# AkaneCompanionLab

[中文](README.md) | English

> **Windows Alpha / Learning and research preview**
>
> Windows users: see [Quick Start](#windows-quick-start) and follow the steps for a release archive or a source checkout. This is an active alpha, not a production recommendation. There is no native desktop release for Linux or macOS.

**AkaneCompanionLab** is a local-first **AI desktop companion and long-horizon working agent system**: a Python / FastAPI backend powering a decoupled memory kernel and unified capability fabric, paired with a Windows-first Tauri 2 / Rust / Vue 3 / PixiJS desktop client featuring a transparent floating pet, **"Her Desk" (她的书桌)** workbench, the **"Moment Cottage" (片刻小屋)** immersive room, a Character Workshop, and optional QQ integration.

Rather than being another Q&A chatbot wrapper, it brings **warm everyday companionship** and **capable long-horizon agents** into the same local desktop space. Every feature described below is backed by working code in this repository.

<!-- Insert demo video or real screenshots here once ready -->

## What Makes It Different

**Unified Desktop Pet & "Her Desk" Workbench — every reply is a live performance.**
The transparent desktop pet and the role conversation in "Her Desk" share the exact same turn protocol and event stream. Whether you send a message from the floating pet input or the workbench, expressions, segmented speech bubbles, dual-text speech output (e.g. Chinese display text + Japanese TTS audio), and reasoning/execution traces stay synchronized in real time. "Her Desk" supports custom wallpapers (day/night dual slots persisted locally) and four frosted light/dark color themes.

**"Her Corner" Music Canvas & "Her Memory" Time Journal.**
- **Her Corner**: Reads live Windows SMTC media playback state (track metadata, cover art, timeline) natively in Rust, paired with synced lyrics plugins, a collapsible co-listening whisper capsule, and desktop pet docking.
- **Her Memory**: Fast read-only browsing of MemCore episodic journals and long-term semantic memories, with real mood-tag filtering, keyword search, and one-click memory bookmarking back into chat.

**Unified Timeline Memory that genuinely remembers "what happened."**
Conversations, group chats, structured events, tool calls/results, and final replies all flow into MemCore Unified Timeline V2 with stable `turn_id` and per-call `correlation_id` pairing. Recent transcripts settle into episodic summaries and long-term semantic memories without breaking tool branches, while provider-native projection restores authentic turn history. See the [memory integration map](companion_v01/memcore_integration/README.md).

**Long-Horizon Multi-Agent Collaboration & Prefix-Cache-Friendly UX.**
Alongside the main character, "Her Desk" supports persistent per-project working assistants and delegated subagents, cross-compaction `Goals`, task-level wall-clock timing, and end-of-run modified file summaries with inline diffs. In the composer, **`/` skill preloading** and **`@` memory bookmarks** inject selected context after the current user turn without invalidating static system prompts or history KV-cache prefixes.

**Three-Layer Extensibility (Plugin / Skill / MCP) & Script Orchestration.**
- **Tiered Tool Exposure & V8 Orchestration**: Tools are exposed in `resident`, `on_demand`, and `catalog_only` tiers to keep context lean; calls run with strict schema validation, parallel execution, background jobs, explicit approvals where configured, and an embedded V8 worker (`capability_exec`) for in-script chaining and filtering.
- **Out-of-Process Plugins (`akane_plugin` SDK)**: Isolated plugin runtimes with distribution artifact source auditing (synced lyrics, document writer, image generation, gomoku, etc.).
- **Skills On-Demand & Hot Reload**: Ambient prompts list only concise skill metadata; full `SKILL.md` guides and scripts load on demand, and the owner can have the assistant draft, validate, and atomically hot-publish new skills without restarting. See [`docs/akane_skills_hot_reload_v1.md`](docs/akane_skills_hot_reload_v1.md).
- **MCP Support**: Connect, discover, and manage standard Model Context Protocol servers.

**Your Character, Grounded in Real Assets.**
Expressions, outfits, scenes, and BGM are driven by an authoritative runtime manifest—outputs are normalized to real files so the model never hallucinates missing expressions. Use the Character Workshop to create, calibrate, import, and switch characters, each with isolated memory. Akane (`akane_v1`) ships as the default demo character.

**Immersive Room ("片刻小屋"), Controlled Computer Use, and Multi-Channel Core.**
- **Immersive Room & Stories**: Expand into a full scene window with day/night lighting and multi-act Markdown stories (see [`docs/story_markdown_guide.md`](docs/story_markdown_guide.md)).
- **Computer Use & Browser Synergy**: Native Windows device observation and control under explicit switches, control leases, and foreground handoff, plus managed Playwright and controlled personal Chrome adapters.
- **One Backend, Multiple Front-Ends**: Desktop pet, "Her Desk", and optional QQ (OneBot / NapCat) share the same turn engine and memory core while adapting presentation per channel.

## Current Status

| Component | Status | Notes |
| --- | --- | --- |
| FastAPI Backend & MemCore | Usable for local learning / research | Local SQLite storage, unified timeline, auto-compaction, retrieval |
| Tauri Desktop Pet & "Her Desk" | Alpha (Windows / WebView2) | Synced pet/workbench role chat, multi-agent, themes, `/` skills, `@` memories |
| Her Corner (Music) & Her Memory | Alpha (Windows / WebView2) | Windows SMTC + synced lyrics, fast memory journal & mood filters |
| Immersive Scene & Stories ("片刻小屋") | Alpha | PixiJS room, day/night transitions, Markdown story player |
| Computer Use & Browser Synergy | Alpha | Windows native controlled device, managed browser & personal Chrome bridge |
| Character Workshop | Alpha | Create, calibrate, import, and switch custom character packs |
| Plugins (SDK) / Skills / MCP | Alpha | Isolated plugin runtime with artifact auditing, hot-reload skills, MCP |
| QQ / NapCat Channel | Ready to set up in new Windows portable installs | Enter the bot's QQ number in Her Desk → Settings → Messages, then sign in with an existing local NapCat installation. No `.env` edit needed. The initial `v2026.11.30-alpha.1` binary predates this wizard. |
| TTS / ASR / Vision / Image Gen | Optional | Supports Edge-TTS, GPT-SoVITS, Irodori, ComfyUI, and compatible endpoints |
| Windows One-Click Bootstrap | Ready | Auto-creates `.venv`, installs dependencies, opens first-run model setup |
| Windows x64 distribution | See the Assets on [GitHub Releases](https://github.com/misaka-coder/AkaneCompanionLab/releases) | The desktop archive and the source archive are separate downloads; no native Linux/macOS desktop installer |

Unimplemented or unavailable capabilities return explicit error statuses rather than faking success. Detailed desktop status is tracked in [`desktop_pet_next/README.md`](desktop_pet_next/README.md).

## Architecture Overview

```mermaid
flowchart LR
    subgraph Desktop["Tauri 2 Desktop Client (desktop_pet_next)"]
        Pet["Transparent Pet & Moment Cottage (PixiJS)"]
        Desk["Her Desk Workbench (Vue 3: Chat / Agents / Music / Memory / Settings)"]
        Device["Headless Device Executor (SMTC / Desktop Control)"]
    end

    QQ["Optional QQ / NapCat (OneBot)"] --> API["FastAPI Local Backend (companion_v01)"]
    Pet <--> API
    Desk <--> API
    Device <--> API

    API --> Memory["MemCore / SQLite Unified Timeline"]
    API --> LLM["Configurable LLM APIs (OpenAI / Gemini / DeepSeek / Anthropic / Ollama)"]
    API --> Caps["Capability Fabric (CapCore / V8 Orchestration / Plugins / Skills / MCP / Browser)"]
    API --> Media["Optional Services (TTS / ASR / Vision / ComfyUI)"]
    Creator["Character Workshop"] --> Packs["Local Character Packs (CharPack)"]
    Packs --> Desktop
    Packs --> API
```

Repository layout:

- `companion_v01/`: FastAPI backend and core runtime modules (see [backend map](companion_v01/README.md))
- `akane_plugin/`: Public plugin SDK and subprocess contract (see [`akane_plugin/README.md`](akane_plugin/README.md))
- `services/`: Shared LLM / TTS service clients
- `web/assets/`: Shared artwork for manifests, shop, and scenes (not a Web chat client)
- `desktop_pet_next/`: Mainline Tauri 2 / WebView2 desktop pet and "Her Desk" workbench (see [`desktop_pet_next/README.md`](desktop_pet_next/README.md))
- `desktop_pet_creator_kit/`: Default character pack and creation tools
- `skills/`, `plugins/`: Built-in skills and bundled plugin sources
- `tests/`: Python regression and contract test suite
- `docs/` / `documents/`: Architecture maps, design specs, and guides
- `scripts/` / `maintenance/`: Launchers, dependency installers, hot-replace, build, and verification scripts
- `local_research/`: Local private research materials (Git-ignored)

See [`docs/repository_layout.md`](docs/repository_layout.md), [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md), and [`docs/PROJECT_MAP.md`](docs/PROJECT_MAP.md) for contributor navigation.

## Windows Quick Start

**Just want to run the app?** Open [GitHub Releases](https://github.com/misaka-coder/AkaneCompanionLab/releases) and expand **Assets**. If the chosen release includes `AkaneCompanionLab-…-windows-x64.zip`, download that file, not GitHub's automatic **Source code (zip)**. Extract the entire archive to a writable folder and double-click `启动_Akane.bat`. The Windows archive uses its own Python runtime and prebuilt desktop app; no Python, Node.js or Rust installation is required. The desktop window still needs Microsoft Edge WebView2 Runtime, and a cloud model needs your own provider credentials. For older releases without a Windows asset, follow the source instructions below.

**From a source checkout:**

1. Install Python 3.11 or newer (check `Add Python to PATH` during installation).
2. Double-click `启动_Akane.bat`.
3. First launch creates `.venv`, installs Python dependencies, and generates `.env` for advanced options.
4. If no LLM is configured yet, the app opens **"Her Desk" Settings → Model** automatically. Pick a provider, detect models, test the API, and save.

After initial setup, double-click `启动_Akane.bat` for daily use. To open the immersive room and story theater, double-click `启动_片刻小屋.bat`.

Visual configuration supports OpenAI, DeepSeek, Google Gemini, Anthropic, Ollama, and other OpenAI-compatible endpoints. API keys are saved only to `%LOCALAPPDATA%\Akane\users_data\_local\model_service.json` (Git-ignored); read endpoints return `hasApiKey` only. All user data, character packs, memories, and logs live under `%LOCALAPPDATA%\Akane\` (override via `AKANE_DATA_ROOT`).

Explicit launcher modes and lifecycle controls:

```powershell
.\start_akane.bat -Mode Backend   # Backend only, no desktop window
.\start_akane.bat -Mode Desktop   # Desktop pet + workbench
.\start_akane.bat -Action Status  # Read-only status of backend, device, and UI
.\start_akane.bat -Action Doctor  # Read-only instance and marker check
.\start_akane.bat -Action Stop    # Stop processes owned by this instance only
.\start_akane.bat -Action Restart # Gracefully drain writers and restart
```

Before restarting a running backend, the launcher waits for active queues and memory writers to drain instead of force-killing them. To force restart after closing Akane windows (unflushed writes may be lost), pass `.\start_akane.bat -ForceRestart`.

### What Happens on First Launch

| Stage | What you see | Rough duration |
| --- | --- | --- |
| Python Environment | `Creating .venv with Python …` / `Installing Python dependencies…` | 3–8 min (network dependent) |
| Desktop Dependencies | `desktop_pet_next/node_modules not found. Running npm install...` | 1–3 min |
| Tauri Desktop Build | `[首次构建提示]`, then cargo compilation entries | 5–15 min (first build only) |
| Backend Readiness | `Starting backend with: …` / `Backend log: …` | seconds |
| Device Executor | `Desktop device executor PID: …` / `is online …` | seconds |
| Desktop UI Readiness | `Starting Akane Next for instance …` / `Desktop UI is ready …` | seconds |
| Model Configuration | "Her Desk" Settings model page opens automatically | active immediately on save |

## Platform and Client Boundaries

| Surface | Windows | Linux | macOS |
| --- | --- | --- | --- |
| FastAPI Backend | Primary validation | Source-runnable (manual setup) | Source-runnable (manual setup) |
| Tauri Desktop Pet / Her Desk / Workshop | Alpha, Windows-first | Not guaranteed | Not guaranteed |
| QQ / NapCat | Optional | Depends on external NapCat | Depends on external NapCat |
| Windows SMTC / Window Control | Supported / structured degradation | Unsupported | Unsupported |

"Multi-front-end" means the Windows desktop client and QQ share the same backend protocol; it does not promise equal native desktop maturity on Linux/macOS. The legacy Electron client and backend-served Web chat/preview pages have been retired (see [desktop map](desktop_pet_next/README.md)).

The project does not bundle local LLMs; cloud APIs have the lowest hardware requirement, while local models work through Ollama or compatible endpoints. See [`docs/open_source_readiness_v1.md`](docs/open_source_readiness_v1.md) and [`docs/productization_release_gate_v1.md`](docs/productization_release_gate_v1.md) (the gate's status table is a 2026-06-16 snapshot; use current owner maps for live status).

## Minimal Backend Setup & Independent Packages

Python 3.11 is recommended. The minimal backend does not require Rust, Node.js, QQ, CUDA, or local embedding models.

Core Akane libraries (`memcore-kernel`, `capcore` packages, `charpack-core`, `promptpack-core`, `voicecore`, `channelcore-onebot`) are installed as versioned wheels pinned in `requirements-packages.txt`, independent of local maintainer source trees. By default, the installer downloads and SHA-256-verifies [official package artifacts and matching sources](deploy/public-package-supply.json), while also supporting local `package_wheels/`, `-PackageWheelhouse`, or a custom package index. See [backend installation](docs/backend_installation_v1.md) and the [Linux capability matrix](docs/linux_backend_capabilities_v1.md).

### Windows Manual PowerShell Setup

```powershell
python -m venv .venv
.\scripts\bootstrap_akane_windows.ps1 -PrepareOnly -Mode Backend
Copy-Item .env.example .env
.\.venv\Scripts\python.exe launch_akane_memory_v01.py
```

Default backend URL: `http://127.0.0.1:9999`.

### Linux / macOS Backend

```bash
python3.11 -m venv .venv
./.venv/bin/python scripts/install_dependencies.py --profile backend
cp .env.backend.example .env
# Configure your model API in .env before starting:
./.venv/bin/python launch_akane_memory_v01.py
```

The `backend` profile skips document/media utilities, Playwright, and local ML packages; use `--profile full` for optional host capabilities.

## Testing & Verification

Install maintainer test dependencies into `.venv` first (`python -m pip install -r requirements-dev.txt`), then use `scripts/verify_akane.ps1`:

```powershell
.\scripts\verify_akane.ps1 -Tier Quick       # Fast isolated regression (offline)
.\scripts\verify_akane.ps1 -Tier Full        # Full Windows CI tier (Python, desktop build/smoke, Tauri, export audit)
.\scripts\verify_akane.ps1 -Tier Acceptance  # Full + live dual-instance lifecycle checks
```

## Public Release & Asset Sanitization

Never publish a private development repository directly with its raw Git history. Generate a sanitized, history-free public snapshot via:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\export_public_alpha.ps1
```

The default `akane_v1` character art ships as redistributable demo assets; other media slots use neutral placeholder PNGs. See `ASSETS_LICENSE.md`, `THIRD_PARTY_NOTICES.md`, `PUBLIC_RELEASE.md`, and `docs/productization_release_gate_v1.md`.

## 🌟 Making It More Fun Together (A Note from the Author)

To be completely honest, I’m not a senior tech lead or a veteran engineer—just an ordinary college student who loves anime and virtual companions. This project was born purely out of a passion to create an AI companion that truly feels like part of everyday life, built step-by-step alongside AI coding assistants through countless nights of experimentation.

Under the hood, I've done my best to engineer it with absolute care—ensuring memories don't get mixed up, tool calls execute reliably, and conversations preserve causal continuity. The underlying foundation is now running steadily.

However, **modern frontend design, complex visual animations, and UI art are genuinely not my strong suit.** Looking at the desktop pet in the corner of my screen and the desk we've been building, I still find myself dreaming up playful ideas:
- More expressive interactions and fluid movement feedback;
- Turning the "Moment Cottage" and desktop corners into richer spaces with mini-games we can play together;
- Aesthetic lighting shifts, desktop widgets, and heartwarming interactive story scripts...

Bringing all these creative ideas to life with my own limited bandwidth is a daunting task. That’s why I’m opening this project to the world—**I believe there are many creators in the open-source community who share the same love for virtual companions.**

**Whether you are:**
- 🎨 **A Frontend / Motion Enthusiast**: Familiar with Vue, Tauri, PixiJS, or CSS animations, eager to elevate the visual experience and interactions;
- ⚙️ **A Python / Backend & Plugin Developer**: Akane features a native plugin SDK, Skill hot-reload, and MCP protocols—you can write custom tools, integrate external APIs, or bridge new models and devices;
- 🎮 **A Storyteller**: Who loves crafting branching dialogue and interactive companion narratives using our Markdown format;
- 🖼️ **An Artist / Creator**: Interested in designing original character packs, expressive emotes, or cozy backgrounds;
- 💡 **An Idea Generator or Player**: Anyone who thinks, *"Wouldn't it be awesome if she could do this?"*

If you share the dream of having a living, soulful desktop companion, **you are warmly invited!** Opening an issue to brainstorm, writing a fun plugin, polishing a UI element, or contributing new features—everything is deeply appreciated. Let’s build something wonderful and heartwarming together!

## Optional: Audio Separation Environment

`separate_audio_stems` (voice/accompaniment separation) and `clean_voice_track` (AI voice purification) are optional tools requiring `ffmpeg` + `torch` + `demucs` + `deepfilternet`. For NVIDIA GPU acceleration, install CUDA-enabled PyTorch (<https://pytorch.org/get-started/locally/>):

```powershell
python -m pip uninstall -y torch torchvision torchaudio
python -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
python -m pip install -U demucs
```

Verify GPU availability via `torch.cuda.is_available()`.

## License

Source code, scripts, tests, and original technical documentation that the project has the right to license are available under the **Apache License 2.0**.

Artwork, character designs, scenes, audio, Live2D models, trademarks, and user-provided character packs are not automatically covered under Apache-2.0. Refer to `LICENSE`, `NOTICE`, `ASSETS_LICENSE.md`, and `THIRD_PARTY_NOTICES.md`.
