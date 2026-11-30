// Actual ConversationView -> MessageStep -> RichText, isolated fixtures only.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('tmp/workbench-markdown');
const server = await createServer({ cacheDir: 'tmp/workbench-markdown/vite-cache', optimizeDeps: { entries: ['src/workbench/main.ts'] }, server: { host: '127.0.0.1', port: 0 }, plugins: [{
  name: 'markdown-smoke-page',
  resolveId(id) { if (id === '/__markdown_deps.js') return '\0markdown-smoke-deps'; },
  load(id) { if (id === '\0markdown-smoke-deps') return `
    export { createApp, h, reactive } from 'vue';
    export { default as ConversationView } from '/src/workbench/conversation/ConversationView.vue';
    export { default as RichText } from '/src/workbench/ui/RichText.vue';
    import '/src/workbench/ui/workbench.css';
    import '/src/workbench/ui/appearance.css';
    import '/src/workbench/ui/rich-text.css';
  `; },
  configureServer(server) {
    server.middlewares.use('/__markdown_smoke', (_req, res) => {
      res.setHeader('Content-Type', 'text/html');
      res.end('<!doctype html><html data-theme="light" data-palette="character"><head><meta charset="utf-8"></head><body><div id="fixture"></div><script type="module" src="/@vite/client"></script></body></html>');
    });
  },
}] });
let browser;
try {
  await mkdir(output, { recursive: true });
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1200, height: 1000 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(8000);
  const errors = [], external = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => { if (!request.url().startsWith(origin) && !request.url().startsWith('data:')) external.push(request.url()); });
  await page.goto(`${origin}__markdown_smoke`);
  const code = 'const x = "<img onerror=alert(1)> & \\"";\n// $x$ ==code== （code）\n';
  const tex = '\\frac{1}{2} + x^2\n';
  const body = '# 正式正文\n\n（轻声）正文 ==重点== $x^2$ 与 \\(a+b\\)。费用 $20 和 $30。\n\n```js\n' + code + '```\n\n$$\n' + tex + '$$\n\n| A | B |\n| - | - |\n| hello | world |\n\n[（链接）](https://example.test) ![外链图](https://example.test/x.png) <script>window.evil=1</script>';
  await page.evaluate(async ({ body }) => {
    const { createApp, h, reactive, ConversationView, RichText } = await import('/__markdown_deps.js');
    const state = reactive({ session: { id: 'fixture', name: '角色', speaker: '同名作者', kind: 'character', status: 'completed', model: '', archived: false },
      messages: [{ id: 'answer', role: 'assistant', speaker: '同名作者', time: '', text: body, phase: 'completed', reasoning: '（思考）$x$ ==原始思考==' }],
      stream: '$x', streaming: true, showStream: true });
    window.fixture = state;
    window.copied = [];
    window.copyFails = false;
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async text => {
      if (window.copyFails) throw new Error('clipboard denied'); window.copied.push(text);
    } } });
    createApp({ render: () => h('main', { class: 'workbench', style: 'display:block;height:100vh;padding:18px;overflow:auto' }, [
      h('div', { style: 'height:82vh;display:flex;flex-direction:column' }, [h(ConversationView, { session: state.session, messages: state.messages, resources: [], detailed: true })]),
      state.showStream ? h(RichText, { id: 'stream-fixture', text: state.stream, streaming: state.streaming }) : null,
    ]) }).mount('#fixture');
  }, { body });
  await page.locator('.md-equation .katex').waitFor();
  assert.equal(await page.locator('[data-message-id="answer"] .md-aside').count(), 1);
  assert.equal(await page.locator('.reasoning-block .md-aside, .reasoning-block .katex, .reasoning-block mark').count(), 0);
  assert.match(await page.locator('.reasoning-content').innerText(), /（思考）\$x\$ ==原始思考==/);
  assert.equal(await page.locator('img, script:not([type="module"])').count(), 0);
  assert.equal(await page.locator('.code-line-numbers').innerText(), '1\n2');
  assert.equal(await page.locator('.hljs-keyword').count() > 0, true);
  await page.getByRole('button', { name: '复制代码', exact: true }).click();
  assert.equal(await page.evaluate(() => window.copied.at(-1)), code);
  await page.getByRole('button', { name: '复制 LaTeX', exact: true }).click();
  assert.equal(await page.evaluate(() => window.copied.at(-1)), tex);
  await page.locator('[data-message-id="answer"]').hover();
  await page.getByRole('button', { name: '复制正文', exact: true }).click();
  assert.equal(await page.evaluate(() => window.copied.at(-1)), body);
  await page.evaluate(() => { window.copyFails = true; });
  await page.getByRole('button', { name: '复制代码', exact: true }).click();
  assert.equal(await page.locator('.code-copy').innerText(), '复制失败，请手动选择');
  // The identical speaker name must not influence narration: only SessionView.kind.
  await page.evaluate(() => { window.fixture.session.kind = 'agent'; });
  await page.waitForFunction(() => !document.querySelector('[data-message-id="answer"] .md-aside'));
  await page.evaluate(() => { window.fixture.session.kind = 'character'; });
  await page.locator('.md-aside').waitFor();
  assert.equal(await page.locator('#stream-fixture .katex').count(), 0);
  await page.evaluate(() => { window.fixture.stream = '$x^2$'; });
  await page.locator('#stream-fixture .katex').waitFor();
  await page.evaluate(() => { window.fixture.stream = '$x^3$ final'; window.fixture.streaming = false; });
  await page.waitForFunction(() => document.querySelector('#stream-fixture').textContent.includes('final'));
  await page.screenshot({ path: resolve(output, 'light.png') });
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    const colors = await page.locator('.md-aside').evaluate(el => ({ aside: getComputedStyle(el).color, body: getComputedStyle(el.parentElement).color }));
    assert.notEqual(colors.aside, colors.body);
  }
  await page.screenshot({ path: resolve(output, 'dark.png') });
  await page.setViewportSize({ width: 600, height: 900 });
  await page.evaluate(() => { window.fixture.messages[0].text = '$$\n' + 'x+'.repeat(120) + 'y\n$$\n\n| ' + 'column |'.repeat(12) + '\n|' + ' --- |'.repeat(12) + '\n|' + 'unbreakablevalue |'.repeat(12); });
  await page.waitForFunction(() => document.querySelector('.md-equation-body')?.scrollWidth > document.querySelector('.md-equation-body')?.clientWidth);
  assert.equal(await page.locator('.md-table').evaluate(el => el.scrollWidth > el.clientWidth), true);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await page.screenshot({ path: resolve(output, 'narrow.png') });
  // A queued streaming parse must be cancelled when unmounted.
  await page.evaluate(() => { window.fixture.streaming = true; window.fixture.stream = '$pending'; });
  await page.evaluate(() => { window.fixture.showStream = false; });
  assert.deepEqual(errors, []);
  assert.deepEqual(external, []);
  console.log('PASS: Markdown session-kind/isolated reasoning, math, XSS, original-copy/failure, stream, light/dark/narrow overflow; no external requests.');
} finally {
  if (browser) await browser.close();
  await server.close();
}
