// Actual menu DOM and controllers; only native transport is replaced here.
import assert from "node:assert/strict";
import { readFile, mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { createServer } from "vite";
import { desktopFeatures } from "../src/desktop-features.js";

const ordinaryWindows = desktopFeatures.filter(feature => feature.windowKind === "standard");

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || "playwright");
const html = (await readFile(new URL("../index.html", import.meta.url), "utf8"))
  .replace('<script type="module" src="/src/main.js"></script>', "")
  .replace("</head>", '<link rel="stylesheet" href="/src/styles.css?direct"></head>');
const server = await createServer({ server: { host: "127.0.0.1", port: 0, hmr: false }, plugins: [{
  name: "isolated-feature-menu",
  configureServer(instance) {
    instance.middlewares.use((request, response, next) => {
      if (request.url !== "/feature-smoke.html") return next();
      response.setHeader("Content-Type", "text/html; charset=utf-8"); response.end(html);
    });
  },
}] });
let browser;
try {
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 420, height: 680 } });
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => new URL(route.request().url()).origin === new URL(origin).origin ? route.continue() : route.abort());
  await page.goto(origin + "feature-smoke.html");
  await page.evaluate(async () => {
    const { createPetApplication } = await import("/src/pet/application.js");
    const calls = [], listeners = new Map();
    const platform = {
      window, document, navigator, isTauriRuntime: true, appWindow: null,
      backendFetch: async () => new Response("{}"), invoke: async command => { calls.push(command); return null; },
      tauriCall: async command => calls.push(command),
      emit: async () => {}, emitTo: async () => {},
      listen: async (event, callback) => { listeners.set(event, callback); return () => listeners.delete(event); },
    };
    const make = () => createPetApplication({ platform, bundledCharacterAssets: {} });
    const app = make(); app.controllers.ui.bindUi();
    await app.controllers.panel.registerPanelBridge();
    window.fixture = { app, make, calls, listeners, platform };
  });
  assert.equal(await page.locator("#open-gomoku").count(), 1);
  assert.equal(await page.locator("#open-gomoku").textContent(), "五子棋");
  await page.locator("#open-gomoku").evaluate(button => { button.click(); button.click(); });
  assert.deepEqual(await page.evaluate(() => window.fixture.calls), ["open_gomoku_window", "open_gomoku_window"]);
  await page.evaluate(() => window.fixture.listeners.get("panel:action")({ payload: { action: "open-gomoku" } }));
  assert.equal(await page.evaluate(() => window.fixture.calls.length), 3);
  await page.evaluate(async () => {
    window.fixture.app.dispose();
    window.fixture.app = window.fixture.make(); window.fixture.app.controllers.ui.bindUi();
    await window.fixture.app.controllers.panel.registerPanelBridge();
  });
  assert.equal(await page.locator("#open-gomoku").count(), 1);
  await page.locator("#open-gomoku").evaluate(button => button.click());
  assert.equal(await page.evaluate(() => window.fixture.calls.length), 4);
  for (const feature of ordinaryWindows) {
    assert.equal(await page.locator(`#open-${feature.id}`).count(), 1);
    assert.equal(await page.locator(`#open-${feature.id}`).textContent(), feature.menus.main.label);
    await page.evaluate(() => { window.fixture.calls.length = 0; });
    await page.locator(`#open-${feature.id}`).evaluate(button => button.click());
    await page.waitForFunction(command => window.fixture.calls.includes(command), feature.command);
    const opening = await page.evaluate(() => window.fixture.calls);
    if (feature.openMode === "native") assert.deepEqual(opening, [feature.command]);
    else {
      assert.ok(opening.indexOf("save_pet_state") >= 0);
      assert.ok(opening.indexOf("save_pet_state") < opening.indexOf(feature.command));
    }
    await page.evaluate(action => window.fixture.listeners.get("panel:action")({ payload: { action } }), `open-${feature.id}`);
    await page.waitForFunction(command => window.fixture.calls.filter(value => value === command).length === 2, feature.command);
  }
  await page.evaluate(() => window.fixture.app.dispose());
  assert.equal(await page.locator("#open-gomoku").count(), 0);
  for (const feature of ordinaryWindows) assert.equal(await page.locator(`#open-${feature.id}`).count(), 0);

  // Real panel.js / @tauri API imports and click handlers, no live backend.
  await page.addInitScript(() => {
    let next = 0;
    window.panelCalls = [];
    window.__TAURI_INTERNALS__ = {
      metadata: { currentWindow: { label: "panel" } },
      transformCallback: () => ++next, unregisterCallback() {},
      invoke: async (command, args) => {
        window.panelCalls.push({ command, args });
        if (command === "load_pet_state" || command === "get_client_launch_binding") return { instanceId: "fixture", boundBotId: "fixture", backendUrl: "http://127.0.0.1:9" };
        if (command === "plugin:http|fetch") throw new Error("offline fixture");
        return null;
      },
    };
  });
  await page.goto(origin + "panel.html");
  await page.locator("#btn-gomoku").waitFor();
  assert.equal(await page.locator("#btn-gomoku").count(), 1);
  assert.equal(await page.locator("#btn-gomoku").getAttribute("title"), "和伴侣下五子棋");
  await page.locator("#btn-gomoku").click();
  await page.waitForFunction(() => window.panelCalls.some(call => call.command === "open_gomoku_window"));
  assert.equal(await page.evaluate(() => window.panelCalls.filter(call => call.command === "open_gomoku_window").length), 1);
  assert.equal(await page.evaluate(() => window.panelCalls.some(call => call.command === "plugin:event|emit_to" && call.args.payload?.action === "open-gomoku")), true);
  for (const feature of ordinaryWindows) {
    const button = page.locator(`#btn-${feature.id}`);
    assert.equal(await button.count(), 1);
    assert.equal((await button.textContent()).trim(), feature.menus.panel.label);
    await button.click();
    await page.waitForFunction(command => window.panelCalls.some(call => call.command === command), feature.command);
    assert.equal(await page.evaluate(action => window.panelCalls.some(call => call.command === "plugin:event|emit_to" && call.args.payload?.action === action), `open-${feature.id}`), true);
    const box = await button.boundingBox();
    assert.ok(box.width > 40 && box.x >= 0 && box.x + box.width <= 420 && box.y >= 0 && box.y + box.height <= 680);
  }
  const box = await page.locator("#btn-gomoku").boundingBox();
  assert.ok(box.width > 40 && box.x >= 0 && box.x + box.width <= 420);
  assert.deepEqual(errors, []);
  if (process.env.AKANE_FEATURE_SMOKE_OUTPUT) {
    await mkdir(process.env.AKANE_FEATURE_SMOKE_OUTPUT, { recursive: true });
    await page.screenshot({ path: resolve(process.env.AKANE_FEATURE_SMOKE_OUTPUT, "panel.png"), fullPage: true });
  }
  console.log("desktop feature browser: main/panel production DOM, duplicate opening, disposal/re-entry, native command/event payload and narrow layout passed");
} finally { await browser?.close(); await server.close(); }
