# Akane Companion Lab — Project Map

This document locates commonly used implementations by layer and subsystem.
Start with the [task-oriented development entry](DEVELOPMENT.md) for a bounded reading path,
then use this map for related files. Historical design documents describe context rather than current APIs.

The [backend map](../companion_v01/README.md) is the current module index and root-file guide.
For service/mixin binding read [engine_services](../companion_v01/engine_services/README.md);
for HTTP/WebSocket boundaries and per-file handoffs read [routes](../companion_v01/routes/README.md).

Role activities in the original conversation (2026-10-22): [activities](../companion_v01/activities/README.md)
owns account bindings, manual runs and scheduling; it reuses Jobs, the common Agent and MemCore experiences.

Desktop development entry audit: 2026-10-11. Backend materials responsibility audit: 2026-10-14.

Agent workbench entry (2026-10-19): `打开_Akane工作台.bat` or pet menu → independent native `workbench` window → `desktop_pet_next/workbench.html` → [src/workbench](../desktop_pet_next/src/workbench/README.md). Persistent sessions, shared Agent execution, durable tool observations and scoped resources use the [desktop contract](../companion_v01/channels/desktop/workbench/CONTRACT.md); acceptance and limits are in the [execution plan](archive/desktop_workbench_202610/desktop_agent_workbench_execution_plan_v1.md). This is separate from `workspace.html` materials and control center; `?demo=1` remains an explicit local example.

---

## Architecture Overview

```
┌──────────────────────────────────────────────────────────────────┐
│  Tauri Desktop Shell (desktop_pet_next)                          │
│  ┌─────────────┐  ┌────────────────┐  ┌──────────────────────┐  │
│  │ main.js      │  │ control-center-v2/    / data-sources.js       │  │
│  │ → src/pet/  │  │ (settings UI)  │  │ (backend source)    │  │
│  └──────┬───────┘  └──────┬─────────┘  └──────────┬───────────┘  │
│         │                 │                        │              │
│         └─────────┬───────┴────────────┬───────────┘              │
│                   │ Tauri bridge       │                          │
│     ┌─────────────┤ (emit/invoke)      ├──────────────┐           │
│     │ settings    │                    │ backend      │           │
│     │ commands    │  window actions    │ HTTP fetch   │           │
│     └──────┬──────┘  └────────┬───────┘  └──────┬────┘           │
└────────────┼──────────────────┼─────────────────┼────────────────┘
             │                  │                 │
┌────────────┼──────────────────┼─────────────────┼────────────────┐
│  Python Backend (companion_v01)                  │                │
│  ┌─────────▼──────────┐       │       ┌─────────▼──────────┐    │
│  │ /control-center/*  │       │       │ /desktop-pet/*     │    │
│  │ (snapshot, actions)│       │       │ (health, think,    │    │
│  └────────────────────┘       │       │  workspace, etc.)  │    │
│  ┌────────────────────┐       │       └────────────────────┘    │
│  │ engine.py          │       │                                 │
│  │ (central orchestrator)     │                                 │
│  └────────────────────┘       │                                 │
│  ┌────────────────────────────────────────────────────────┐     │
│  │ DOMAIN MODULES: memory, persona, care,  tasks, media,  │     │
│  │ vision, embedding, retrieval, attachments, qq, ...     │     │
│  └────────────────────────────────────────────────────────┘     │
└──────────────────────────────────────────────────────────────────┘
```

---

## Layer 1: Python Backend (`companion_v01/`)

The backend is a FastAPI application. Entry: `app.py`. Configuration: `config.py`.

### Shared Materials and Files

Use the [materials development map](../companion_v01/materials/README.md) for input files, ingestion, generated outputs, workspace access, reading, references, model context and delivery preparation. The [desktop material adapter map](../companion_v01/channels/desktop/README.md) separates client admission/content/panel payloads. QQ provenance and OneBot material retrieval live in `channels/qq/inbound/attachment_ingest.py` and `attachment_sources.py`; actual sending remains channel delivery.

`engine_services/materials.py` owns material-service construction/reuse. Local ASR methods and its model cache live in `voice/asr/local.py`. Material preparation, generation, memory evidence and user delivery retain distinct responsibilities.

### Entry & Wiring

Persistent work goals: [goals](../companion_v01/goals/README.md) owns the lifecycle and validation;
the shared [Store](../companion_v01/store/goals.py) retains scoped current/revision records.

Non-blocking human questions: [questions](../companion_v01/questions/README.md) owns question revisions,
option validation and durable answer idempotency in the shared MemoryStore. Desktop/workbench
adapters submit accepted answers to the original Agent through existing input boundaries; this is
neither tool authorization nor proof that a model has consumed the answer.
`manage_goal` and request-only prompt snapshots consume the same engine service. Goal updates
append as normal tool evidence; only a new turn or MemCore compaction generation refreshes the frozen view.
Saving a goal does not yet arm automatic continuation or create a second Agent loop.

| File | Responsibility |
|------|---------------|
| `companion_v01/app.py` | Stable FastAPI launch entry, exporting the single application owned by host/application. Existing app:app launchers remain valid. |
| [companion_v01/host/](../companion_v01/host/README.md) | Application assembly, original Host bootstrap/profile and the unique registry of Bots, default selection and bounded lifecycle. |
| [companion_v01/bots/](../companion_v01/bots/README.md) | Original single-Bot configuration, runtime state/control, factory, lifecycle, HTTP dependency binding and plugin/conversation/job wiring. |
| [companion_v01/instances/](../companion_v01/instances/README.md) | Immutable instance metadata and read adapters, original physical root/layout binding, process/system locks and path ownership. |
| `config.py` | Pydantic `Settings` definitions and environment defaults. Saved editable values are loaded through `configuration/overrides.py`; model-service and session model selections have their own owners. See [configuration scope](DEVELOPMENT.md#配置来源与生效范围). |
| [companion_v01/configuration/](../companion_v01/configuration/README.md) | Local configuration map: setting metadata/editability (`catalog`), normalization (`values`), saved overrides and Bot config view (`overrides`), immutable BotSettingsView (`runtime`), and model profiles (`models`). Bot factory assembles and Bot runtime reloads the actual services. |
| `companion_v01/configuration/models/` | Model contracts, provider presets, parsing, storage, field mapping, partial editing, probe candidates, redacted views and API probes. HTTP remains in routes/model_services; request policy, session selection and child-route freezing stay with their actual consumers. |
| `companion_v01/credential_redaction.py` | Pure-text masking of known secrets and common credential forms, shared by model configuration and runtime error wrappers. Wrappers retain their own shapes and length limits; MCP/protocol-specific cleaning stays separate. |

### Host Capability Management

The [capability development map](../companion_v01/capabilities/README.md) lists every configuration, catalogue, authorization and Akane adapter owner. `capabilities/configuration` preserves the original files, validators and one write lock; `catalog` presents existing tool/provider facts; `authorization` owns the existing invocation policy bridge and confirmation request store. `adapters` contains Akane-specific Python/MCP integrations, the loopback media transport, the configured ComfyUI runner and the injectable workflow-runner call contract. Model exposure stays in tools, connections in MCP, execution in its services and speech in voice. Reusable CapCore types and speech/ComfyUI adapters are imported directly from their original dependency packages. QQ `/能力` belongs to `channels/qq/commands/capability_diagnosis.py`.

### Core Orchestration

| File | Responsibility |
|------|---------------|
| `companion_v01/engine.py` | `AkaneMemoryEngine` — host service container and public turn entry. Assembles shared services, preserves caller scopes/cleanup and binds the actual Agent mainline. Business state remains with its service; follow the local Agent, prompts, replies, tools, plugins, care and conversation maps for ownership. |
| [companion_v01/engine_services/](../companion_v01/engine_services/README.md) | Original service construction/reuse and host-to-domain binding; static tool mixin composition preserves the same engine instance, state and method ownership. |
| [companion_v01/agent/](../companion_v01/agent/README.md) | Main turn preparation, model/tool loop, steering/stop, background completion continuation and child execution. The local map explains actual state owners, per-file roles and checks. engine binds the same runtime function for sync and streaming. |
| [companion_v01/channels/](../companion_v01/channels/README.md) | Shared `protocol.py` owns ClientMode, capability declarations and ClientProtocolContext; `modes.py` resolves existing modes/fallbacks. QQ/desktop adapters keep their own maps. Client declarations do not grant tool authorization. |
| [companion_v01/initiative/](../companion_v01/initiative/README.md) | Shared initiative rules: closed trigger vocabulary, per-channel switch, one-shot/persistent schedules, revisions and decision history. All targets use the original QQ private queue. Activity definitions supply schemas, source preparation and frozen turn policies; silence and actual delivery settle the same ledger. |
| [companion_v01/activities/](../companion_v01/activities/README.md) | Bilibili activity definitions, account metadata and notification-source preparation; common execution belongs to initiative. Initiative owns scheduling and delivery settlement; former independent Agent records remain historical. |

### Routing Layer (`companion_v01/routes/`)

Top-level builders bind the existing instance dependencies; helper modules handle their own request/stream groups. The [route map](../companion_v01/routes/README.md) lists every file and handoff, including Host routes, capability request groups and multi-Bot scope.

| File | Routes | Key Responsibility |
|------|--------|-------------------|
| `routes/core.py` | `/health`, `/resource-manifest`, `/desktop-pet/health`, `/desktop-pet/diagnostics` | Instance health and resource/desktop diagnostic projections |
| `routes/think.py` | `/think`, `/think_once` | Dialogue ingress and turn coordination. `routes/think_stream.py` advances engine streams and emits progress while waiting. |
| `routes/desktop_pet.py` | `/desktop-pet/workspace/*`, `/desktop-pet/project-workspaces/action`, `/desktop-pet/care/*`, `/desktop-pet/music/control-result`, `/desktop-pet/music-timeline/prepare` | Desktop workspace/project, care, attachment access and music timeline requests. Retired screen-summary `/desktop-pet/vision/*` routes return 410; real screen images enter `/think`. |
| `routes/voice.py` | `/tts`, `/asr`, `/voice/realtime` | TTS/ASR requests and realtime WebSocket adaptation |
| `routes/qq.py` | `/qq/*` | QQ gateway (NapCat) integration |
| `routes/system.py` | `/metrics` | Read-only runtime metrics; retired global reset/backfill routes removed |
| `routes/capabilities.py`, `capabilities_runtime/` | `/capabilities/*`, `/music/*` | Bind capability request groups; actual configuration/catalogue/authorization, music and workflow jobs keep their own owners. |
| `routes/control_center.py` | `GET /control-center/snapshot`, `GET /control-center/settings-catalog`, `POST /control-center/settings-catalog/{key}` | Aggregates 7 runtime fields and exposes typed settings. Real actions use the desktop bridge, native commands or explicit service routes; the inert generic action routes have been removed. |

### Domain Services

Each file owns a specific business domain. Most are classes instantiated by `AkaneMemoryEngine`.

#### Memory & Retrieval (MemCore Managed)

| File | Responsibility |
|------|---------------|
| [companion_v01/memcore_integration/](../companion_v01/memcore_integration/README.md) | Host memory runtime, writes, model projections/request records, retrieval/access and compaction wiring. The local map explains actual state owners and all implementation files. |
| `companion_v01/memcore_integration/runtime.py` | `MemcoreManager`. Bridges host runtime to MemCore Unified Timeline V2 engine. |
| `companion_v01/memcore_integration/retrieval/navigation.py` | `MemcoreTimelineToolService`. Adapts timeline reads (`read_memory_timeline`) to MemCore. |
| `companion_v01/memcore_integration/projection/renderers.py` | Register/migrate history renderers; pure assistant-history display is in prompts/history. |
| `companion_v01/memcore_integration/writes/metadata.py` | Reply annotations, tags and record updates through the current memory/store owner; no legacy host vector writes. |
| `companion_v01/tools/handlers/memory_results.py` | Memory tool adapters (`retrieve_memory`) and host permission checks. |
| `companion_v01/memcore_integration/retrieval/access.py` | Security boundary and permission validation for memory access across QQ/desktop scopes. |
| [companion_v01/conversation/private/](../companion_v01/conversation/private/README.md) | Verified owner-private scopes and one-way completed-dialogue mirrors to enabled QQ groups. `scope.py` owns the original identity/context mapping, `mirror.py` the original orchestration and `receipts.py` the existing host SQLite transfer records. MemCore owns dialogue facts, retrieval and compaction; channel identity and delivery remain separate. |
| `companion_v01/tools/handlers/memory.py` | Native tool execution entry points for LLM memory interaction. |
| [companion_v01/embeddings/](../companion_v01/embeddings/README.md) | Provider contracts, role-separated cache, provider construction, resource diagnostics and local inference. `providers/` owns hashed/HuggingFace/remote/Jina adapters; MemCore owns indexing and retrieval. Legacy host Chroma/index/reindex code is retired. |
| [companion_v01/store/](../companion_v01/store/README.md) | Host SQLite persistence (`akane_memory_v01.db`). `core` owns the same facade/connection/locks; `schema` and `migrations` own DDL and existing column upgrades. Each domain owns its SQL and record/status conversion; workspace file focus is in `workspaces`, attachment focus in `attachments`. MemCore and business-owned receipt tables keep their own owners; old data/schema and reset scope are preserved. |

#### LLM & Prompt

| File | Responsibility |
|------|---------------|
| [companion_v01/model_runtime/](../companion_v01/model_runtime/README.md) | `runtime.py` owns LLMRuntime composition and instance state; contracts/targets define results and routing. `calls/`, `requests/`, `providers/` and `diagnostics/` own single calls, payloads/cancellation, protocol adaptation and audits/usage. Agent owns generation decisions; services owns reusable SDK/HTTP/SSE clients. Old root forwarding entries are removed. |
| [companion_v01/prompts/](../companion_v01/prompts/README.md) | Model input stages, stable blocks, client profiles, per-turn materials, history rendering, tool exposure wiring and input budgets. The local map owns the per-file roles and data flow. |
| [companion_v01/agent/generation/](../companion_v01/agent/README.md#主回合) | One model decision: request/cache routing, sync/stream dispatch, output classification, existing retry and recovery. A valid tool call returns to the Agent loop. |
| `companion_v01/channels/modes.py` | `ModeProfileRegistry`: requested/effective mode, required presentation capabilities and existing fallback evidence. Prompt/tool/output policies consume the result at their own boundaries. |
| `companion_v01/replies/state.py` | Existing scene/character/Live2D/pet/runtime output schemas; client_projection builds them, actual presentation stays with the client. |
| `companion_v01/prompts/domains.py` | Historical domain payload compatibility: all IDs resolve to default, without prompt text or tool restrictions. |
| `services/llm_client.py` | Low-level LLM client construction and OpenCode Go session-header generation. |
| `services/gemini_native_client.py` | Gemini REST adapter; forwards per-request headers to OpenCode Go when configured through its gateway. |
| `services/tts_client.py` | `EdgeTTSClient`. TTS client for Microsoft Edge TTS. |

#### Persona & Characters

| File | Responsibility |
|------|---------------|
| [companion_v01/characters/](../companion_v01/characters/README.md) | Per-file map for base profiles, persona-card state and host interpretation of character-pack declarations; includes the actual consumers and state owners. |
| `companion_v01/characters/profiles.py` | `PersonaConfig`, TOML/variant loading and `PERSONA`; built-in `persona_profiles.toml` lives alongside this module. Full character settings can come from the selected pack. |
| `companion_v01/characters/persona_cards.py` | Profile-shared persona-card definitions, session-local activation, events and final reply state settlement through the original store. Card creation tools are retired; the current chat prompt uses pack settings. |
| `companion_v01/characters/pack_config.py` | Host interpretation of care, speech_output and dialogue_services blocks. Shop editing, speech synthesis and dialogue target selection retain their respective owners. |
| `charpack_core.character_resources`, `context_library`, `resource_manifest` | Independent dependency implementations for pack resources, reference libraries and visual manifests. Internal consumers import them directly. |
| `companion_v01/conversation/targets.py` | Trusted character/service identity, memory domain, service definitions/persona and restoration. QQ syntax/help belongs to channels/qq/commands/directed.py. The unreachable GenericNPCRuntime was retired; historical NPC data and migration support remain. |
| [companion_v01/scene/](../companion_v01/scene/README.md) | Existing room/actions, resources, presentation/receipts and story services. The local map lists every implementation, state owner and real Bot/HTTP flow; these APIs remain active. |

#### Music, Lyrics & Listening

| File | Responsibility |
|------|---------------|
| [companion_v01/music/](../companion_v01/music/README.md) | Track identities, playback context, co-listen recording/read views, per-profile controls, online lyrics/cache and audio timelines. The local map lists every implementation, state owner and data flow. |
| `companion_v01/music/feature.py` | Own the single timeline and lazy co-listen assembler; prepare turn facts once using injected materials, caller and shared runner. Database timeline persistence remains in `store/music_timeline.py`. |
| `companion_v01/music/timeline/preparation.py` | Original timeline-only installed-plugin preprocessing through existing handler admission/broker and scoped generated artifacts. No duplicate job or user delivery. |
| `companion_v01/channels/desktop/music_control.py` | Send player commands over the existing satellite and settle claimed execution receipts, cancellation/expiry and completed-operation deduplication. |
| `companion_v01/prompts/context/music.py` | Render original co-listen and timeline evidence; input selection and material freezing remain in the existing prompt path. |

#### Care

| File | Responsibility |
|------|---------------|
| `companion_v01/care/` | Shared care state, ownership, inventory, economy, rewards, interactions, desktop actions, client snapshots, shop settings and persistence. File responsibilities, state keys and consumer flows are maintained in the [care development map](../companion_v01/care/README.md). |
| `companion_v01/care/artwork.py` | Existing shop-image selection, URL projection, validated uploads and atomic publication. Image signature/pasting belongs to rendering; channel delivery sends the result. |
| `companion_v01/care/feature.py` | Explicit care turn preparation/settlement and desktop operations using one supplied CareModulePort, character resources and a verified per-call scope. |

QQ commands/cards/delivery, HTTP routes and shop tool adapters remain at their own boundaries. Shared material construction is in `engine_services/materials.py`, and desktop material adapters are in `channels/desktop/`.

#### Attachments & Generated Files

| File | Responsibility |
|------|---------------|
| `companion_v01/materials/inbox/service.py` | `AttachmentInboxService`: existing session material records, lifecycle, lookup, section cache and material views. |
| `companion_v01/materials/ingest/service.py` | `AttachmentIngestService`: shared material intake, copying/downloading, processing and retries. Concrete QQ provenance and OneBot access belong to its channel adapter. |
| `companion_v01/materials/generated/service.py` | `GeneratedFileService`. Tracks AI-generated files (documents, images, audio). |
| `companion_v01/materials/context/generated.py` | Existing generated-file model summaries and follow-up context; desktop panel payloads belong to the desktop channel. |
| `companion_v01/materials/delivery_preparation.py` | Scoped file selection, pending delivery requests and truthful status updates; channel delivery performs actual sending. |
| `companion_v01/materials/references/`, `reading/`, `generated/management.py` | File/image references and transfer records, bounded source-specific content reading, and confirmed generated-file lifecycle updates. See the [materials map](../companion_v01/materials/README.md). |
| `companion_v01/materials/media_inspection.py` | Existing ffprobe media specifications, normalization and specification inspection. |

#### Tools & Stickers

Legacy media gifts, collection containers and their HTTP/static endpoints were removed; historical files/rows are preserved. See [retirement boundaries and verification](legacy_media_gifts_retirement_v1.md). Care-shop gifts, ordinary attachments, generated files and plugin artifacts retain their current services.

Current tool responsibilities, state ownership and modification paths are maintained in the [tool development map](../companion_v01/tools/README.md). Internal tool/capability facades have been retired; use the implementation owner directly.

| File | Responsibility |
|------|---------------|
| `companion_v01/characters/stickers.py` | `StickerAssetService`: original static manifest, aliases, resolution/candidates and image metadata. QQ delivery owns actual sticker sending. |
| [companion_v01/rendering/](../companion_v01/rendering/README.md) | Shared card typography, backgrounds, image signatures/pasting, atomic image cache and text-card layout/painting. Content adapters and sending remain separate. |
| `companion_v01/tools/definitions/builtins.py` | Built-in `TOOL_SPEC_BY_TYPE` lookup and compatibility metadata projection. Specs own schema/risk/confirmation; `_BUILTIN_TOOL_CLASSIFICATION` holds supplemental category data. |
| `companion_v01/tools/definitions/*.py` and `tools/handlers/` | Canonical built-in `CapabilityToolSpec` declarations and per-handler business normalization/execution. Local exceptions can declare their spec beside the handler. |
| [companion_v01/mcp/](../companion_v01/mcp/README.md) | Host manager/managed clients, lifecycle management, tool/config fingerprints, diagnostics and stdio/HTTP transport adapters. Registration/profile policy stays in capabilities/configuration, model exposure/freezing in tools, HTTP in routes. |
| [companion_v01/skills/](../companion_v01/skills/README.md) | Skill contracts, Markdown parsing, package/path validation, one registry state, catalog projection, on-demand reading, atomic publication and root resolution. Root skills/ contains manuals; plugin generations provide scoped contributions. |
| `companion_v01/engine_services/tool_protocol.py` | `_prepare_tool_round_decisions`: retains provider call identity and wire values without business handler normalization. |
| `companion_v01/tools/protocol/parsing.py`, `validation.py`, `execution.py` | Parse-only `parse_tool_call`; one request-local `prepare_tool_invocation`; shared validation and execution of its prepared arguments. |
| `companion_v01/tools/handlers/execution.py` | Stable execution handler entry: run, input, status and cancellation tools with the existing provider, approval and resource contracts. |
| `companion_v01/tools/handlers/execution_runtime/` | Shared services and ownership (`base`), command/input approval (`approvals`), command admission and job wiring (`run`), input/status/cancel handlers (`control`), and bounded receipts plus confirmed artifact settlement (`receipts`). See [execution and scheduling](../companion_v01/tools/docs/execution_and_scheduling.md). |
| [companion_v01/execution/](../companion_v01/execution/README.md) | Shared execution ownership map: contracts/input, broker, runs, local, resources and deployer-selected policies. Tools, durable jobs, materials and channel transport retain their owners. |
| `companion_v01/execution/contracts.py`, `input.py` | Original tool/status/output/wait constants and ordered idempotent InputChannel, shared by providers and consumers. |
| `companion_v01/execution/runs/` | Provider/record contracts, single run store and terminal observers, run-bound UTF-8 cursors, command polling, snapshot validation and bounded feedback. |
| `companion_v01/execution/local/` | Shared host-local provider, cwd/mount authority, environment/proxy views, Windows shell preparation, confirmed process lifecycle and ordered persisted output. |
| `companion_v01/execution/resources/` | Declared input staging and project output snapshots, single bridge binding/admission state, idempotent artifact registration and terminal cleanup through existing material services. |
| `companion_v01/execution/broker/` | Original receipt/offer-source contracts, target dispatch, validation, request fingerprints and instance-owned idempotency ledgers. |
| `companion_v01/execution/policies/` | Original deployer selection/descriptor checks, stage pipeline, shared ContextVar handoff, policy failure adaptation and chain resource budget. |
| [companion_v01/project_workspaces/](../companion_v01/project_workspaces/README.md) | `service` owns the shared ProjectWorkspaceService and lock; `contracts` owns errors/scopes, `scopes` identity mapping and the existing private QQ upgrade, `catalog` registration/selection, `paths` project and execution directories, `inspection` reads/search budgets, `writing` atomic operations/rollback and `patching` syntax/context matching. Consumers import actual owners; the old root forwarding file and runtime directory are retired. |
| [companion_v01/browser/](../companion_v01/browser/README.md) | Page contracts, original observation/download stores, managed runners/sessions and personal Chrome backend. Visible/headless is a launch option; consumers import actual owners. The local map covers every file and real data flow. |
| [companion_v01/computer_use/](../companion_v01/computer_use/README.md) | Original PCUse action/workflow contracts, validation, outcome facts and model presentation. Native window/input state retains its original client owner. |
| `companion_v01/execution/desktop/` | Shared PCUse/personal Chrome ContextVar scope, existing prepare/approval/execute dispatch and ephemeral device image handling. Broker and satellite retain transport/receipt ownership; see the [execution map](../companion_v01/execution/README.md). |

#### Desktop Pet Backend

| File | Responsibility |
|------|---------------|
| [companion_v01/channels/desktop/](../companion_v01/channels/desktop/README.md) | Desktop inputs, shared satellite transport, progress/content delivery, client views and Petdesk adapters. The local map lists every file, data flow, shared boundaries and verification. |
| `companion_v01/channels/desktop/assembly.py`, `auth.py`, `identity.py`, `contracts.py` | Bind existing Bot services, issue/check short-lived credentials, resolve request identity and declare client constants/fields. HTTP issuance remains in `routes/desktop_auth.py`. |
| `companion_v01/channels/desktop/satellite/` | One service owns the lock, connections, pending invocations and display receipts; connections, invocations, frames and Bot-scoped offers share that state. Factory/lifecycle remain in Bot runtime. |
| `companion_v01/channels/desktop/inbound/` | Attachment binding/import and audio duplicate lookup, screen samples, screenshot registration, and value normalization. Shared material processing remains in materials. |
| `companion_v01/channels/desktop/delivery/`, `turns.py` | Adapt the existing Agent stream, preserve event identity/order/terminal status, locate scoped content and decorate URLs; HTTP responses remain in routes. |
| `companion_v01/channels/desktop/views/`, `material_actions.py` | Read-only health, resource and material-panel projections; panel clear/hide commands call shared material management through material_actions. |
| `companion_v01/channels/desktop/petdesk/`, `routes/petdesk.py` | Petdesk request, resource, presentation and transient audio adapters; the router owns HTTP/SSE responses and shared TTS performs synthesis. |
| `companion_v01/prompts/context/desktop.py`, `activity.py` | Render existing window, clipboard, care, media, listening and lyric inputs at the existing prompt stage; no device sampling or extra state store. |
| [companion_v01/prompts/context/injection.py](../companion_v01/prompts/context/README.md) | Declare every context block once — lifecycle, placement, freeze/state/invalidation and its producer. `collect_injections` is the single assembly entry; lifecycle now constrains which placements a block may use, and a producer that disagrees with its own declaration is reported. Read the local map before adding a block. |
| `companion_v01/care/snapshot_context.py` | Interpret care snapshot levels and relationship anchors; persistent care state remains in care runtime. |
| `desktop_pet_next/src/screen-observation.js` | Direct temporal screen input: bounded client buffer, ordered frames or vertical temporal sheets (no duplicate latest frame). Current `/think` uses normal character-turn model routing. Legacy screen-summary workspace retired; see [current screen guide](desktop_screen_observation_direct_v1.md). |
| `companion_v01/music/timeline/service.py` | Existing audio timeline source matching, preparation/background work and ready/failed settlement; shared service bindings and file/DB ownership remain separate. |
| [companion_v01/vision/](../companion_v01/vision/README.md) | Background observations: targets, scheduling, client requests, cached results and model views. The local map also identifies direct-chat image inputs and their separate owners. |
| `companion_v01/engine_services/vision.py` | Schedule existing observations and dispatch attachment completion to the material service. |
| `companion_v01/engine_services/visual_state.py` | Read selected visual state and connect current character-pack/static manifests, without legacy gift projections. |
| `companion_v01/prompts/context/visual.py` | Present selected scene, outfit and emotion at the existing prompt stage. |
| `companion_v01/channels/desktop/inbound/screen_frames.py` | Parse screen samples and temporal/layout metadata; direct model-input path. |
| `companion_v01/agent/turns/images.py` | Shared real-image preparation, merging and per-turn route wiring for main turns, tools, steering and subagents. |
| `companion_v01/model_runtime/requests/images.py` | Provider image format, labelled GIF first frame, adjacent source and temporal labels. |
| [companion_v01/replies/](../companion_v01/replies/README.md) | Shared reply normalization, text/say/style units, client projection and incremental display/voice events; actual synthesis, playback and channel delivery remain with their services. |

#### QQ

| File | Responsibility |
|------|---------------|
| `companion_v01/channels/qq/` | QQ protocol, inbound events, turn adapters, commands, card rendering and delivery. See the [QQ development map](../companion_v01/channels/qq/README.md) for file responsibilities, data flow and tests. |
| `companion_v01/routes/qq.py` | QQ HTTP authentication, request parsing and responses; delegates to the channel's assembled event handler. |

#### Infrastructure

| File | Responsibility |
|------|---------------|
| `companion_v01/background_tasks.py` | `BackgroundTaskRunner`: shared synchronous worker lanes, observable handles and bounded draining for materials, timeline and jobs. Durable facts remain in jobs; memory maintenance uses its own existing scheduling. |
| `companion_v01/capabilities/adapters/media.py` | Original loopback-only media-host transport, ASR audio/result handling, short health cache and upload suffix normalization. |
| `companion_v01/capabilities/adapters/comfyui.py`, `workflows.py` | Stored Akane configuration → existing ComfyUI runner, plus an independent injected-runner call contract. Upstream request/result/image types are used directly; jobs retain workflow state/assets/recovery. |
| [companion_v01/jobs/](../companion_v01/jobs/README.md) | Durable task ownership map: common contracts/results, one task Store, tool/process/workflow adapters and shared completion publication. |
| `companion_v01/jobs/store/`, `contracts.py` | Original shared SQLite authority, immutable task snapshots, registration/claiming, controls, checkpoints/recovery, subagent records and completion/model/delivery receipts. |
| `companion_v01/jobs/tools/`, `processes.py`, `workflows/` | Original tool runner and foreground/background controls, process-to-task bridge and workflow/asset adapter; actual execution providers retain their own state. |
| `companion_v01/jobs/completions/`, `results.py` | Shared publication composed with the existing runner state, delivery-event/receipt preparation and durable result/artifact restoration. Actual model-input evidence remains in `agent/completions/request_receipts.py`. |
| `companion_v01/plugins/` | Backend plugin host, organized by management, installation, generations, process, worker host, callbacks, contributions, host service adapters and results. The [local plugin map](../companion_v01/plugins/README.md) is the current file-level guide. |
| `companion_v01/conversation/` | Shared turn intents/references and request receipts, durable inbox facts and queue scheduling. Bot assembly reuses the original Store, durable queue, registry and reference authority across channels/plugins/job completions; see [the conversation map](../companion_v01/conversation/README.md). |
| `companion_v01/conversation/inbox/` | Original immutable input snapshots, unique Store/schema/reads, idempotent admission/frozen claims, processing fences/settlement and recovery. |
| `companion_v01/conversation/queues/` | Original error contracts, unique durable queue state/database calls, workers/wakes/leases, shutdown/recovery and in-memory QQ fallback. Actual model execution and channel delivery retain their owners. |
| `companion_v01/tools/handlers/plugins.py` | Plugin capability schema and execution adapter to the existing tool system. Actual QQ notifications remain in `channels/qq/delivery/plugin_notifications.py`; HTTP remains in `routes/plugins.py`. |
| `companion_v01/voice/` | Voice responsibility map and the existing 63 lazy public ports/types, pointing directly to implementation owners. See [voice map](../companion_v01/voice/README.md). |
| `companion_v01/voice/policy.py` | Original character speech language/style policy and Irodori caption; prompt rendering lives in `prompts/context/speech.py`. |
| `companion_v01/voice/tts/` | Shared service admission/audio reads, provider/voice/connection selection, original synthesis executor/state, scheduling, immutable audio publication and recovery results. |
| `companion_v01/voice/asr/` | Original realtime provider/bridge/turn coordination and the single local transcription model cache. |
| `companion_v01/voice/host/` | One conversation snapshot, persist-before-advance event dispatch, commands, durable receipts, ordered projections and effect ports. |
| `companion_v01/voice/runtime/` | One Bot service/cache/lock, assembly, call/turn resources, coordination, recovery, lifecycle, production events/MemCore projection and private-session leases. |
| `companion_v01/voice/thinking/` | Voice-specific generation tasks, callbacks/cancellation/recovery, model stream bridge, candidate validation and semantic pulse; generic Agent/model ownership unchanged. |
| `companion_v01/voice/playback/` | One channel/queue/lock, audio/control offers, client ACKs, Host execution/recovery, lifecycle and unsettled playback context. Actual playback remains with clients. |
| `companion_v01/voice/storage/` | Original SQLite journal/schema/events/claims/receipts, immutable text/audio envelopes, speech codec and atomic file publication. Physical data directory and formats unchanged. |
| `companion_v01/voice/realtime/` | Original wire types/parsing, first-frame dispatch, single-turn and continuous-call input/delivery/lifecycle. Authentication and HTTP remain in routes/voice. |
| `companion_v01/host/security/` | Existing deployment binding and ingress authorization, plus original per-Bot request admission; see [security map](../companion_v01/host/security/README.md). |
| `companion_v01/host/security/deployment.py` | Original QQ/admin/satellite credentials, authorization results, startup configuration binding and OneBot path projection. Channel request handling and scoped desktop credentials retain their owners. |
| `companion_v01/host/security/admission.py` | Original `PublicThinkGuard` and shared counters/lock for the existing think, Petdesk and scene entry points; QQ event admission, conversation queues and tool authorization remain separate. |
| `companion_v01/network/` | Existing public URL policy, DNS fallback, pinned HTTP and audio URL preflight; see [network map](../companion_v01/network/README.md). Material download/registration and channel delivery remain separate. |
| `companion_v01/network/urls.py`, `dns.py` | Original address/peer validation, origin display/fingerprint and conditional encrypted DNS fallback with the same cache/lock, TTL and query limits. |
| `companion_v01/network/http.py`, `audio.py` | Request-local pinned GET transport and original independent audio sample preflight. Preserve each path's proxy, TLS, redirects, timeout and provider compatibility behavior. |
| `companion_v01/text_utils.py` | Text normalization, truncation, Unicode handling. |
| `companion_v01/memcore_integration/compaction/scheduling.py` | MemCore maintenance admission and asynchronous compaction. The retired host summary queue is no longer part of the runtime. |
| `companion_v01/materials/ingest/links.py` | Explicit remote-media link intake and existing prompt URL redaction; actual downloads and processing remain in material services. |
| `companion_v01/music/feature.py` | Explicit in-process music component; HTTP and input preparation consume its public methods, without a music Mixin. |

### External Services Layer

| File | Responsibility |
|------|---------------|
| `services/llm_client.py` | Low-level LLM client construction and OpenCode Go session-header generation. |
| `services/gemini_native_client.py` | Gemini REST adapter with per-request gateway headers. |
| `services/tts_client.py` | `EdgeTTSClient`. Microsoft Edge TTS synthesis client. |

---

## Layer 2: Tauri Desktop Shell (`desktop_pet_next/`)

Built with Tauri v2 + Vite. Entry: `index.html` → `src/main.js`.

### Shell Entry Points

| File | Responsibility |
|------|---------------|
| `index.html` | Main pet window HTML. Mounts `#app`, loads `main.js`. |
| `control-center-lab.html` | Sole production control center HTML. Mounts `#app`, loads `src/control-center-v2/index.js`. |
| `control-center-v2.html` | Compatibility redirect to `control-center-lab.html`; preserves query/hash and owns no renderer. |
| `settings.html` | Compatibility redirect to `control-center-lab.html`; owns no settings behavior. |
| `workspace.html` | Workspace (hand-side items) window. Loads `workspace.js`. |
| `gomoku.html` | Shared-state Gomoku window; [complete integration reference](../examples/desktop_features/gomoku/README.md). |
| `vite.config.js` | HTML entries for the pet, control center, scene, panel, shop, workshop, workspace and Gomoku, plus compatibility redirects. |

### Core Desktop (Pet Window)

| File | Responsibility |
|------|---------------|
| `src/main.js` | Thin entry: native platform ports, bundled assets, `createPetApplication`, start. |
| `src/pet/application.js` | Composes the existing controllers and owns application startup. |
| `src/pet/chat.js` | Normal chat/stream/tool turn and final delivery; reuse it to involve the character in a feature. |
| `src/pet/settings.js`, `state.js` | Settings command handling/snapshots and current client state. |
| `src/pet/plugin-service.js`, `scope.js` | Program service binding using client identity and stale-response rejection. |
| `src/pet/gomoku.js`, `src/gomoku.js` | Main-window game/chat orchestration and child-window board rendering. |
| `src/character-profile.js` | Character identity, pack selection, outfit/emotion management. `buildCharacterSnapshot`, `selectCharacterPack`, `getActiveCharacterPackId`. |
| `src/visual-renderer.js` | `createVisualRenderer`. Character rendering: sprite positioning, emotion switching, visual effects, scale/opacity. |
| `src/workspace.js` | Six-line workspace window entry. Composes the native host and application. |
| `src/workspace/` | Workspace lifecycle and scoped refresh, native/HTTP transport, project management, file actions, item/music rendering and event cleanup. See the [desktop map](../desktop_pet_next/README.md#工作区与角色工坊) for ownership and checks. |
| `src/styles.css` | Main pet window styles. |
| `src/workspace.css` | Workspace window styles. |

### Control Center (Production V2)

| File | Responsibility |
|------|---------------|
| `control-center-lab.html` | Settings HTML entry; see [Shell Entry Points](#shell-entry-points). |
| `src/control-center-v2/` | Production component/store/bridge implementation. Seven destinations: Overview, Chat, Character & Appearance, Voice & Wake, Model Service, Abilities & Permissions, System & Diagnostics. Uses real backend/Tauri state, observed action confirmation, honest empty/failure states, presentation preferences, and Bot rebinding. |
| `src/control-center-v2/styles.css` | Production control-center styles, themes, wide/narrow layouts, reduced motion, framing, and action states. |
| `src/control-center/action-router.js` | Stable production action IDs and dispatch: registered V2 handler → production data source → structured `not-implemented`. |
| `src/control-center/data-sources.js` | Single production backend source. Reads the unified snapshot with individual-endpoint compatibility fallback, projects runtime domains for V2, and routes actions to Tauri/settings/window/dedicated backend boundaries. |
| `src/control-center-v2/app/events.js` | Production event binding and action payloads, delegated to page controllers. |

### Tauri Backend (Rust)

| File | Responsibility |
|------|---------------|
| `src-tauri/src/main.rs` | Native command registration and application entry; implementations live in the corresponding modules. |
| `src-tauri/src/pet_windows/` | Window commands, lifecycle, placement; `docked.rs` shares the panel/Gomoku native shell. |
| `src-tauri/Cargo.toml` | Rust dependencies. Tauri v2, window APIs, file system. |
| `src-tauri/tauri.conf.json` | Tauri startup window, development URL, embedded frontend and security configuration. |
| `src-tauri/capabilities/*.json` | Window labels and permissions for close, drag and cross-window events. |

---

## Layer 3: Verification & Scripts

### Control Center Verification Matrix

Choose checks from the [desktop verification table](../desktop_pet_next/README.md#按改动选择验证).
For control-center changes, run `npm run verify:control-center` in `desktop_pet_next/`;
`scripts/control-center-verify.mjs` orchestrates action dispatch, snapshot/failure probes, build and UX checks.

| Script | Purpose |
|--------|---------|
| `desktop_pet_next/scripts/doctor.mjs` | Environment check: Node version, npm deps, Tauri CLI. |
| `scripts/check_desktop_feature.py` | Read-only page, Tauri, conventional controller, bridge-event and UI/panel wiring checks; build freshness; optional plugin contribution and running-EXE checks. Plugin catalog output does not prove installed source-code identity. |
| `desktop_pet_next/scripts/start-next.ps1` | Guarded release launcher for the Tauri desktop pet; rebuilds when the release exe is missing, stale, or `-Rebuild` is passed. |
| `desktop_pet_next/scripts/tauri-with-cargo-path.ps1` | Tauri CLI wrapper with cargo PATH setup. |

### Python Test Suite

| File | Tests |
|------|-------|
| `tests/test_backend_route_modules.py` | Snapshot shape/providers/failures, action results and invalid input, metrics/log non-blocking. |
| `tests/test_desktop_pet_backend_contract.py` | Desktop pet contract: diagnostics payload, resource manifest decoration, workspace panel. |
| `tests/test_desktop_pet_frontend_contract.py` | Frontend contract: data flow from backend to frontend data sources. |
| `tests/test_engine_visible_context.py` | LLM visible context: prompt assembly, memory injection, persona rendering. |
| `tests/test_prompt_builder.py` | Prompt builder: all prompt blocks, mode profiles. |
| `tests/test_memcore_integration.py` | MemCore Unified Timeline V2 integration, tools, and context surfaces. |
| `tests/test_embedding_provider.py`, `tests/test_embedding_runtime.py`, `tests/test_remote_embedding_provider.py`, `tests/test_jina_embedding_provider.py` | Embedding roles, cache, resource lifetime, HTTP adapters and startup wiring; MemCore integration tests cover indexing and retrieval. |
| `tests/test_repository_hygiene.py` | Repo hygiene: no unused imports, no broken references. |
| `tests/quick_regression_suite.py` | Quick smoke for critical paths. |
| Other `tests/test_*.py` | Behavior and integration suites for domain owners (e.g., `test_sticker_assets.py` covers characters/stickers and the actual tool/QQ handoff). |

---

## Layer 4: Other Directories

### Shared assets

`web/assets/` stores shared art used by resource manifests, the shop and scenes. Desktop implementation and development checks are indexed in the [desktop map](../desktop_pet_next/README.md).

### `desktop_pet_creator_kit/`

Character pack creation toolkit. Contains character asset templates, scripts, and docs for creating custom character packs.

### `docs/`

Design documents and specifications. Key reference docs:

| Document | Topic |
|----------|-------|
| `DEVELOPMENT.md` | Current task entry, identity meanings, feature wiring and relevant verification. |
| `control-center-lab-contract.md` | **Primary reference for the new control center.** Backend contract, runtime completeness table, action surface classification, bootstrap contract, verification matrix. |
| [Desktop pet map](../desktop_pet_next/README.md) | Current Tauri desktop implementation, launch entry and verification. |
| [Music map](../companion_v01/music/README.md) / [desktop media](../desktop_pet_next/src/pet/README.md#屏幕观察与媒体目标) | Current activity facts, scope, tools and playback receipts; [V0 design](archive/desktop_visual_activity_foundations/desktop_activity_runtime_v0.md) is historical, not the current final-JSON execution protocol. |
| [Early desktop / Live2D assessment](archive/desktop_transition/desktop_live2d_risk_assessment_v1.md) | Historical risk analysis; current rendering boundary is documented in [Visual Renderer](desktop-pet-visual-renderer.md). |
| `character_engine_blueprint_v1.md` | Character engine architecture. |
| `persona_evolution_system_v1.md` | Persona evolution design. |
| `layered_memory_design.md` | Layered memory architecture. |
| [Tool selection and exposure](../companion_v01/tools/docs/exposure.md) | Current authorization ceiling, presentation/publication and execution binding; [V1 registry design](archive/capability_selection/capability_registry_v1.md) is historical context. |
| `client_mode_capability_boundaries_v1.md` | Client mode isolation design. |
| `PROJECT_MAP.md` | **This document.** |
| Other `docs/*.md` | Feature-specific design docs. |

### `deploy/`

Deployment configuration: nginx, systemd, environment templates.

### `documents/`

User-facing docs: navigation guide, vision novel framework draft, memory design plan.

---

## Quick Reference: Common Tasks

### "I want to add an interactive desktop feature"

Read [the complete Gomoku reference](../examples/desktop_features/gomoku/README.md), then
run `.venv/Scripts/python -B scripts/check_desktop_feature.py gomoku`. The reference names every registration
point and separates browser preview, SDK tests and native/model acceptance. The diagnostic checks the
controller import/composition/bridge, paired event references, and UI/panel opening command; it does not
simulate native window behavior.

### "I want to add a model tool"

For an ordinary plugin, start with [SDK function tools](../akane_plugin/README.md) and
[the executable math plugin](../examples/plugins/akane_sdk_math/); import only `akane_plugin`.
For a built-in host tool, use `tools/definitions/*.py` (or its local handler spec),
then the matching `tools/handlers/` implementation. Follow parse → prepare → execute in
`engine_services/tool_protocol.py`, `tools/protocol/` and `tools/execution/`. Use the task tests named in
[DEVELOPMENT](DEVELOPMENT.md#改工具参数或新增插件工具).

### "UI and the model should share business state"

Use the Gomoku example: `src/pet/plugin-service.js` calls a versioned service from the UI;
the plugin's `@plugin.tool` calls the same business state from the model. UI-to-model participation
uses the normal `chat.sendMessage` path. Program services do not start a model request.

### "I changed code but the running feature did not change"

Plugin source goes through `stage_source` → review → `install` → active; a catalog confirms state and
contribution declarations, not code identity. Use the installation digest and activation result as
deployment evidence. Frontend changes need `npm run build`; Tauri/native changes need a release build;
update the desktop instance's EXE and restart the desktop separately from restarting the backend.

### "Which configuration value wins?"

Read [configuration map](../companion_v01/configuration/README.md), `bots/assembly.py:_load_runtime_settings` and `configuration/runtime.py:BotSettingsView`.
Saved per-Bot overrides, `model_service.json`, factory overrides and the QQ session `chat_model_override`
have distinct owners and overlay points. `settings-catalog.current` is the current config-view value,
not the final value for every specialized service or request.

### "I want to add a new settings action"

Follow the canonical [Settings Action Development Guide](desktop_pet_control_center_v2/README.md#settings-action-development-guide) for action declarations, routing, execution, receipts, and the relevant checks. It distinguishes main-window commands, direct native calls, and backend actions; derived mappings do not need manual registration.

### "I want to understand how a page gets its data"

1. Backend: `companion_v01/routes/control_center.py` → provider functions (`_build_snapshot_*`)
2. Frontend: `desktop_pet_next/src/control-center/data-sources.js` → `build*RuntimePatch` functions
3. Store/view model: `desktop_pet_next/src/control-center-v2/store.js` and `view-model.js`
4. Render: `desktop_pet_next/src/control-center-v2/components/*`

### "I want to add a new page to the control center"

1. `desktop_pet_next/src/control-center-v2/store.js` — define the page-owned state
2. `desktop_pet_next/src/control-center-v2/view-model.js` — project runtime facts for the page
3. `desktop_pet_next/src/control-center-v2/components/` — add the component and navigation entry
4. `desktop_pet_next/src/control-center/data-sources.js` — add only the runtime fields with a real owner
5. Add V2 smoke coverage; do not create mock-first page data

### "The backend crash on startup"

1. `config.py` — check environment variables
2. `companion_v01/app.py` — check which import fails
3. `companion_v01/engine.py` — which service init fails

### "The control center does not show runtime data"

1. Check `desktop_pet_next/src/control-center-v2/bridge.js` — did backend and Tauri snapshots arrive?
2. Check `desktop_pet_next/src/control-center/data-sources.js` → `createBackendControlCenterSource` → `readSnapshot` — which field is unavailable?
3. Use the active instance's backend URL and Bot route prefix to GET `/control-center/snapshot?user_id=test&client=desktop_pet`; read the actual port from launcher status/configuration rather than assuming a fixed port.
4. Check `companion_v01/routes/control_center.py` → `build_control_center_snapshot_runtime_providers` — is the provider for the missing field returning real data?

### "A button looks clickable but does nothing"

1. Find its `data-action-id` in `desktop_pet_next/src/control-center-v2/components/`.
2. Check whether it is local presentation state or a production action in `action-router.js`.
3. For production actions, follow `data-sources.js` → settings command / Tauri invoke / window API / dedicated backend route.
4. If there is no real execution boundary, remove the false affordance instead of returning fake success.
5. Use `npm run smoke:control-center-actions` to verify production bridge mappings.

### "Tauri won't start / window won't open"

1. `desktop_pet_next/src-tauri/src/main.rs` — command registration; `pet_windows/` owns window creation
2. `desktop_pet_next/src-tauri/capabilities/*.json` — window labels and permissions
3. `desktop_pet_next/src-tauri/Cargo.toml` — Tauri version, feature flags

### "LLM response is wrong / bad quality"

1. `companion_v01/prompts/builder.py` — what blocks are in the prompt?
2. `companion_v01/prompts/profiles.py` — which profile is active?
3. `companion_v01/channels/modes.py` — which mode selects the profile?
4. [角色地图](../companion_v01/characters/README.md) — `characters/profiles.py` 的基础配置、角色包资源和人格卡状态的真实归属
5. [companion_v01/model_runtime/README.md](../companion_v01/model_runtime/README.md) — targets selects the model; requests/policy and messages prepare parameters and messages; providers dispatches the request.
6. `config.py` — model selection flags

---
