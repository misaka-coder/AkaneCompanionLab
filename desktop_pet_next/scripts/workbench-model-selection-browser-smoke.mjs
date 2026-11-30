// Real SFC / DOM, isolated injected API. Does not connect to real conversations or providers.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('tmp/workbench-model-selection');
const server = await createServer({ cacheDir: `${output}/vite-cache`, optimizeDeps: { entries: ['src/workbench/main.ts'] }, server: { host: '127.0.0.1', port: 0 }, plugins: [{
  name: 'model-selection-smoke',
  resolveId(id) { if (id === '/__model_deps.js') return '\0model-deps'; },
  load(id) { if (id === '\0model-deps') return `
    export { createApp, h, reactive, markRaw } from 'vue';
    export { default as ModelSelector } from '/src/workbench/conversation/ModelSelector.vue';
    import '/src/workbench/ui/workbench.css'; import '/src/workbench/ui/appearance.css';
  `; },
  configureServer(server) { server.middlewares.use('/__model_smoke', (_req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<!doctype html><html data-theme="light" data-palette="character"><head><meta charset="utf-8"></head><body><div id="fixture"></div><script type="module" src="/@vite/client"></script></body></html>');
  }); },
}] });
let browser;
try {
  await mkdir(output, { recursive: true }); await server.listen();
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1100, height: 900 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(15000); const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto(`${server.resolvedUrls.local[0]}__model_smoke`, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.evaluate(async () => {
    const { createApp, h, reactive, markRaw, ModelSelector } = await import('/__model_deps.js');
    const server = { ok: true, agent_id: 'a', revision: 1, override_model: '', default_model: 'provider-default', effective_model: 'provider-default', route_mode: 'inherited', applies_to: 'new_runs' };
    window.calls = []; window.snapshotFails = false; window.optionsFail = false; window.saveUnknown = false; window.delaySave = false;
    window.api = markRaw({
      async snapshot() { window.calls.push('read'); if (window.snapshotFails) throw { code: 'read_timeout' }; return { ...server, agent_id: window.fixture.session.id }; },
      async options() { window.calls.push('options'); if (window.optionsFail) throw { code: 'workbench_models_fetch_failed' }; return { ok: true, models: ['provider-one', 'provider-two'], candidate_ref: 'real-fixture-ref' }; },
      async select(input) { window.calls.push(input); if (window.rejectSave) throw { code: 'workbench_model_revision_conflict', outcome: 'rejected' }; if (window.delaySave) await new Promise(resolve => window.finishSave = resolve);
        Object.assign(server, { revision: server.revision + 1, override_model: input.model, effective_model: input.model || server.default_model });
        if (window.saveUnknown) throw { code: 'network_error', outcome: 'unknown' }; return { ...server }; },
    });
    window.fixture = reactive({ session: { id: 'a', kind: 'agent', model: 'last-run-model', status: 'running' }, scopeKey: 'scope-a', demo: false });
    createApp({ render: () => h('main', { class: 'workbench', style: 'height:100vh;display:flex;flex-wrap:nowrap;justify-content:flex-end;align-items:flex-end;padding:30px;box-sizing:border-box;' }, [
      h(ModelSelector, { ...window.fixture, api: window.api, onSettings: () => window.calls.push('settings') }),
    ]) }).mount('#fixture');
  });
  const trigger = page.getByRole('button', { name: '模型与切换设置' });
  const reload = page.getByRole('button', { name: '重新加载' });
  const option = name => page.getByRole('button', { name, exact: true });
  await trigger.click(); await option('provider-one').waitFor();
  assert.deepEqual(await page.evaluate(() => window.calls), ['read', 'options']);
  assert.match(await page.locator('.model-option[aria-pressed="true"]').innerText(), /跟随默认/);
  await page.screenshot({ path: `${output}/list.png` });
  await page.getByRole('searchbox', { name: '搜索模型' }).fill('TWO');
  assert.equal(await option('provider-one').count(), 0);
  assert.equal(await option('provider-two').count(), 1);
  await page.getByRole('searchbox', { name: '搜索模型' }).fill('no-such-model');
  await page.getByText('没有匹配的模型').waitFor();
  await page.getByRole('searchbox', { name: '搜索模型' }).fill('');
  await page.evaluate(() => window.delaySave = true); await option('provider-one').click();
  assert.equal(await option('provider-two').isDisabled(), true);
  assert.equal(await page.locator('.model-option[aria-pressed="true"]').count(), 1);
  assert.match(await page.locator('.model-option[aria-pressed="true"]').innerText(), /跟随默认/);
  await page.evaluate(() => window.finishSave());
  await page.waitForFunction(() => !document.querySelector('.model-popover'));
  assert.match(await trigger.innerText(), /provider-one/);
  assert.equal(await page.evaluate(() => window.fixture.session.model), 'last-run-model');
  assert.deepEqual(await page.evaluate(() => window.calls.filter(x => typeof x === 'object')), [{ model: 'provider-one', expected_revision: 1, candidate_ref: 'real-fixture-ref' }]);
  await page.evaluate(() => { window.rejectSave = true; window.delaySave = false; });
  await trigger.click(); await option('provider-two').click();
  await page.getByRole('alert').filter({ hasText: 'workbench_model_revision_conflict' }).waitFor();
  assert.equal(await page.locator('.model-popover').count(), 1);
  assert.match(await trigger.innerText(), /provider-one/);
  assert.equal(await option('provider-two').count(), 0, 'rejected candidate ticket is discarded');
  await page.evaluate(() => { window.rejectSave = false; });
  await trigger.click();
  await page.evaluate(() => { window.optionsFail = true; window.delaySave = false; });
  await trigger.click(); await page.getByRole('alert').filter({ hasText: '候选读取失败' }).waitFor();
  assert.equal(await option('provider-two').count(), 0);
  assert.match(await trigger.innerText(), /provider-one/);
  await page.evaluate(() => { window.optionsFail = false; window.saveUnknown = true; window.snapshotFails = true; });
  // A failed snapshot does not permit candidate selection; recover explicitly first.
  await reload.click(); await page.getByRole('alert').filter({ hasText: '读取失败' }).waitFor();
  await page.evaluate(() => window.snapshotFails = false); await reload.click();
  await option('provider-two').waitFor();
  await page.evaluate(() => window.snapshotFails = true); await option('provider-two').click();
  await page.getByText('结果仍未知', { exact: false }).waitFor();
  assert.equal(await page.locator('.model-popover').count(), 1);
  await page.evaluate(() => window.snapshotFails = false); await reload.click();
  await page.waitForFunction(() => document.querySelector('.model-option[aria-pressed="true"]')?.textContent.includes('provider-two'));
  assert.equal(await page.evaluate(() => window.calls.filter(x => typeof x === 'object').length), 3, 'one confirmed, one rejected, one unknown; no replay');
  assert.equal(await page.locator('.model-popover').count(), 1, 'GET reconciliation does not pretend POST succeeded');
  await page.screenshot({ path: `${output}/light.png` });
  await page.evaluate(() => document.documentElement.dataset.theme = 'dark'); await page.screenshot({ path: `${output}/dark.png` });
  await page.setViewportSize({ width: 420, height: 820 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  const bounds = await page.locator('.model-popover').boundingBox(); assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 420);
  await page.screenshot({ path: `${output}/narrow.png` });
  await page.evaluate(() => { window.saveUnknown = false; window.optionsFail = true; });
  await reload.click(); await page.getByRole('alert').filter({ hasText: '候选读取失败' }).waitFor();
  await page.getByRole('button', { name: /跟随默认 动态继承/ }).click();
  await page.waitForFunction(() => !document.querySelector('.model-popover'));
  assert.deepEqual(await page.evaluate(() => window.calls.filter(x => typeof x === 'object').at(-1)), { model: '', expected_revision: 3 });
  await page.evaluate(() => { window.optionsFail = false; window.delaySave = true; });
  await trigger.click(); await option('provider-one').click();
  await page.evaluate(() => window.fixture.scopeKey = 'scope-b');
  assert.equal(await page.locator('.model-popover').count(), 0, 'identity switch closes stale popover');
  await trigger.click(); await option('provider-two').waitFor();
  await page.evaluate(() => window.finishSave());
  await page.waitForTimeout(100);
  assert.equal(await page.locator('.model-popover').count(), 1, 'old save cannot close a newly opened scope');
  assert.match(await trigger.innerText(), /跟随默认/, 'old save cannot overwrite new scope snapshot');
  await page.evaluate(() => { window.fixture.demo = true; window.calls = []; }); await trigger.click();
  assert.deepEqual(await page.evaluate(() => window.calls), []); assert.equal(await page.getByRole('button', { name: '打开模型配置…' }).isDisabled(), true);
  await page.evaluate(() => { window.fixture.demo = false; window.fixture.session.kind = 'character'; });
  await trigger.click(); await page.getByRole('button', { name: '打开模型配置…' }).click();
  assert.deepEqual(await page.evaluate(() => window.calls), ['settings']);
  assert.deepEqual(errors, []); console.log('model selection browser smoke passed: automatic candidates, searchable click-to-save CAS, no optimistic check, failed candidates, unknown GET recovery, dynamic default, busy run telemetry, scope, demo, character, light/dark/narrow');
} finally { await browser?.close(); await server.close(); }
