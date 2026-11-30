// Opt-in: own temporary instance/WebView only; default graphics, refused backend.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve, dirname, basename } from "node:path";
import { desktopFeatures } from "../src/desktop-features.js";
import { createServer } from "node:net";
import { setTimeout as delay } from "node:timers/promises";

if (!process.env.AKANE_NATIVE_UI_EXE) throw new Error("Set AKANE_NATIVE_UI_EXE to the built release EXE");
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || "playwright");
const root = await mkdtemp(resolve(tmpdir(), "akane-feature-native-"));
const socket = createServer();
await new Promise(resolve => socket.listen(0, "127.0.0.1", resolve));
const port = socket.address().port;
await new Promise(resolve => socket.close(resolve));
const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^(AKANE_|COMPANION_|WEBVIEW2_)/.test(key)));
Object.assign(env, { AKANE_DATA_ROOT: root, AKANE_INSTANCE_ID: "feature-isolated", AKANE_BOUND_BOT_ID: "feature-isolated",
  AKANE_BACKEND_URL: "http://127.0.0.1:9", AKANE_DESKTOP_EXECUTOR_EXTERNAL: "1", AKANE_DESKTOP_DEVICE_TOKEN: "",
  WEBVIEW2_USER_DATA_FOLDER: resolve(root, "webview"), WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${port}` });
let child, browser;
const until = async probe => {
  const deadline = Date.now() + 45000;
  while (Date.now() < deadline) { const value = await probe(); if (value) return value; await delay(100); }
  throw new Error("isolated native window timed out");
};
try {
  child = spawn(process.env.AKANE_NATIVE_UI_EXE, [], { env, stdio: "ignore", windowsHide: true });
  await until(async () => { try { return (await fetch(`http://127.0.0.1:${port}/json/version`)).ok; } catch { return false; } });
  browser = await chromium.connectOverCDP(`http://127.0.0.1:${port}`);
  const pages = () => browser.contexts().flatMap(context => context.pages());
  const main = await until(() => pages().find(page => page.url().endsWith("/") || page.url().endsWith("index.html")));
  for (const feature of desktopFeatures) {
    await main.waitForFunction(id => document.querySelector(`#open-${id}`), feature.id);
    const open = () => main.evaluate(command => window.__TAURI_INTERNALS__.invoke(command, {}), feature.command);
    const findWindow = () => pages().find(page => page.url().endsWith(`/${feature.page}`));
    const close = async page => {
      try {
        await page.evaluate(label => window.__TAURI_INTERNALS__.invoke("plugin:window|close", { label }), feature.window);
      } catch (error) {
        // The native close may destroy the WebView before its RPC ack returns.
        if (!page.isClosed()) throw error;
      }
    };
    await open();
    let secondary = await until(findWindow);
    await secondary.waitForLoadState("domcontentloaded");
    assert.equal(await secondary.evaluate(() => window.__TAURI_INTERNALS__.metadata.currentWindow.label), feature.window);
    await open(); await open();
    assert.equal(pages().filter(page => page.url().endsWith(`/${feature.page}`)).length, 1);
    await close(secondary); await until(() => secondary.isClosed());
    const previous = secondary;
    await open();
    secondary = await until(() => {
      const current = findWindow();
      return current && current !== previous ? current : null;
    });
    await secondary.waitForLoadState("domcontentloaded");
    if (feature.createController) {
      await secondary.locator("#board-grid").waitFor();
      // The game's actual event sides retain their real native permissions.
      await secondary.evaluate(async label => {
        const api = window.__TAURI_INTERNALS__;
        const handler = api.transformCallback(() => {});
        const eventId = await api.invoke("plugin:event|listen", { event: `${label}:state`, target: { kind: "Any" }, handler });
        await api.invoke("plugin:event|emit_to", { target: { kind: "AnyLabel", label: "main" }, event: `${label}:request`, payload: { requestId: "native-isolated", action: "connect" } });
        await api.invoke("plugin:event|unlisten", { event: `${label}:state`, eventId });
      }, feature.window);
    }
    await close(secondary); await until(() => secondary.isClosed());
  }
  console.log(`native isolated Tauri: ${desktopFeatures.map(feature => feature.id).join(", ")}; explicit commands, correct pages/labels, repeat-open singleton, close/reopen and game event capabilities passed; backend remains refused`);
} finally {
  // CDP disconnect alone would leave the native UI alive. Kill only our own tree.
  if (child?.pid) {
    const stop = spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore", windowsHide: true });
    await new Promise(resolve => stop.once("exit", resolve));
    await delay(500);
  }
  await browser?.close().catch(() => {});
  assert.equal(dirname(root), resolve(tmpdir()));
  assert.ok(basename(root).startsWith("akane-feature-native-"));
  await rm(root, { recursive: true, force: true, maxRetries: 8, retryDelay: 300 });
}
