// Real MemoryPage + MemoryContextProfilesSection SFC browser smoke test with isolated in-memory SettingsData.
// No live backend, no production files modified, no personal Chrome.
import assert from 'node:assert/strict';
import { rm } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const fixtureModuleId = '/__memory_profiles_smoke_entry.js';
const fixtureHtml = `<!doctype html><html lang="zh-CN" data-theme="light" data-palette="sage"><head><meta charset="utf-8"><title>记忆上下文档位设置烟测</title></head>
<body><div id="app"></div><script type="module" src="${fixtureModuleId}"></script>
<style>
.fixture {
  min-height: 100vh;
  padding: 24px;
  background: var(--bg);
}
</style>
</body></html>`;

const fixtureScript = `
import { createApp, h, ref } from 'vue';
import MemoryPage from '/src/workbench/settings/pages/MemoryPage.vue';
import '/src/workbench/ui/workbench.css';
import '/src/workbench/settings/settings-surface.css';

const DEFAULT_WORK = {
  toolCardInputTokenTrigger: 200000,
  historyCompactionRatio: 0.9,
  historyCompactionTokenTrigger: 180000,
  episodicVisibleMax: 10,
  episodicCompactTriggerCount: 15,
  episodicCompactBatchSize: 5,
  semanticVisibleLimit: 3,
};

const BOUNDS = {
  toolCardInputTokenTrigger: { min: 10000, max: 2000000 },
  historyCompactionRatio: { min: 0.1, max: 0.99 },
  episodicVisibleMax: { min: 1, max: 50 },
  episodicCompactTriggerCount: { min: 2, max: 100 },
  episodicCompactBatchSize: { min: 1, max: 50 },
  semanticVisibleLimit: { min: 1, max: 30 },
};

function makeProfile(raw, fallback) {
  const trigger = Math.round(Number(raw?.toolCardInputTokenTrigger ?? fallback.toolCardInputTokenTrigger));
  const ratio = Number(Number(raw?.historyCompactionRatio ?? fallback.historyCompactionRatio).toFixed(4));
  return {
    toolCardInputTokenTrigger: trigger,
    historyCompactionRatio: ratio,
    historyCompactionTokenTrigger: Math.max(1, Math.floor(trigger * ratio)),
    episodicVisibleMax: Math.round(Number(raw?.episodicVisibleMax ?? fallback.episodicVisibleMax)),
    episodicCompactTriggerCount: Math.round(Number(raw?.episodicCompactTriggerCount ?? fallback.episodicCompactTriggerCount)),
    episodicCompactBatchSize: Math.round(Number(raw?.episodicCompactBatchSize ?? fallback.episodicCompactBatchSize)),
    semanticVisibleLimit: Math.round(Number(raw?.semanticVisibleLimit ?? fallback.semanticVisibleLimit)),
  };
}

const current = {
  work: { ...DEFAULT_WORK },
  character: { ...DEFAULT_WORK, inheritWork: true },
};
let desired = {
  work: { ...DEFAULT_WORK },
  character: { ...DEFAULT_WORK, inheritWork: true },
};
let legacyMode = false;
const calls = [];
window.__memorySmokeCalls = calls;
window.__setLegacyMode = (flag) => { legacyMode = Boolean(flag); };

function profilesDiffer(a, b) {
  return JSON.stringify(a) !== JSON.stringify(b);
}

function buildSnapshot() {
  return {
    schemaVersion: 1,
    loadStatus: 'ok',
    pendingRestart: profilesDiffer(current, desired),
    current: structuredClone(current),
    desired: structuredClone(desired),
    defaults: {
      work: { ...DEFAULT_WORK },
      character: { ...DEFAULT_WORK, inheritWork: true },
    },
    bounds: structuredClone(BOUNDS),
  };
}

const data = {
  async get(path, query) {
    calls.push({ method: 'GET', path, query });
    if (path === '/control-center/memory-settings') {
      const payload = {
        ok: true,
        status: 'available',
        botId: 'local-qq-test',
        characterPackId: 'cecilia',
        processId: 12345,
        settings: [
          { key: 'OWNER_PRIVATE_GROUP_MEMORY_MIRROR', current: true, desired: true, pendingRestart: false },
          { key: 'OWNER_PRIVATE_SESSION_SHARED', current: true, desired: true, pendingRestart: false },
        ],
        groups: [
          { groupId: '900010001', name: '示例测试交流群', enabled: true, hasCharacterMemory: true },
        ],
        groupNamesAvailable: true,
        qqAvailable: true,
        privateMemoryReady: true,
        groupMemoryRunning: true,
      };
      if (!legacyMode) {
        payload.contextProfiles = buildSnapshot();
      }
      return payload;
    }
    throw new Error('Unexpected GET ' + path);
  },
  async read() {
    throw new Error('Unexpected open read');
  },
  async post(path, body) {
    calls.push({ method: 'POST', path, body });
    if (path === '/control-center/memory-settings/context-profiles') {
      if (body.reset === true) {
        desired = {
          work: { ...DEFAULT_WORK },
          character: { ...DEFAULT_WORK, inheritWork: true },
        };
      } else {
        const nextWork = makeProfile(body.work, desired.work);
        const inheritWork = body.character?.inheritWork === true;
        const nextChar = inheritWork
          ? { ...nextWork, inheritWork: true }
          : { ...makeProfile(body.character, desired.character), inheritWork: false };
        desired = { work: nextWork, character: nextChar };
      }
      const snap = buildSnapshot();
      return { ok: true, status: 'saved', pendingRestart: snap.pendingRestart, contextProfiles: snap };
    }
    throw new Error('Unexpected POST ' + path);
  },
};

const restartPort = {
  async run(action) {
    calls.push({ method: 'RESTART', action });
    if (action === 'detect') return { ok: true, status: 'available' };
    return { ok: true, status: 'completed' };
  },
};

const Root = {
  setup() {
    const key = ref(0);
    window.__remountMemoryPage = () => { key.value += 1; };
    return () => h('div', { class: 'fixture' }, [
      h(MemoryPage, {
        key: key.value,
        data,
        connected: true,
        identity: { profileUserId: 'master', sessionId: 'desktop', characterPackId: 'cecilia' },
        restartPort,
      }),
    ]);
  },
};

createApp(Root).mount('#app');
`;

const server = await createServer({
  cacheDir: 'tmp/workbench-memory-profiles-smoke/vite-cache',
  server: { host: '127.0.0.1', port: 0 },
  plugins: [
    {
      name: 'memory-profiles-smoke-virtual-entry',
      configureServer(viteServer) {
        viteServer.middlewares.use((req, res, next) => {
          if (req.url === '/__memory_profiles_smoke') {
            res.statusCode = 200;
            res.setHeader('Content-Type', 'text/html; charset=utf-8');
            res.end(fixtureHtml);
            return;
          }
          next();
        });
      },
      resolveId(id) {
        if (id === fixtureModuleId) return id;
        return null;
      },
      load(id) {
        if (id === fixtureModuleId) return fixtureScript;
        return null;
      },
    },
  ],
});

let browser;
try {
  await server.listen();
  browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 880 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on('pageerror', (e) => {
    errors.push(e.message);
    console.error(e.message);
  });

  const baseUrl = server.resolvedUrls.local[0];
  await page.goto(`${baseUrl}__memory_profiles_smoke`, { waitUntil: 'domcontentloaded', timeout: 60000 });

  // 1. Initial render: section visible, character inherits work, save button disabled.
  await page.locator('.profiles-block').waitFor();
  const charCard = page.locator('[data-profile="character"]');
  const workCard = page.locator('[data-profile="work"]');
  const inheritToggle = charCard.getByRole('switch', { name: '角色会话跟随工作会话' });
  assert.equal(await inheritToggle.getAttribute('aria-checked'), 'true');
  assert.equal(await charCard.locator('.inherit-summary').isVisible(), true);
  assert.equal(await charCard.locator('#char-trigger-input').count(), 0);
  const saveBtn = page.locator('.profiles-block').getByRole('button', { name: '保存配置' });
  assert.equal(await saveBtn.isDisabled(), true);

  // 2. Disable inheritWork -> reveals character fields; pick 100k preset chip and verify live derived preview.
  await inheritToggle.click();
  await charCard.locator('#char-trigger-input').waitFor();
  await charCard.getByRole('button', { name: '100k', exact: true }).click();
  assert.equal(await charCard.locator('#char-trigger-input').inputValue(), '100000');
  assert.ok((await charCard.locator('.field-derived').innerText()).includes('90,000'));
  assert.equal(await saveBtn.isDisabled(), false);

  // 3. Expand memory window disclosure, test client validation (batch > trigger), then fix it.
  await charCard.getByRole('button', { name: /记忆窗口细项/ }).click();
  const charWindowInputs = charCard.locator('.window-grid input');
  assert.equal(await charWindowInputs.count(), 4);
  // Order: episodicVisibleMax(0), semanticVisibleLimit(1), trigger(2), batch(3)
  await charWindowInputs.nth(0).fill('6');
  await charWindowInputs.nth(2).fill('8');
  await charWindowInputs.nth(3).fill('12');
  assert.ok((await page.locator('.profiles-footer [role="alert"]').innerText()).includes('单次合并条数'));
  assert.equal(await saveBtn.isDisabled(), true);

  await charWindowInputs.nth(3).fill('4');
  assert.equal(await saveBtn.isDisabled(), false);

  // 4. Adjust work profile to 150k and save -> verifies POST body, pendingRestart badge, and unified restart button.
  await workCard.getByRole('button', { name: '150k', exact: true }).click();
  await saveBtn.click();
  await page.locator('.restart-banner').waitFor();
  assert.ok(await page.getByRole('button', { name: '重启后端并应用' }).isVisible());
  assert.ok((await charCard.locator('.pending-diff').innerText()).includes('100,000'));
  assert.ok((await workCard.locator('.pending-diff').innerText()).includes('150,000'));

  const callsAfterSave = await page.evaluate(() => window.__memorySmokeCalls);
  const saveCall = callsAfterSave.find((c) => c.method === 'POST' && c.path === '/control-center/memory-settings/context-profiles');
  assert.ok(saveCall, 'expected POST to /control-center/memory-settings/context-profiles');
  assert.equal(saveCall.body.work.toolCardInputTokenTrigger, 150000);
  assert.equal(saveCall.body.character.inheritWork, false);
  assert.equal(saveCall.body.character.toolCardInputTokenTrigger, 100000);
  assert.equal(saveCall.body.character.episodicVisibleMax, 6);
  assert.equal(saveCall.body.character.episodicCompactTriggerCount, 8);
  assert.equal(saveCall.body.character.episodicCompactBatchSize, 4);

  // 5. Responsive narrow viewport (480px) has zero horizontal overflow.
  await page.setViewportSize({ width: 480, height: 880 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  assert.ok(overflow <= 2, `narrow viewport should not overflow horizontally, got ${overflow}px`);
  await page.setViewportSize({ width: 1280, height: 880 });

  // 6. Reset to defaults -> clears pendingRestart and restores inheritWork=true.
  await page.locator('.profiles-block').getByRole('button', { name: '恢复默认' }).click();
  await page.waitForFunction(() => document.querySelectorAll('.restart-banner').length === 0);
  assert.equal(await inheritToggle.getAttribute('aria-checked'), 'true');

  // 7. Legacy backend (omitting contextProfiles) renders MemoryPage cleanly without profiles card.
  await page.evaluate(() => {
    window.__setLegacyMode(true);
    window.__remountMemoryPage();
  });
  await page.waitForFunction(() => document.querySelectorAll('.profiles-block').length === 0);
  assert.ok(await page.getByText('记忆范围').isVisible());

  assert.deepEqual(errors, []);
  console.log('workbench-memory-profiles-browser-smoke: ok');
} finally {
  if (browser) await browser.close();
  await server.close();
  await rm(resolve('tmp/workbench-memory-profiles-smoke'), { recursive: true, force: true }).catch(() => {});
}
