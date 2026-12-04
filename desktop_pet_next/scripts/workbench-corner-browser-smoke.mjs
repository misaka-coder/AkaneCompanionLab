// Real Vue workbench Her Corner ("她的角落") browser smoke on isolated demo data.
// AKANE_PLAYWRIGHT_MODULE may point to an existing Playwright ESM module.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({ server: { host: '127.0.0.1', port: 0 } });
let browser;
const output = resolve('tmp/workbench-corner');

try {
  await mkdir(output, { recursive: true });
  await server.listen();
  browser = await chromium.launch({
    channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge',
    headless: true,
  });
  const page = await browser.newPage({
    viewport: { width: 1440, height: 860 },
    reducedMotion: 'reduce',
  });
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));

  // Open isolated demo directly at Her Corner
  await page.goto(`${server.resolvedUrls.local[0]}workbench.html?demo=1&corner=1`, {
    waitUntil: 'domcontentloaded',
    timeout: 60000,
  });

  const corner = page.locator('section.her-corner');
  await corner.waitFor({ state: 'visible' });

  // Guard against flex-wrap pushing Her Corner onto a second row below the rail
  const cornerBox = await corner.boundingBox();
  assert.ok(cornerBox && cornerBox.y < 80, `Her Corner must sit directly below titlebar, got y=${cornerBox?.y}`);
  assert.ok(cornerBox && cornerBox.width > 1200, `Her Corner must fill remaining width, got width=${cornerBox?.width}`);
  assert.ok(cornerBox && cornerBox.height > 700, `Her Corner must fill remaining viewport height, got height=${cornerBox?.height}`);

  // Titlebar reflects Her Corner and docked chip
  assert.match(await page.locator('.desk-identity').textContent(), /她的角落/);
  const titlebarDock = page.locator('.desk-dock-chip');
  await titlebarDock.waitFor({ state: 'visible' });
  assert.match(await titlebarDock.textContent(), /放到桌面/);

  // Sakura no Uta typography & bilingual cinema subtitle
  assert.equal((await page.locator('.her-corner__artist-badge').textContent())?.trim(), 'はな');
  assert.equal((await page.locator('.her-corner__title').textContent())?.trim(), '櫻ノ詩');
  assert.match((await page.locator('.her-corner__subtitle-primary').textContent()) || '', /風が運ぶ/);
  assert.match((await page.locator('.her-corner__subtitle-secondary').textContent()) || '', /清风轻拂/);
  assert.equal(await page.locator('.corner-vinyl').count(), 1);

  assert.equal(await corner.locator('.corner-vinyl__label').count(), 1);
  assert.equal(await corner.locator('.corner-vinyl__spindle').count(), 0, 'album center stays unobstructed');

  // Toggle vinyl off -> pure PV canvas
  await page.locator('[data-corner-action="vinyl"]').click();
  assert.equal(await page.locator('.corner-vinyl').count(), 0);
  // Restore vinyl
  await page.locator('[data-corner-action="vinyl"]').click();
  assert.equal(await page.locator('.corner-vinyl').count(), 1);

  // Switch subtitle -> depth-of-field lyric scroll
  await page.locator('[data-corner-action="lyrics-mode"]').click();
  await page.locator('[data-lyrics-view="scroll"]').waitFor({ state: 'visible' });
  assert.ok((await page.locator('.her-corner__lyric-row').count()) >= 5);
  // Pure lyric view: no floating "回到当前句" overlay and no pasted large portrait over wallpaper
  assert.equal(await page.locator('.her-corner__back-to-active').count(), 0);
  assert.equal(await page.locator('.her-corner__portrait-stage').count(), 0);

  // Scheme A companion whisper capsule: visible by default, collapses into compact pill and expands back
  const capsule = page.locator('[data-corner-capsule="expanded"]');
  await capsule.waitFor({ state: 'visible' });
  await page.locator('[data-corner-action="collapse-capsule"]').click();
  await page.locator('[data-corner-action="expand-capsule"]').waitFor({ state: 'visible' });
  assert.equal(await capsule.count(), 0);
  await page.locator('[data-corner-action="expand-capsule"]').click();
  await capsule.waitFor({ state: 'visible' });

  // Toggle co-listen context chip and send an inline message without leaving Her Corner
  const ctxBtn = page.locator('[data-corner-action="toggle-colisten-context"]');
  await ctxBtn.waitFor({ state: 'visible' });
  assert.equal(await ctxBtn.getAttribute('aria-pressed'), 'false');
  await ctxBtn.click();
  assert.equal(await ctxBtn.getAttribute('aria-pressed'), 'true');
  await page.locator('.her-corner__chat-input').fill('这句真温柔');
  await page.locator('.her-corner__chat-send').click();
  await page.locator('.her-corner__thread').waitFor({ state: 'visible' });
  assert.match((await page.locator('.her-corner__thread').textContent()) || '', /这句真温柔/);
  // Still inside Her Corner, never forcibly navigated away
  assert.equal(await corner.isVisible(), true);

  // Swap companion side right -> left (alignRight) -> hidden -> right
  await page.locator('[data-corner-action="position"]').click();
  assert.equal(await corner.evaluate((el) => el.classList.contains('is-align-right')), true);
  await page.locator('[data-corner-action="position"]').click();
  assert.equal(await corner.evaluate((el) => el.classList.contains('is-companion-hidden')), true);
  await page.locator('[data-corner-action="position"]').click();
  assert.equal(await corner.evaluate((el) => el.classList.contains('is-align-right')), false);
  assert.equal(await corner.evaluate((el) => el.classList.contains('is-companion-hidden')), false);

  // Open queue drawer and switch track
  await page.locator('[data-corner-action="queue"]').click();
  const drawer = page.locator('.her-corner__drawer');
  await drawer.waitFor({ state: 'visible' });
  assert.match((await drawer.locator('.her-corner__drawer-meta-row').textContent()) || '', /句/);
  const trackItems = drawer.locator('.her-corner__track-list .her-corner__track-item');
  assert.equal(await trackItems.count(), 2);
  await trackItems.nth(1).click();
  await page.waitForFunction(
    () => document.querySelector('.her-corner__title')?.textContent?.trim() === '一样的月光',
  );
  await page.locator('.her-corner__drawer button[aria-label="关闭歌单抽屉"]').click();
  assert.equal(await drawer.count(), 0);

  // Toggle dock off and back on via the single titlebar dock chip (no duplicate toolbar dock button)
  assert.equal(await page.locator('[data-corner-action="dock"]').count(), 0);
  await titlebarDock.click();
  assert.match((await titlebarDock.textContent()) || '', /请回书桌/);
  await titlebarDock.click();
  assert.match((await titlebarDock.textContent()) || '', /放到桌面/);

  // Switch back to chat via navigation rail; verify titlebar mini player pill appears and jumps back to corner
  assert.equal(await page.locator('.desk-mini-player').count(), 0);
  const rail = page.getByRole('navigation', { name: '书桌功能导航' });
  await rail.getByRole('button', { name: '对话', exact: true }).click();
  await page.locator('.workbench-main').waitFor({ state: 'visible' });
  const miniPlayer = page.locator('.desk-mini-player');
  await miniPlayer.waitFor({ state: 'visible' });
  assert.match((await miniPlayer.locator('.desk-mini-player__title').textContent()) || '', /一样的月光/);
  await miniPlayer.locator('.desk-mini-player__jump').click();
  await corner.waitFor({ state: 'visible' });
  assert.equal(await page.locator('.desk-mini-player').count(), 0);

  await page.screenshot({ path: resolve(output, 'her-corner-smoke.png') });
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({
    ok: true,
    checked: [
      'corner_mount',
      'sakura_editorial_typography',
      'bilingual_subtitle_and_dof_scroll',
      'vinyl_toggle',
      'companion_side_swap',
      'queue_drawer_track_switch',
      'titlebar_and_corner_dock_toggle',
      'titlebar_mini_player_roundtrip',
    ],
  }));
} finally {
  if (browser) await browser.close();
  await server.close();
}
