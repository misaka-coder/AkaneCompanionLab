// Real main-window DOM/controllers; only native IO is replaced. No live backend or browser opens.
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({ server: { host: '127.0.0.1', port: 0, hmr: false } });
let browser;
try {
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 700, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/src/main.js', route => route.fulfill({ contentType: 'text/javascript', body: `
    import { createPetApplication } from '/src/pet/application.js';
    import '/src/styles.css';
    const fixture = window.effects = { calls: [], saves: [], receipts: [], fail: true, hold: false };
    const platform = {
      window, document, navigator, isTauriRuntime: true,
      async invoke(command, args) {
        fixture.calls.push({ command, args });
        if (command === 'set_hit_test_enabled') {
          if (fixture.hold) await new Promise(resolve => { fixture.release = resolve; });
          if (fixture.fail) throw new Error('fixture native rejected');
        }
        return null; // Rust unit result is null on success.
      },
      async tauriCall(command, args) { try { return await this.invoke(command, args); } catch { return null; } },
      emit: async (event, payload) => fixture.receipts.push({ event, payload }), emitTo: async () => {},
      listen: async () => () => {}, convertFileSrc: x => x,
      backendFetch: async () => { throw new Error('fixture forbids backend IO'); }
    };
    const app = fixture.app = createPetApplication({ platform, bundledCharacterAssets: {} });
    Object.assign(app.state, app.controllers.persistence.normalizeState({ hitTestEnabled: false, voiceEnabled: false }));
    Object.defineProperty(app.controllers.persistence, 'scheduleSave', { configurable: true, value: () => fixture.saves.push(app.state.hitTestEnabled) });
    app.controllers.ui.bindUi();
    app.controllers.window.updateMenuLabels();
    document.querySelector('#debug-menu').hidden = false;
    // These retained main-window debug controls are normally hidden: expose
    // them only in the fixture to exercise the real click -> window controller.
    document.querySelector('.embedded-settings').hidden = false;
    fixture.ready = true;
  ` }));
  await page.goto(origin);
  await page.waitForFunction(() => window.effects?.ready);
  const toggle = page.locator('#hit-test-toggle');
  await toggle.click();
  await page.waitForFunction(() => document.querySelector('#runtime-status').textContent.includes('点击区域设置失败'));
  assert.equal(await toggle.textContent(), 'Hit-Test: off');
  assert.deepEqual(await page.evaluate(() => effects.saves), []);
  await page.evaluate(() => { effects.fail = false; effects.hold = true; });
  await toggle.click();
  await page.waitForFunction(() => Boolean(effects.release));
  assert.equal(await toggle.textContent(), 'Hit-Test: off');
  assert.deepEqual(await page.evaluate(() => effects.saves), []);
  await page.evaluate(() => { effects.hold = false; effects.release(); });
  await page.waitForFunction(() => document.querySelector('#hit-test-toggle').textContent === 'Hit-Test: on');
  assert.deepEqual(await page.evaluate(() => effects.saves), [true]);
  // Close/reopen the existing menu, without optimistic state leaking back in.
  await page.evaluate(() => { effects.app.controllers.window.closeMenu(); document.querySelector('#debug-menu').hidden = false; });
  assert.equal(await toggle.textContent(), 'Hit-Test: on');
  const receipt = await page.evaluate(async () => {
    effects.fail = true;
    return effects.app.controllers.settings.handleSettingsCommand({ command: 'setHitTestEnabled', value: false, operationId: 'browser-failed-setting' });
  });
  assert.equal(receipt.ok, false);
  assert.equal(receipt.status, 'failed');
  assert.equal(await toggle.textContent(), 'Hit-Test: on');
  const opened = await page.evaluate(async () => {
    const event = { type: 'browser_open_requested', url: 'https://example.com/' };
    const { attachments, bubble } = effects.app.controllers;
    await attachments.handleBrowserOpenEvent(event, 'turn:1');
    bubble.renderPayload({ tool_events: [{ ...event }] }, { turnToken: 1 });
    await attachments.handleBrowserOpenEvent(event, 'turn:2');
    bubble.renderPayload({ tool_events: [event] }, { source: 'restore', turnToken: 3 });
    return effects.calls.filter(x => x.command === 'open_external_url').length;
  });
  assert.equal(opened, 2);
  assert.match(await page.locator('#runtime-status').textContent(), /已打开网页/);
  await page.evaluate(() => effects.app.dispose());
  assert.deepEqual(errors, []);
  console.log('pet-native-effects browser smoke passed: failed/slow writes, menu reentry, explicit receipt, per-turn browser replay protection');
} finally {
  await browser?.close();
  await server.close();
}
