// Actual Vue workbench, isolated explicit demo data; no real backend/model or file upload.
// AKANE_PLAYWRIGHT_MODULE may point to an existing Playwright ESM module.
import assert from 'node:assert/strict';
import { mkdir, readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({ server: { host: '127.0.0.1', port: 0 } });
let browser;
const output = resolve('tmp/workbench-appearance');
try {
  await mkdir(output, { recursive: true }); await server.listen();
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(10000);
  const errors = [], uploads = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => { if (request.method() === 'POST') uploads.push(request.url()); });
  await page.addInitScript(() => {
    const create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
    window.__appearanceURLs = { created: [], revoked: [] };
    URL.createObjectURL = blob => { const url = create(blob); window.__appearanceURLs.created.push(url); return url; };
    URL.revokeObjectURL = url => { window.__appearanceURLs.revoked.push(url); revoke(url); };
  });
  await page.goto(`${server.resolvedUrls.local[0]}workbench.html?demo=1`, { waitUntil: 'domcontentloaded', timeout: 60000 });
  const open = page.getByRole('button', { name: '外观设置', exact: true });
  // Leave a real resource diff mounted behind the dialog to compare its rendered styles.
  await page.locator('.tool-entry summary').filter({ hasText: '修改文件' }).click();
  await page.getByRole('button', { name: '查看差异' }).click();
  await page.locator('.diff-row.added').first().waitFor();
  await open.click();
  const dialog = page.getByRole('dialog', { name: '书桌外观' });
  await dialog.waitFor();
  assert.equal(await dialog.evaluate(el => el.matches(':modal')), true);
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), '关闭外观设置');
  await page.keyboard.press('Shift+Tab');
  assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), '完成');
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), '关闭外观设置');
  const matrix = [], palettes = { character: '暖米金', sage: '雾白鼠尾草', blue: '月白雾蓝', rose: '浅砂灰玫瑰' };
  const diffChoice = dialog.getByRole('combobox', { name: '差异配色' });
  assert.equal(await diffChoice.inputValue(), 'theme');
  for (const theme of ['light', 'dark']) {
    await dialog.getByLabel('日夜模式').selectOption(theme);
    for (const [palette, name] of Object.entries(palettes)) {
      await dialog.getByRole('button', { name, exact: true }).click();
      const result = await page.evaluate(() => {
        const root = document.documentElement, css = getComputedStyle(root);
        const keys = ['surface', 'sidebar', 'soft', 'text', 'secondary', 'muted', 'dim', 'line', 'accent', 'on-accent', 'accent-soft', 'accent-line', 'success', 'danger', 'warning', 'add-bg', 'remove-bg', 'syntax-keyword', 'syntax-string', 'syntax-title', 'syntax-number', 'syntax-comment', 'syntax-tag', 'user-bubble', 'md-aside'];
        return { palette: root.dataset.palette, theme: root.dataset.theme, tokens: Object.fromEntries(keys.map(key => [key, css.getPropertyValue(`--${key}`).trim()])) };
      });
      assert.equal(result.palette, palette); assert.equal(result.theme, theme);
      assert.ok(Object.values(result.tokens).every(Boolean));
      assert.equal(result.tokens['md-aside'], theme === 'light' ? '#77506c' : '#d6b3d0');
      matrix.push(result);
      const pairs = new Set();
      for (const diff of ['theme', 'coast', 'orchid', 'berry', 'graphite']) {
        await diffChoice.selectOption(diff);
        const colors = await page.evaluate(() => {
          const style = sel => getComputedStyle(document.querySelector(sel));
          const rows = ['added', 'removed'].map(k => style('.diff-row.' + k).backgroundColor);
          const previews = ['add', 'del'].map(k => style('.diff-preview-' + k));
          return { rows, preview: previews.map(s => s.backgroundColor), inks: previews.map(s => s.color),
            counts: ['add', 'remove'].map(k => style('.diff-' + k + '-count').color),
            status: ['success', 'danger'].map(k => style(':root').getPropertyValue('--' + k).trim()) };
        });
        assert.deepEqual(colors.rows, colors.preview);
        assert.deepEqual(colors.counts, colors.inks);
        assert.deepEqual(colors.status, [result.tokens.success, result.tokens.danger]);
        assert.notEqual(colors.rows[0], colors.rows[1]);
        pairs.add(colors.rows.join('/'));
      }
      assert.equal(pairs.size, 5, `${theme}/${palette}: five distinct diff palettes`);
    }
  }
  for (const theme of ['light', 'dark']) {
    const rows = matrix.filter(row => row.theme === theme);
    for (const token of ['surface', 'sidebar', 'soft', 'text', 'line', 'user-bubble']) assert.equal(new Set(rows.map(row => row.tokens[token])).size, 4, token);
    for (const token of ['success', 'danger', 'warning', 'syntax-keyword', 'add-bg']) assert.equal(new Set(rows.map(row => row.tokens[token])).size, 1, token);
  }
  await dialog.getByLabel('日夜模式').selectOption('system');
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'dark');
  assert.match(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image')), /bg_night\.png/);
  await dialog.getByRole('button', { name: /中性书桌/ }).click();
  assert.match(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image')), /bg_night_neutral/);
  await page.emulateMedia({ colorScheme: 'light' });
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  assert.match(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image')), /bg_day_neutral/);
  const setRange = async (label, value) => dialog.getByRole('slider', { name: label }).evaluate((el, value) => { el.value = value; el.dispatchEvent(new Event('input', { bubbles: true })); }, value);
  await setRange('图像强度', '.6'); await setRange('背景模糊', '9'); await setRange('阅读遮罩', '.7');
  assert.deepEqual(await page.evaluate(() => { const css = getComputedStyle(document.querySelector('.workbench'), '::before'); return [css.opacity, css.filter]; }), ['0.6', 'blur(9px) saturate(0.9)']);
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.workbench'), '::after').opacity), '0.7');
  await dialog.getByRole('button', { name: /纯色/ }).click();
  assert.equal(await page.evaluate(() => getComputedStyle(document.querySelector('.workbench'), '::before').display), 'none');
  assert.equal(await dialog.getByRole('slider', { name: '图像强度' }).isDisabled(), true);
  const picker = dialog.getByLabel('选择本机背景图片');
  await picker.setInputFiles({ name: 'not-an-image.png', mimeType: 'image/png', buffer: Buffer.from('bad png') });
  await dialog.getByRole('alert').waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.dataset.deskBackground), 'solid');
  const dayPng = await readFile(resolve('src/workbench/assets/bg_day.png'));
  const nightPng = await readFile(resolve('src/workbench/assets/bg_night.png'));
  // Current emulated scheme is light -> populates light wallpaper slot & persists in IndexedDB.
  await picker.setInputFiles({ name: 'day-custom.png', mimeType: 'image/png', buffer: dayPng });
  await page.waitForFunction(() => document.documentElement.dataset.deskBackground === 'local');
  assert.equal(await dialog.getByRole('alert').count(), 0);
  await dialog.locator('.appearance-slot-card[data-slot="light"]').getByText('day-custom.png', { exact: true }).waitFor();
  const dayURL = await page.evaluate(() => window.__appearanceURLs.created.at(-1));
  assert.ok(dayURL?.startsWith('blob:'));
  // Assign a separate dark wallpaper via the dark-slot picker.
  const [darkChooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    dialog.getByRole('button', { name: '选择深夜模式壁纸', exact: true }).click(),
  ]);
  await darkChooser.setFiles({ name: 'night-custom.png', mimeType: 'image/png', buffer: nightPng });
  await dialog.locator('.appearance-slot-card[data-slot="dark"]').getByText('night-custom.png', { exact: true }).waitFor();
  const nightURL = await page.evaluate(() => window.__appearanceURLs.created.at(-1));
  assert.ok(nightURL?.startsWith('blob:') && nightURL !== dayURL);
  // Switching theme automatically switches between day and night local wallpapers.
  await dialog.getByLabel('日夜模式').selectOption('light');
  assert.ok((await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image'))).includes(dayURL));
  await dialog.getByLabel('日夜模式').selectOption('dark');
  assert.ok((await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image'))).includes(nightURL));
  // localStorage stores only scalar preferences; never image bytes, blob URLs, paths, or filenames.
  const saved = await page.evaluate(() => localStorage.getItem('akane.workbench.appearance'));
  assert.ok(!/blob:|data:|day-custom|night-custom/.test(saved));
  const parsedSaved = JSON.parse(saved);
  assert.equal(parsedSaved.background, 'local');
  assert.deepEqual(Object.keys(parsedSaved).sort(), ['background', 'blur', 'diffPalette', 'focus', 'mask', 'palette', 'strength']);
  assert.equal(parsedSaved.diffPalette, 'graphite');
  await page.keyboard.press('Escape'); await dialog.waitFor({ state: 'detached' });
  assert.equal(await open.evaluate(el => document.activeElement === el), true);
  // Closing/reopening keeps both wallpapers; full page reload restores them from IndexedDB.
  await open.click();
  await dialog.locator('.appearance-slot-card[data-slot="dark"]').getByText('night-custom.png', { exact: true }).waitFor();
  await page.reload();
  await page.waitForFunction(() => document.documentElement.dataset.deskBackground === 'local');
  await open.click();
  assert.equal(await diffChoice.inputValue(), 'graphite');
  assert.equal(await dialog.getByLabel('日夜模式').inputValue(), 'dark');
  assert.equal(await page.evaluate(() => document.documentElement.dataset.palette), 'rose');
  await dialog.locator('.appearance-slot-card[data-slot="light"]').getByText('day-custom.png', { exact: true }).waitFor();
  await dialog.locator('.appearance-slot-card[data-slot="dark"]').getByText('night-custom.png', { exact: true }).waitFor();
  const restoredDarkBg = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image').trim());
  const restoredDarkURL = restoredDarkBg.match(/blob:[^"')]+/)?.[0] || '';
  assert.ok(restoredDarkURL.startsWith('blob:'));
  await dialog.getByLabel('日夜模式').selectOption('light');
  const restoredLightBg = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image').trim());
  const restoredLightURL = restoredLightBg.match(/blob:[^"')]+/)?.[0] || '';
  assert.ok(restoredLightURL.startsWith('blob:') && restoredLightURL !== restoredDarkURL);
  // Deleting one wallpaper revokes its object URL while keeping the other slot active as fallback.
  await dialog.getByLabel('日夜模式').selectOption('dark');
  await dialog.getByRole('button', { name: '删除壁纸 night-custom.png', exact: true }).click();
  assert.equal(await page.evaluate(url => window.__appearanceURLs.revoked.includes(url), restoredDarkURL), true);
  assert.equal(await page.evaluate(() => document.documentElement.dataset.deskBackground), 'local');
  assert.ok((await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--desk-background-image'))).includes(restoredLightURL));
  // Clearing all local wallpapers revokes remaining URLs, falls back to solid, and persists empty state.
  await dialog.getByRole('button', { name: '清空本机壁纸', exact: true }).click();
  assert.equal(await page.evaluate(url => window.__appearanceURLs.revoked.includes(url), restoredLightURL), true);
  assert.equal(await page.evaluate(() => document.documentElement.dataset.deskBackground), 'solid');
  await page.reload();
  await page.waitForFunction(() => document.documentElement.dataset.deskBackground === 'solid');
  await open.click();
  await dialog.getByRole('button', { name: /暖咖书桌/ }).click();
  await dialog.getByLabel('日夜模式').selectOption('dark');
  await page.screenshot({ path: resolve(output, 'dark-panel.png') });
  await dialog.getByRole('button', { name: '完成', exact: true }).click();
  await page.screenshot({ path: resolve(output, 'dark-desk.png') });
  await page.reload(); await open.click();
  assert.equal(await dialog.getByLabel('日夜模式').inputValue(), 'dark');
  assert.equal(await page.evaluate(() => document.documentElement.dataset.palette), 'rose');
  await page.setViewportSize({ width: 390, height: 740 });
  assert.equal(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth), true);
  await page.screenshot({ path: resolve(output, 'mobile-panel.png') });
  assert.deepEqual(uploads, []); assert.deepEqual(errors, []);
  console.log('PASS appearance: 8 token palettes, shared theme/system, controls, focus/Esc/reopen, validation/retry, IndexedDB day/night persistence, URL release, no upload/leak, responsive dialog.');
  console.log(JSON.stringify(matrix, null, 2));
} finally { if (browser) await browser.close(); await server.close(); }
