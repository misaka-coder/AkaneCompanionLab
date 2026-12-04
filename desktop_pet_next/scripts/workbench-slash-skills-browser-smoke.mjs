// Real Vue workbench `/` skill picker, inline pills, backspace removal, and user message badges.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const captureDir = process.env.AKANE_CAPTURE_DIR ? resolve(process.env.AKANE_CAPTURE_DIR) : '';
const server = await createServer({
  optimizeDeps: { entries: ['src/workbench/main.ts'] },
  server: { host: '127.0.0.1', port: 0 },
});
let browser;

try {
  if (captureDir) await mkdir(captureDir, { recursive: true });
  await server.listen();
  browser = await chromium.launch({
    channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge',
    headless: true,
  });
  const page = await browser.newPage({
    viewport: { width: 1280, height: 860 },
    reducedMotion: 'reduce',
  });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));

  await page.goto(server.resolvedUrls.local[0] + 'workbench.html?demo=1', {
    waitUntil: 'domcontentloaded',
    timeout: 60000,
  });
  const textbox = page.getByRole('textbox', { name: '消息内容' });
  await textbox.waitFor();

  // 1. Paths and URLs must NOT trigger the slash skill popover.
  await textbox.fill('查看 https://example.com/skills 和 src/app.ts');
  await page.waitForTimeout(80);
  assert.equal(await page.locator('.composer-skill-popover').count(), 0, 'URL/path must not open skill popover');

  // 2. Typing `/` opens the frosted skill popover; typing `draw` filters to `draw-cecilia`.
  await textbox.fill('');
  await textbox.type('/draw');
  const popover = page.locator('.composer-skill-popover');
  await popover.waitFor();
  assert.equal(await popover.locator('.composer-skill-option').count(), 1);
  assert.match(await popover.locator('.composer-skill-option').first().innerText(), /draw-cecilia/);

  // Capture open popover in light & dark sage/character themes when requested.
  if (captureDir) {
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'light';
      document.documentElement.dataset.palette = 'sage';
    });
    await page.waitForTimeout(80);
    await page.screenshot({ path: resolve(captureDir, 'slash-popover-sage-light.png') });
  }

  // 3. Pressing Enter selects the skill, strips `/draw`, and keeps focus in the textarea.
  await page.keyboard.press('Enter');
  assert.equal(await popover.count(), 0);
  assert.equal(await textbox.inputValue(), '');
  assert.equal(await page.locator('.composer-skill-tag').count(), 1);
  assert.match(await page.locator('.composer-skill-tag').first().innerText(), /draw-cecilia/);

  // 4. Backspace at caret 0 removes the trailing skill pill immediately.
  await page.keyboard.press('Backspace');
  assert.equal(await page.locator('.composer-skill-tag').count(), 0);

  // 5. Toolbar button opens the full list; selecting two skills and sending renders badges in UserMessage.
  await page.getByRole('button', { name: '预载技能' }).click();
  await popover.waitFor();
  await popover.locator('.composer-skill-option', { hasText: 'draw-cecilia' }).click();
  await page.getByRole('button', { name: '预载技能' }).click();
  await popover.waitFor();
  await popover.locator('.composer-skill-option', { hasText: 'coding-project' }).click();
  assert.equal(await page.locator('.composer-skill-tag').count(), 2);

  await textbox.fill('帮我画一张白圣女并在页面里做个小卡片');
  if (captureDir) {
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'dark';
      document.documentElement.dataset.palette = 'character';
    });
    await page.waitForTimeout(80);
    await page.screenshot({ path: resolve(captureDir, 'composer-selected-character-dark.png') });
  }

  await page.keyboard.press('Enter');
  assert.equal(await page.locator('.composer-skill-tag').count(), 0, 'selected skills clear on send');
  const latestBubble = page.locator('.user-message-bubble').last();
  await latestBubble.locator('.user-skill-tags').waitFor();
  const badges = await latestBubble.locator('.user-skill-tag').allInnerTexts();
  assert.deepEqual(badges.map((s) => s.trim()), ['draw-cecilia', 'coding-project']);

  if (captureDir) {
    await page.evaluate(() => {
      document.documentElement.dataset.theme = 'light';
      document.documentElement.dataset.palette = 'sage';
    });
    await page.waitForTimeout(80);
    await page.screenshot({ path: resolve(captureDir, 'sent-message-badges-sage-light.png') });
  }

  // 6. Verify popover fits cleanly across palettes, themes, and narrow (480px) viewport.
  for (const width of [1280, 480]) {
    await page.setViewportSize({ width, height: 820 });
    if (width <= 700) {
      const toggleSidebar = page.getByRole('button', { name: '切换会话侧栏' });
      if ((await toggleSidebar.getAttribute('aria-expanded')) === 'true') {
        await toggleSidebar.click();
      }
    }
    for (const [theme, palette] of [
      ['light', 'character'],
      ['dark', 'character'],
      ['light', 'sage'],
      ['dark', 'blue'],
      ['light', 'rose'],
    ]) {
      await page.evaluate(([t, p]) => {
        document.documentElement.dataset.theme = t;
        document.documentElement.dataset.palette = p;
      }, [theme, palette]);
      await page.getByRole('button', { name: '预载技能' }).click();
      await popover.waitFor();
      const rect = await popover.boundingBox();
      assert.ok(rect && rect.x >= 0 && rect.x + rect.width <= width + 1, `popover overflow at ${width}px ${theme}/${palette}`);
      await page.keyboard.press('Escape');
      assert.equal(await popover.count(), 0);
    }
  }

  // 7. Verify `@` quick memory picker: ignore email, filter/select/backspace, tab switch, send badge, and narrow fit.
  await page.setViewportSize({ width: 1280, height: 860 });
  await textbox.fill('联系 alice@example.com 看看');
  await page.waitForTimeout(80);
  assert.equal(await page.locator('.composer-memory-popover').count(), 0, 'email must not open memory popover');

  await textbox.fill('');
  await textbox.type('@手账');
  const memoryPopover = page.locator('.composer-memory-popover');
  await memoryPopover.waitFor();
  await page.waitForFunction(
    () => document.querySelectorAll('.composer-memory-popover .composer-memory-option').length === 1,
  );
  assert.match(await memoryPopover.locator('.composer-memory-option').first().innerText(), /时光手账/);

  await page.keyboard.press('Enter');
  assert.equal(await memoryPopover.count(), 0);
  assert.equal(await textbox.inputValue(), '');
  assert.equal(await page.locator('.composer-memory-tag').count(), 1);
  assert.match(await page.locator('.composer-memory-tag').first().innerText(), /时光手账/);

  // Backspace at caret 0 removes the trailing memory bookmark chip.
  await page.keyboard.press('Backspace');
  assert.equal(await page.locator('.composer-memory-tag').count(), 0);

  // Toolbar bookmark button opens memory picker; switch between 时光 and 一直记得 and attach 2 bookmarks.
  await page.getByRole('button', { name: '引用回忆' }).click();
  await memoryPopover.waitFor();
  await memoryPopover.locator('.composer-memory-option').first().click();
  assert.equal(await page.locator('.composer-memory-tag').count(), 1);

  await page.getByRole('button', { name: '引用回忆' }).click();
  await memoryPopover.waitFor();
  await memoryPopover.getByRole('tab', { name: '一直记得' }).click();
  await page.waitForFunction(
    () => document.querySelectorAll('.composer-memory-popover .composer-memory-option').length >= 1,
  );
  await memoryPopover.locator('.composer-memory-option').first().click();
  assert.equal(await page.locator('.composer-memory-tag').count(), 2);

  // Narrow viewport fit for `@` memory popover.
  await page.setViewportSize({ width: 480, height: 820 });
  await page.getByRole('button', { name: '引用回忆' }).click();
  await memoryPopover.waitFor();
  const memRect = await memoryPopover.boundingBox();
  assert.ok(memRect && memRect.x >= 0 && memRect.x + memRect.width <= 481, 'memory popover overflow at 480px');
  await page.keyboard.press('Escape');
  assert.equal(await memoryPopover.count(), 0);

  // Sending clears memory chips and shows memory badges on the user bubble.
  await page.setViewportSize({ width: 1280, height: 860 });
  await textbox.fill('顺着这两段回忆继续聊聊吧');
  await page.keyboard.press('Enter');
  assert.equal(await page.locator('.composer-memory-tag').count(), 0, 'selected memories clear on send');
  const latestMemBubble = page.locator('.user-message-bubble').last();
  await latestMemBubble.locator('.user-memory-tags').waitFor();
  assert.equal(await latestMemBubble.locator('.user-memory-tag').count(), 2);

  // 8. Alias tokens and canonical IDs select the same skill; both modes can accompany one message.
  for (const [query, canonical] of [['子代理','subagent-delegation'], ['subagent-delegation','subagent-delegation'], ['协作群','agent-room']]) {
    await textbox.fill('/' + query);
    const option = popover.getByRole('option');
    await option.waitFor();
    assert.ok((await option.innerText()).includes(canonical));
    assert.equal(await option.locator('mark').innerText(), query);
    await textbox.press('Enter');
    assert.equal(await textbox.inputValue(), '');
  }
  const aliases = ['子代理','协作群'];
  assert.deepEqual(await page.locator('.composer-skill-tag-name').allInnerTexts(), aliases);
  await textbox.fill('一起复核这份计划');
  await textbox.press('Enter');
  const sent = page.locator('.user-message-bubble').filter({hasText:'一起复核这份计划'});
  await sent.waitFor();
  assert.equal(await sent.locator('.user-plain-text').innerText(), '一起复核这份计划');
  assert.deepEqual(await sent.locator('.user-skill-tag').allInnerTexts(), aliases);
  assert.deepEqual(await sent.locator('.user-skill-tag').evaluateAll(tags => tags.map(t => t.title)), ['subagent-delegation','agent-room']);

  assert.deepEqual(errors, []);
  console.log('PASS workbench slash skills & @ memory picker smoke: trigger bounds, filtering, Chinese aliases, combined canonical skills, clean message body, Enter select, Backspace delete, tab switch, toolbar toggle, sent message badges, and 480-1280px layout.');
} finally {
  await browser?.close();
  await server.close();
}
