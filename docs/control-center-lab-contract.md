# Akane Control Center Runtime Contract

> Current runtime contract. Implementation entry points and scoped verification are maintained in the [desktop development map](../desktop_pet_next/README.md).

## One Production Entry

`desktop_pet_next/control-center-lab.html` is the only settings implementation. It loads `src/control-center-v2/index.js` directly.

- `settings.html` and `control-center-v2.html` are compatibility redirects.
- `src/control-center-lab.js` is a two-line compatibility import and owns no behavior.
- The frozen Electron `desktop_pet` tree is not a second control-center implementation.

## Runtime Data Flow

The production flow is:

```text
backend snapshot + Tauri live state
        ↓
src/control-center/data-sources.js
        ↓
src/control-center-v2/bridge.js → bridge/* host, requests and lifecycle
        ↓
src/control-center-v2/view-model.js → view-model/* domain projections
        ↓
src/control-center-v2/store.js
        ↓
src/control-center-v2/app/render.js + app/* interaction controllers
        ↓
src/control-center-v2/components/*
```

There is no mock-first page model, snapshot adapter, or parallel Tauri data source.

The view-model facade keeps four public exports and composes pure domain projections. Settings dispatch
and observed-result matching share `src/control-center/settings-command-contract.js`; acknowledgements
with operation IDs must match the current command before the UI reports its outcome.
Domain owners are `view-model/{capabilities,providers,plugins,plugin-connections,character,conversation,overview,voice,system,availability,action-results,shared}.js`; `scripts/control-center-view-model.test.mjs` checks projections and confirmation failures.

The entry assembles controllers in `app/` for requests, forms, chat, presentation, rendering and lifecycle.
Controllers use the injected bridge; asynchronous UI results and draft updates retain their initiating scope.
`app/actions.js` owns action locks and feedback; `model.js`, `capability-drafts.js`, `voice.js` and `chat.js` own their drafts and requests. `snapshot.js` coordinates publications and refresh; rendering and disposal remain in their controllers. `scripts/control-center-app.test.mjs` checks late results, drafts and lifecycle.

The bridge facade retains two public exports and assembles host, subscriptions, snapshots, chat and action controllers.
Chat reads and history pages retain the initiating backend, Bot, user, character and session scope. Required snapshots
and optional plugin reads also retain the source binding and window lifetime. Closing releases subscriptions,
preview URLs, debounce timers and action confirmation waits, including registrations that finish after close.
`bridge/host.js` owns native transport; `scope.js`, `chat.js` and `snapshots.js` own scoped reads; `actions.js` and `confirmation.js` register operations before dispatch and retain each operation's result. `subscriptions.js` owns late listener disposal; `previews.js` owns image lifetime. `scripts/control-center-bridge.test.mjs` and `control-center-bridge-runtime.test.mjs` check these boundaries.

### Backend facts

`createBackendControlCenterSource()` reads `/control-center/snapshot` first. The snapshot contains the five backend-owned runtime fields:

- `health`
- `diagnostics`
- `workspace`
- `resourceManifest`
- `metrics`

When the unified endpoint is unavailable or invalid, the same source reads the corresponding individual endpoints. This fallback is protocol compatibility, not a second UI authority. An unavailable backend produces an honest disconnected/empty state; it never falls back to demo data.

Capabilities, voice profiles, approval requests, model settings, Bot catalog, and chat sessions use their dedicated backend routes. Slow optional catalogs must degrade independently and must not block the five-field runtime snapshot.

### Desktop live state

The Tauri `SETTINGS_SNAPSHOT_EVENT` carries high-frequency desktop-owned facts such as current character, expression, music progress, window settings, and presentation state. It patches the V2 store through the bridge. Each command completion separately emits `SETTINGS_RESULT_EVENT` with its own operation ID and completion-time observation; merged status snapshots are not command receipts. The bridge registers before dispatch, retains the matching result, rejects duplicates/late results for other operations and keeps missing results unconfirmed. Neither event replaces backend health, memory, capability, or workspace facts, and progress ticks do not trigger full backend hydration.

Backend and Tauri state may describe different domains. The view model merges them by field ownership; it does not pass either payload through a generic deep-merge adapter.

## Action Flow

Interactive controls use stable action IDs from `src/control-center/action-router.js`:

```text
component data-action-id
        ↓
V2 delegated event handler
        ↓
createControlCenterActionRouter
        ↓
createBackendControlCenterSource.runAction
        ↓
Tauri invoke / settings event / window API / dedicated backend route
```

The source exposes only actions with a real execution boundary. A missing boundary returns:

```json
{"ok":false,"status":"not-implemented","actionId":"…","refresh":false}
```

Local expand/collapse state belongs to V2 components/store and is not represented as a fake backend action. Future-only controls stay in planning documents; they do not enter production constants or UI as disabled placeholders.

### Action families

- Chat and desktop settings emit the shared settings command event.
- Workspace, character workshop/folder, managed skills folder, and voice-profile assignment use Tauri invokes.
- Window minimize/maximize use the Tauri window API; close uses the Tauri command.
- Provider, MCP, workflow, approval, and QQ self-check actions use dedicated backend routes.
- Music actions target the currently active local/system playback owner through the desktop runtime.

Every successful mutation returns a structured result. `refresh:true` requests authoritative state confirmation; client-only presentation changes use `refresh:false`.

## Chat Contract

The chat page has one message-list writer. Initial hydration and explicit refresh use `/workbench/bootstrap`; older-page loading uses `/workbench/history?view=conversation` and merges by stable sequence/message identity. The bridge host shares `desktop-conversation-transport.js` with the pet runtime, using the actual Bot's short-lived token for these explicit conversation paths; settings mutations retain the admin bridge.

- Sending may show an optimistic pending row immediately.
- Backend history is authoritative after confirmation.
- Loading, thinking, TTS, and transient delivery status never replace the persisted conversation list.
- Switching Bot, session, or character clears incompatible local state before hydrating the new scope.
- HTTP/auth/session failures remain visible as structured UI failure; the list is not silently reset to empty.

## Character and Media Contract

Character pack metadata comes from the backend resource manifest plus the Tauri-installed pack registry. Public projections omit installation paths and source paths. The selected outfit and expression are live desktop state; previewing them must update both the large preview and its cards without waiting for backend polling.

Music state identifies its control target (`local`, `system`, or `none`). Playback buttons operate on that target and then reconcile with a fresh snapshot. TTS preview and music playback have separate activity states and must not overwrite each other.

## Privacy Boundary

The control center may show user-facing capability status, safe resource handles, filenames, model/provider names, and task-relevant paths entered by the user. It must not serialize or render:

- API keys, cookies, tokens, or credential values
- internal database/cache/run-log paths
- MCP environment values or full private launch commands
- character-pack install/source paths in public snapshot cards

Private values remain behind profile-scoped write routes or Tauri commands.

## Verification

From `desktop_pet_next/`:

```bash
npm run smoke:control-center-actions
npm run smoke:control-center-v2
npm run probe:control-center-runtime
npm run verify:control-center
```

The verification matrix checks:

- production action mappings and structured failure behavior;
- unified snapshot projection and individual-endpoint fallback;
- Tauri live-state patches and V2 view-model behavior;
- chat hydration/history continuity;
- absence of the deleted mock/adapter implementation;
- production build and rendered UX structure.

Backend route contracts remain covered by:

```bash
python -m unittest tests.test_backend_route_modules
python -m unittest tests.test_desktop_pet_frontend_contract
```

## Change Rules

When adding a control-center capability:

1. Identify the real owner: backend fact, Tauri live state, local presentation state, or external provider.
2. Add one action/data path at that owner boundary.
3. Project only the fields the current V2 view model consumes.
4. Add a smoke assertion against the real source/bridge path.
5. Do not reintroduce mock-first rendering, generic page adapters, or a second settings implementation.
