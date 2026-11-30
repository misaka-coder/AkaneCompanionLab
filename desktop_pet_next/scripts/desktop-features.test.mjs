import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, cpSync, mkdirSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { resolve } from "node:path";
import { desktopFeatures, mountFeatureMenu, openDesktopFeature } from "../src/desktop-features.js";
import { checkDesktopFeatures } from "./desktop-features-check.mjs";
import { loadPetRuntime, createEnvironment, mockBackend, tick, deferred } from "./pet-runtime-harness.mjs";

test("the actual feature has one description, original window and explicit native registration", () => {
  assert.deepEqual(desktopFeatures.map(feature => feature.id), ["gomoku", "workspace", "workshop", "meshTrial"]);
  assert.equal(desktopFeatures[0].command, "open_gomoku_window");
  assert.equal(desktopFeatures[0].available({ isTauriRuntime: false }), false);
  assert.equal(desktopFeatures[0].available({ isTauriRuntime: true }), true);
  assert.deepEqual(checkDesktopFeatures().filter(item => !item.ok), []);
  assert.deepEqual(checkDesktopFeatures(undefined, []), []);
});

test("missing pages, commands, labels, capabilities and event sides fail at their actual source", () => {
  const root = mkdtempSync(resolve(tmpdir(), "akane-feature-wiring-"));
  const original = new URL("../", import.meta.url);
  const paths = ["workshop.html", "src/workshop.js", "workspace.html", "src/workspace.js", "gomoku.html", "index.html", "panel.html", "vite.config.js", "src/gomoku.js", "src/pet/gomoku.js", "src/pet/application.js", "src/pet/ui.js", "src/panel.js", "src/pet/panel.js", "src-tauri/src/main.rs", "src-tauri/src/pet_windows", "src-tauri/capabilities"];
  paths.push("mesh-trial.html", "src/mesh-trial");
  try {
    for (const path of paths) {
      mkdirSync(resolve(root, path, ".."), { recursive: true });
      cpSync(new URL(path, original), resolve(root, path), { recursive: true });
    }
    assert.deepEqual(checkDesktopFeatures(root).filter(item => !item.ok), []);
    for (const [path, from, to, name] of [
      ["gomoku.html", "/src/gomoku.js", "/src/missing.js", "页面脚本"],
      ["src-tauri/src/main.rs", "pet_windows::gomoku::open_gomoku_window,", "", "命令注册"],
      ["src-tauri/src/pet_windows/gomoku.rs", '"gomoku"', '"wrong-window"', "窗口名"],
      ["src-tauri/capabilities/default.json", '"gomoku"', '"unrelated"', "窗口授权"],
      ["src/gomoku.js", 'listen("gomoku:state"', 'listen("other:state"', "响应事件接线"],
      ["src/pet/application.js", "port.registerBridge()", "port.notRegistered()", "主窗口控制器组合"],
      ["src-tauri/src/pet_windows/secondary.rs", '"workspace"', '"wrong-workspace"', "窗口名"],
      ["src-tauri/src/pet_windows/secondary.rs", '"workspace.html"', '"wrong-workspace.html"', "窗口页面"],
      ["src-tauri/src/pet_windows/mesh_trial.rs", '"mesh-trial"', '"wrong-trial"', "窗口名"],
      ["src-tauri/src/pet_windows/mesh_trial.rs", '"mesh-trial.html"', '"wrong-trial.html"', "窗口页面"],
      ["src-tauri/capabilities/mesh-trial.json", '"core:window:allow-close"', '"core:window:allow-minimize"', "窗口权限 close"],
    ]) {
      const file = resolve(root, path), before = readFileSync(file, "utf8");
      assert.ok(before.includes(from), from);
      writeFileSync(file, before.replace(from, to));
      assert.ok(checkDesktopFeatures(root).some(item => !item.ok && item.name === name), name);
      writeFileSync(file, before);
    }
    assert.ok(checkDesktopFeatures(root, [{ ...desktopFeatures[0], page: "missing.html" }]).some(item => !item.ok && item.name === "页面"));
    assert.ok(checkDesktopFeatures(root, [{ ...desktopFeatures[0], command: "unregistered" }]).some(item => !item.ok && item.name === "窗口命令"));
    assert.ok(checkDesktopFeatures(root, [{ ...desktopFeatures[0], createController: undefined }]).some(item => !item.ok && item.name === "功能描述"));
    assert.ok(checkDesktopFeatures(root, [{ ...desktopFeatures[1], open: undefined }]).some(item => !item.ok && item.name === "功能描述"));
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test("ordinary window actions retain owner timing and propagate its failure without a second native path", async () => {
  for (const feature of desktopFeatures.filter(item => item.windowKind === "standard" && item.open)) {
    const pending = deferred();
    const opened = [];
    const ports = {
      platform: { isTauriRuntime: false, tauriCall() { assert.fail("ordinary opening must use its owner"); } },
      window: {
        openWorkspaceWindow() { opened.push("workspace"); return pending.promise; },
        openWorkshopWindow() { opened.push("workshop"); return pending.promise; },
      },
    };
    const opening = openDesktopFeature(feature, ports);
    assert.deepEqual(opened, [feature.id]);
    assert.equal(opening, pending.promise);
    const failure = new Error("save or open failed");
    pending.reject(failure);
    await assert.rejects(opening, error => error === failure);
  }
});

test("standalone trial opens only its native window and has only close/drag permissions", async () => {
  const feature = desktopFeatures.find(item => item.id === "meshTrial");
  assert.equal(feature.openMode, "native");
  assert.equal(feature.requiresEvents, false);
  assert.equal(feature.createController, undefined);
  const calls = [];
  const platform = { isTauriRuntime: false, tauriCall: async (...args) => calls.push(args) };
  const window = new Proxy({}, { get() { assert.fail("trial must not touch main pet state"); } });
  await openDesktopFeature(feature, { platform, window });
  assert.deepEqual(calls, []);
  platform.isTauriRuntime = true;
  await openDesktopFeature(feature, { platform, window });
  assert.deepEqual(calls, [["open_mesh_trial_window", {}]]);
  platform.tauriCall = async () => { throw new Error("native unavailable"); };
  await assert.rejects(openDesktopFeature(feature, { platform, window }), /native unavailable/);
  const cap = JSON.parse(readFileSync(new URL("../src-tauri/capabilities/mesh-trial.json", import.meta.url), "utf8"));
  assert.deepEqual(cap.windows, ["mesh-trial"]);
  assert.deepEqual(cap.permissions, ["core:window:allow-close", "core:window:allow-start-dragging"]);
  const mainCap = JSON.parse(readFileSync(new URL("../src-tauri/capabilities/default.json", import.meta.url), "utf8"));
  assert.equal(mainCap.windows.includes("mesh-trial"), false);
  const native = readFileSync(new URL("../src-tauri/src/pet_windows/mesh_trial.rs", import.meta.url), "utf8");
  for (const call of ["MESH_TRIAL_WINDOW_LOCK.lock().await", '.inner_size(420.0, 720.0)', ".transparent(true)", ".decorations(false)", ".resizable(true)", ".always_on_top(true)"]) assert.ok(native.includes(call), call);
  assert.equal(native.includes('"main"'), false);
  assert.deepEqual(checkDesktopFeatures(undefined, [{ ...feature, requiresEvents: true }]).filter(item => !item.ok).map(item => item.name), ["跨窗口事件"]);
});

test("removing the description removes both menus and the actual application bridge", async () => {
  const runtime = await loadPetRuntime();
  const apps = [];
  try {
    const { desktopFeatures: features } = await runtime.load("/src/desktop-features.js");
    const saved = features.splice(0);
    try {
      const inserted = [];
      const document = { querySelector: () => ({ before: button => inserted.push(button) }) };
      assert.deepEqual(mountFeatureMenu(document, "main", []), []);
      assert.deepEqual(mountFeatureMenu(document, "panel", []), []);
      assert.deepEqual(inserted, []);
      const env = createEnvironment({ ...mockBackend(), tauri: true });
      const app = runtime.createPetApplication({ ...env, bundledCharacterAssets: {} }); apps.push(app);
      await app.start(); await tick();
      assert.equal(env.nativeHandlers.has("gomoku:request"), false);
      assert.equal(app.controllers.gomoku, undefined);
    } finally { features.push(...saved); }
    const env = createEnvironment({ ...mockBackend(), tauri: true });
    const app = runtime.createPetApplication({ ...env, bundledCharacterAssets: {} }); apps.push(app);
    const start = app.start(); assert.equal(start, app.start());
    await start; await tick();
    assert.equal(env.nativeHandlers.has("gomoku:request"), true);
    assert.equal(typeof app.controllers.gomoku.registerBridge, "function");
    app.dispose(); await tick();
    assert.equal(env.nativeHandlers.has("gomoku:request"), false);
  } finally { for (const app of apps) app.dispose(); await runtime.close(); }
});
