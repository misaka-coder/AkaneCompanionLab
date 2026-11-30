# Petdesk Startup Gate M46

历史阶段记录（2026-07-08，M46）；2026-11-08第107组全文核验，因真实测试直接读取本路径而原位完整留存，不作为现行启动总契约。此稿只有实施说明与Validation Plan，不把预期命令算作当时已运行。M47后来分出无turn的startup-only，M48才改普通启动默认预检；资源GET链不证明真实首帧渲染或人工看见。当前owner见[材料/Petdesk](../companion_v01/channels/desktop/docs/materials_and_petdesk.md#petdesk)，历程见[同组入口](archive/README.md#petdesk-启动门禁与release-阶段记录)；旧命令不是本轮执行授权。

Status: implemented in this slice.
Date: 2026-07-08

## Goal

M46 turns the M45 first-paint fix into an automated gate.

M45 proved that `petdesk-runtime` can avoid the placeholder portrait on startup
when Akane provides:

```text
/pet/health.runtimeEnv.VITE_PETDESK_RESOURCE_MANIFEST_URL
-> /pet/resource-manifest
-> /pet/snapshot.visual.assetHandle
-> staticImages[assetHandle]
-> fetchable /petdesk-character-packs/... image
```

Before M46, `SmokeOnly` mainly checked `/pet/turn`, display stream events, and
audio. A regression could still break startup resource resolution while the
turn stream smoke stayed green.

## Sources Checked

- `docs/petdesk_akane_bridge_m32.md`
- `docs/petdesk_akane_mvp_closeout_m41.md`
- `scripts/start_petdesk_runtime.ps1`
- `scripts/tools/run_petdesk_mvp_smoke.py`
- `tests/test_petdesk_mvp_smoke.py`
- `tests/test_petdesk_runtime_starter.py`
- `tests/test_petdesk_bridge.py`

## Decision

Add a startup visual gate to `scripts/tools/run_petdesk_mvp_smoke.py`.

The smoke now checks, before posting a turn:

1. `/pet/health` is ready and advertises the normal endpoints.
2. `runtimeEnv.VITE_PETDESK_RESOURCE_MANIFEST_URL` is present.
3. The resource manifest endpoint returns a `staticImages` bucket.
4. `/pet/snapshot` returns a display envelope with a static portrait
   `assetHandle`.
5. That `assetHandle` exists in the startup manifest.
6. The mapped image URL is under a browser-fetchable petdesk resource prefix.
7. The mapped image can be fetched and returns a non-empty `image/*` response.

`-SmokeOnly` and `-RunSmokeBeforeLaunch` reuse this because they already call
the Python smoke script. No new backend protocol is added.

## Boundary

In scope:

- stronger Python smoke validation;
- fake HTTP smoke tests for success and failure modes;
- starter test lock that the manifest env key remains whitelisted;
- this implementation note.

Out of scope:

- launching or screenshotting the Tauri runtime;
- changing `/pet/*` contracts beyond the existing M45 startup manifest field;
- changing QQ, memory, prompts, TTS provider selection, or character-pack
  authoring.

## Validation Plan

```powershell
python -m unittest tests.test_petdesk_mvp_smoke tests.test_petdesk_runtime_starter -v
$env:PYTHONPATH='<workspace>\capcore;<workspace>\capcore-adapter-mcp;<workspace>\capcore-adapter-python;<workspace>\capcore-adapter-speech;<workspace>\capcore-adapter-comfyui;<workspace>\charpack-core;<workspace>\promptpack-core;<workspace>\capcore-provider-native-tools;<workspace>\capcore-provider-openai;<workspace>\memcore'; python -m unittest tests.test_petdesk_bridge -v
python -m ruff check scripts\tools\run_petdesk_mvp_smoke.py tests\test_petdesk_mvp_smoke.py tests\test_petdesk_runtime_starter.py
python -m ruff format --check scripts\tools\run_petdesk_mvp_smoke.py tests\test_petdesk_mvp_smoke.py tests\test_petdesk_runtime_starter.py
python -m py_compile scripts\tools\run_petdesk_mvp_smoke.py tests\test_petdesk_mvp_smoke.py tests\test_petdesk_runtime_starter.py
git diff --check -- docs\petdesk_startup_gate_m46.md scripts\tools\run_petdesk_mvp_smoke.py tests\test_petdesk_mvp_smoke.py tests\test_petdesk_runtime_starter.py
```

Manual/live check:

```powershell
.\start_akane_petdesk.ps1 -SkipBackend -BackendUrl http://127.0.0.1:9999 -SmokeOnly
```

The command must fail if the startup manifest and snapshot asset handle no
longer line up, even if `/pet/turn` still streams a display later.
