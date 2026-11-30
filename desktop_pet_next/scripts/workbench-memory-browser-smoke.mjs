// Real Vue workbench HerMemoryView smoke test (isolated demo mode; no live backend or model).
import assert from 'node:assert/strict';
import { mkdir, rm } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');

const out = resolve('tmp/workbench-memory-smoke');
const savePreviewDir = process.env.AKANE_MEMORY_PREVIEW_DIR ? resolve(process.env.AKANE_MEMORY_PREVIEW_DIR) : '';

const server = await createServer({
  cacheDir: 'tmp/workbench-memory-smoke/vite-cache',
  optimizeDeps: { entries: ['src/workbench/main.ts'] },
  server: { host: '127.0.0.1', port: 0 },
});

let browser;
try {
  await server.listen();
  await mkdir(out, { recursive: true });
  if (savePreviewDir) await mkdir(savePreviewDir, { recursive: true });

  browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 860 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on('pageerror', (e) => {
    errors.push(e.message);
    console.error(e.message);
  });

  const baseUrl = server.resolvedUrls.local[0];
  await page.goto(`${baseUrl}workbench.html?demo=1&memory=1`, { waitUntil: 'domcontentloaded', timeout: 60000 });

  // Navigation rail shows 6 buttons and highlights Her Memory; session sidebar is hidden.
  const rail = page.getByRole('navigation', { name: '书桌功能导航' });
  await rail.waitFor();
  assert.equal(await rail.locator('.rail-button').count(), 6);
  const memBtn = rail.getByRole('button', { name: '她的记忆', exact: true });
  assert.equal(await memBtn.getAttribute('aria-current'), 'page');
  assert.equal(await page.locator('.session-sidebar').count(), 0);

  // Split-pane episodic journal renders newest card on the right with Chinese mood badges.
  await page.locator('.her-memory').waitFor();
  assert.equal(await page.locator('.hm-day-group').count(), 3);
  assert.ok((await page.locator('.hm-sheet-title').innerText()).includes('櫻ノ詩'));
  const moodTexts = await page.locator('.hm-sheet .hm-mood').allInnerTexts();
  assert.deepEqual(moodTexts, ['暖意', '安心', '小得意']);

  // Expand original dialogue excerpts on demand.
  const dialogueBtn = page.getByRole('button', { name: /翻看当时的几句原话/ });
  await dialogueBtn.click();
  await page.locator('.hm-utterance').first().waitFor();
  assert.equal(await page.locator('.hm-utterance').count(), 3);

  if (savePreviewDir) {
    // Capture Light Sage journal preview with wallpaper-like luminous canvas
    await page.evaluate(() => {
      document.documentElement.dataset.palette = 'sage';
      document.documentElement.dataset.theme = 'light';
    });
    await page.screenshot({ path: resolve(savePreviewDir, 'memory-journal-sage-light.png') });
  }

  // Month filter narrows to October, then resets.
  await page.getByRole('button', { name: '10 月', exact: true }).click();
  assert.equal(await page.locator('.hm-bookmark').count(), 1);
  assert.ok((await page.locator('.hm-sheet-title').innerText()).includes('白圣女'));
  await page.getByRole('button', { name: '全部近况', exact: true }).click();
  assert.equal(await page.locator('.hm-bookmark').count(), 4);

  // Mood filter narrows to cards with "欢喜", then resets cleanly.
  await page.locator('.hm-mood-filter').getByRole('button', { name: /欢喜/ }).click();
  assert.equal(await page.locator('.hm-bookmark').count(), 1);
  assert.ok((await page.locator('.hm-sheet-title').innerText()).includes('轻技能'));
  await page.locator('.hm-mood-filter').getByRole('button', { name: '全部情绪', exact: true }).click();
  assert.equal(await page.locator('.hm-bookmark').count(), 4);

  // Keyword search filters cards and clears cleanly.
  const searchInput = page.locator('.hm-search-input');
  await searchInput.fill('壁纸');
  await searchInput.press('Enter');
  await page.waitForFunction(() => document.querySelectorAll('.hm-bookmark').length === 3);
  await page.getByRole('button', { name: '清空搜索' }).click();
  await page.waitForFunction(() => document.querySelectorAll('.hm-bookmark').length === 4);

  // Switch to Semantic ("一直记得") gallery, verify open loops & trace back to episodic card.
  await page.getByRole('tab', { name: /一直记得/ }).click();
  await page.locator('.hm-sem-card').first().waitFor();
  assert.equal(await page.locator('.hm-sem-card').count(), 2);
  assert.ok(await page.locator('.hm-loops').first().isVisible());

  // Expand remaining stable facts on first card.
  const expandFacts = page.getByRole('button', { name: /展开其余/ }).first();
  await expandFacts.click();
  assert.equal(await page.locator('.hm-sem-card').first().locator('.hm-fact-list li').count(), 4);

  // Expand linked episodic cards and capture dark semantic gallery preview.
  await page.getByRole('button', { name: /追溯这几段回忆/ }).first().click();
  await page.locator('.hm-linked-item').first().waitFor();
  if (savePreviewDir) {
    await page.evaluate(() => {
      document.documentElement.dataset.palette = 'character';
      document.documentElement.dataset.theme = 'dark';
    });
    await page.screenshot({ path: resolve(savePreviewDir, 'memory-semantic-character-dark.png') });
  }

  // Jump from semantic linked card straight into episodic sheet.
  await page.locator('.hm-linked-item').nth(1).click();
  await page.locator('.hm-journal').waitFor();
  assert.ok((await page.locator('.hm-sheet-title').innerText()).includes('深夜台灯'));

  // Responsive narrow viewport (480px) switches cleanly between list and reading sheet without horizontal overflow.
  await page.setViewportSize({ width: 480, height: 820 });
  await page.getByRole('button', { name: /返回手账目录/ }).click();
  assert.equal(await page.locator('.hm-rail-col').isVisible(), true);
  assert.equal(await page.locator('.hm-sheet-col').isVisible(), false);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflow <= 2, `narrow viewport should not overflow horizontally, got ${overflow}px`);

  // Re-open the active card and verify "聊起这段" returns to chat, attaches a memory chip without forcing template text, and sends with badge.
  await page.setViewportSize({ width: 1440, height: 860 });
  await page.locator('.hm-sheet .hm-recall-btn').click();
  const composerBox = page.locator('.composer textarea');
  await composerBox.waitFor();
  assert.equal(await composerBox.inputValue(), '');
  const memoryChip = page.locator('.composer-memory-tag');
  await memoryChip.waitFor();
  assert.ok((await memoryChip.innerText()).includes('深夜台灯'));
  assert.equal(await page.locator('.her-memory').count(), 0);
  await composerBox.fill('那晚真的好暖呀');
  await composerBox.press('Enter');
  await page.locator('.user-memory-tag').last().waitFor();
  assert.ok((await page.locator('.user-memory-tag').last().innerText()).includes('深夜台灯'));
  assert.equal(await page.locator('.composer-memory-tag').count(), 0);

  assert.deepEqual(errors, []);
  console.log('workbench-memory-browser-smoke: ok');
} finally {
  if (browser) await browser.close();
  await server.close();
  await rm(out, { recursive: true, force: true }).catch(() => {});
}
