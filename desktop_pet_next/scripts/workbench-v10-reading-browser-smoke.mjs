// Real components versus the archived V10 CSS, isolated from backend/user state.
import assert from 'node:assert/strict';
import { readFile, mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createHash } from 'node:crypto';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
// Default baseline is versioned and independent of production styles/local archives.
// Opt in to an original V10 directory for a second, direct-source comparison.
const archive = process.env.AKANE_V10_REFERENCE_DIR;
let original, markdown = '', thinking = '', palettes = '';
if (archive) {
  const index = await readFile(resolve(archive, 'index.html'), 'utf8');
  original = index.match(/<style>([\s\S]*?)<\/style>/)[1];
  markdown = await readFile(resolve(archive, 'markdown.css'), 'utf8');
  thinking = await readFile(resolve(archive, 'thinking-demo.css'), 'utf8');
  palettes = await readFile(resolve(archive, 'palettes-v10.css'), 'utf8');
} else {
  const fixture = new URL('./fixtures/v10-reading/', import.meta.url);
  const provenance = JSON.parse(await readFile(new URL('provenance.json', fixture), 'utf8'));
  original = (await readFile(new URL('baseline.css', fixture), 'utf8')).replace(/\r\n/g, '\n');
  assert.equal(createHash('sha256').update(original).digest('hex'), provenance.baseline_sha256,
    'V10 baseline changed: review original-source provenance, never regenerate from production CSS');
}
console.log('V10 reference:', archive ? 'original archive (AKANE_V10_REFERENCE_DIR)' : 'versioned fixtures/v10-reading');
const output = resolve('tmp/workbench-v10-reading');
const server = await createServer({ cacheDir: `${output}/cache`, optimizeDeps: { entries: ['src/workbench/main.ts'] },
  server: { host: '127.0.0.1', port: 0 }, plugins: [{ name: 'v10-reading-fixture',
    resolveId(id) { if (id === '/__reading_deps.js') return '\0reading-deps'; },
    load(id) { if (id === '\0reading-deps') return `
      export { createApp, h } from 'vue';
      export { default as DiffView } from '/src/workbench/resources/DiffView.vue';
      export { default as CodeBlock } from '/src/workbench/ui/CodeBlock.vue';
      export { default as RichText } from '/src/workbench/ui/RichText.vue';
      import '/src/workbench/ui/workbench.css';
      import '/src/workbench/ui/appearance.css';
      import '/src/workbench/ui/rich-text.css';`; },
    configureServer(s) { s.middlewares.use('/__reading_fixture', (_req, res) => {
      res.setHeader('Content-Type', 'text/html');
      res.end('<!doctype html><html data-theme="light" data-palette="character"><head><meta charset="utf-8"></head><body><div id="fixture"></div><script type="module" src="/@vite/client"></script></body></html>');
    }); }
  }] });
let browser;
try {
  await mkdir(output, { recursive: true }); await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1100, height: 900 } });
  const errors = [], external = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('request', r => { if (!r.url().startsWith(origin) && !r.url().startsWith('data:')) external.push(r.url()); });
  await page.goto(`${origin}__reading_fixture`);
  const code = 'const x = "<img onerror=alert(1)>";\n' + '// long '.repeat(40) + '\n';
  const diff = 'diff --git a/demo.ts b/demo.ts\n--- a/demo.ts\n+++ b/demo.ts\n@@ -2,2 +2,2 @@\n-old\n+<img onerror=alert(1)>\n same\n';
  await page.evaluate(async ({ code, diff, original, markdown, palettes, thinking }) => {
    const { createApp, h, DiffView, CodeBlock, RichText } = await import('/__reading_deps.js');
    window.copied = [];
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async text => window.copied.push(text) } });
    createApp({ render: () => h('main', { class: 'workbench', style: 'display:block;height:auto;max-width:900px;margin:auto;padding:16px' }, [
      h(DiffView, { text: diff, truncated: true }),
      h(CodeBlock, { text: code.repeat(1000) + '<script>tail</script>', language: 'js', numbered: true }),
      h(RichText, { text: '# 标题\n\n正文与 `code`。\n\n```js\n' + code + '```\n\n| A | B |\n| - | - |\n| data | table |\n\n$$x^2$$' }),
      h('section', { class: 'assistant-step' }, [h(RichText, { text: '会话正文第一段。\n\n会话正文第二段。' })]),
    ]) }).mount('#fixture');
    const source = document.querySelector('.source-code'); source.style.maxHeight = '160px';
    const frame = document.createElement('iframe'); frame.id = 'reference'; frame.style.cssText = 'position:fixed;left:-10000px;top:0;width:1100px;height:900px;visibility:hidden';
    frame.srcdoc = '<html data-theme="light"><head><style>' + original + markdown + palettes + '</style></head><body data-palette="character"><div class="diff"><div class="dh"><span class="f">demo.ts</span></div><table><tr class="add"><td class="ln">2</td><td>code</td></tr></table></div><div class="desk-md"><h1>标题</h1><p>正文</p><div class="md-code"><header>复制代码</header><pre><code>const x = 1;</code></pre></div><div class="md-table"><table><tr><td>data</td></tr></table></div></div></body></html>';
    frame.srcdoc = frame.srcdoc.replace('</head>', '<style>' + thinking + '</style></head>').replace('</body>', '<div id="feed"><section class="msg ai"><p>会话正文第一段。</p><p>会话正文第二段。</p></section></div></body>');
    document.body.append(frame);
    await new Promise(resolve => frame.onload = resolve);
  }, { code, diff, original, markdown, palettes, thinking });
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => {
      document.documentElement.dataset.theme = theme;
      const ref = document.querySelector('#reference').contentDocument;
      ref.documentElement.dataset.theme = theme;
      // Use exact source palette tokens to isolate rule geometry from parallel global migration.
      const style = ref.defaultView.getComputedStyle(ref.body);
      for (const token of ['--mono','--font','--text','--muted','--faint','--line','--line-strong','--panel-rgb','--panel-strong','--code-bg','--code-text','--add-bg','--del-bg','--blue','--blue-soft','--ok','--err','--md-code-bg','--accent','--accent-soft'])
        document.documentElement.style.setProperty(token, style.getPropertyValue(token));
    }, theme);
    const result = await page.evaluate(() => {
      const ref = document.querySelector('#reference').contentDocument;
      const pairs = [
        ['.diff-file', '.diff', ['borderRadius','borderTopColor','backgroundColor']],
        ['.diff-file > summary', '.diff .dh', ['paddingTop','paddingLeft','backgroundColor']],
        ['.diff-row.added', '.diff tr.add', ['backgroundColor','color']],
        ['.diff-row.added code', '.diff td:not(.ln)', ['fontSize','lineHeight','paddingLeft']],
        ['.diff-row.added .diff-line-number', '.diff td.ln', ['paddingLeft','color','textAlign']],
        ['.rich-text', '.desk-md', ['fontSize','lineHeight']],
        ['.assistant-step > .rich-text p', '.msg.ai p', ['fontSize','lineHeight','marginTop','marginBottom']],
        ['.rich-text h1', '.desk-md h1', ['fontSize','lineHeight','fontWeight']],
        ['.rich-text .code-block', '.desk-md .md-code', ['borderRadius','marginTop','backgroundColor']],
        ['.rich-text .code-toolbar', '.desk-md .md-code header', ['paddingTop','paddingLeft','fontSize']],
        ['.rich-text .source-code > pre:last-child', '.desk-md .md-code pre', ['fontSize','lineHeight','paddingTop','paddingLeft']],
        ['.rich-text .md-table', '.desk-md .md-table', ['borderRadius','marginTop','backgroundColor']],
      ];
      const differences = [];
      for (const [actual, source, fields] of pairs) {
        const a = getComputedStyle(document.querySelector(actual)), b = ref.defaultView.getComputedStyle(ref.querySelector(source));
        for (const field of fields) if (a[field] !== b[field]) differences.push(`${actual}.${field}: ${a[field]} != ${b[field]}`);
      }
      const numbers = getComputedStyle(document.querySelector('.rich-text .code-line-numbers'));
      const body = getComputedStyle(document.querySelector('.rich-text .source-code > pre:last-child'));
      if (numbers.lineHeight !== body.lineHeight || numbers.fontSize !== body.fontSize) differences.push('line number baseline differs');
      return differences;
    });
    assert.deepEqual(result, [], `${theme}: archive computed-style parity`);
    await page.screenshot({ path: `${output}/${theme}.png`, fullPage: true });
  }
  assert.equal(await page.locator('.diff-add-count').innerText(), '+1');
  assert.equal(await page.locator('.diff-remove-count').innerText(), '−1');
  assert.equal(await page.locator('.diff-row.added .diff-line-number').nth(1).innerText(), '2');
  assert.equal(await page.locator('#fixture img, #fixture script').count(), 0);
  assert.ok((await page.locator('.source-content code').innerText()).endsWith('<script>tail</script>'));
  assert.equal(await page.locator('.code-copy').count(), 1);
  await page.locator('.code-copy').click();
  assert.equal(await page.evaluate(() => window.copied[0]), code);
  await page.getByRole('button', { name: '折叠全部' }).click();
  assert.equal(await page.locator('.diff-file[open]').count(), 0);
  await page.getByRole('button', { name: '展开全部' }).click();
  assert.equal(await page.locator('.diff-file[open]').count(), 1);
  await page.setViewportSize({ width: 400, height: 800 });
  assert.equal(await page.locator('.rich-text h1').evaluate(el => getComputedStyle(el).fontSize), '20px');
  assert.ok(await page.locator('.rich-text .source-code').evaluate(el => el.scrollWidth > el.clientWidth));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
  assert.deepEqual(errors, []); assert.deepEqual(external, []);
  console.log('PASS V10 exact archived rule parity light/dark; true diff counts/numbers/toggles; escaping/full large text/copy; 400px overflow containment. Screenshots:', output);
} finally { await browser?.close(); await server.close(); }
