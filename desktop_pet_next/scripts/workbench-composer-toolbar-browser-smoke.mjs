// Real Vue composer in an isolated Vite preview; no production backend/config writes.
import assert from 'node:assert/strict';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({ server: { host: '127.0.0.1', port: 0 } });
let browser;
try {
  await server.listen();
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 }, reducedMotion: 'reduce' });
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto(server.resolvedUrls.local[0] + 'workbench.html?demo=1');
  await page.getByRole('textbox', { name: '消息内容' }).waitFor();
  const toolbar = page.locator('.composer-toolbar');
  assert.equal(await toolbar.locator('.usage-summary').count(), 1);
  assert.equal(await toolbar.locator('.model-control').count(), 1);
  assert.equal(await page.locator('.composer-footer').count(), 0);
  assert.match(await toolbar.locator('.usage-summary summary').innerText(), /tokens.*示例/);
  await toolbar.locator('.usage-summary summary').click();
  assert.match(await toolbar.locator('.usage-popover').innerText(), /非真实用量/);
  await toolbar.locator('.usage-summary summary').click();
  await page.getByRole('button', { name: '模型与切换设置', exact: true }).click();
  assert.equal(await page.getByRole('button', { name: '打开模型配置…', exact: true }).isDisabled(), true);
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('.model-popover').count(), 0);
  // Verify the new lower row is in the input box and before the send control.
  const bounds = await toolbar.evaluate(el => {
    const model = el.querySelector('.model-control').getBoundingClientRect();
    const usage = el.querySelector('.usage-summary').getBoundingClientRect();
    const send = el.querySelector('.send-button').getBoundingClientRect();
    return { ordered: usage.right <= model.left + 1 && model.right <= send.left + 1, sameRow: Math.abs(model.y - send.y) < 8 };
  });
  assert.ok(bounds.ordered && bounds.sameRow);
  for (const width of [900, 760, 600]) {
    await page.setViewportSize({ width, height: 900 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole('button', { name: '模型与切换设置', exact: true }).click();
    const rect = await page.locator('.model-popover').boundingBox();
    assert.ok(rect && rect.x >= 0 && rect.x + rect.width <= width);
    await page.keyboard.press('Escape');
  }
  assert.deepEqual(errors, []);
  console.log('PASS composer actual Vue: inline compact tokens/model/send, honest demo menu, Escape close, 600–1400px no overflow. No backend/config writes.');
} finally { await browser?.close(); await server.close(); }
