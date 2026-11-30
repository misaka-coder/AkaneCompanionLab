// Actual MessagesPage + QqGroupsSection SFCs with an isolated in-memory SettingsData port.
// No production backend, QQ gateway, credentials, or personal Chrome.
import assert from 'node:assert/strict';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const fixtureModuleId = '/__qq_groups_smoke_entry.js';
const fixtureHtml = `<!doctype html><html lang="zh-CN" data-theme="light" data-palette="sage"><head><meta charset="utf-8"><title>QQ 群聊策略设置烟测</title></head>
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
import { createApp, h, ref, markRaw } from 'vue';
import MessagesPage from '/src/workbench/settings/pages/MessagesPage.vue';
import '/src/workbench/ui/workbench.css';
import '/src/workbench/settings/settings-surface.css';

let defaultMode = 'engaged';
let groups = [
  {
    groupId: '900010001',
    name: '示例测试交流群',
    attentionMode: 'adaptive',
    attentionModeOverride: 'adaptive',
    visionEnabled: true,
    emotionEnabled: true,
    characterPackId: 'reimu',
    characterPackOverride: null,
    privateMemoryEnabled: true,
    hasCustomSettings: true,
  },
  {
    groupId: '800020002',
    name: '日常小群',
    attentionMode: 'engaged',
    attentionModeOverride: null,
    visionEnabled: false,
    emotionEnabled: true,
    characterPackId: 'reimu',
    characterPackOverride: null,
    privateMemoryEnabled: false,
    hasCustomSettings: true,
  },
  {
    groupId: '900030003',
    name: '普通群',
    attentionMode: 'engaged',
    attentionModeOverride: null,
    visionEnabled: true,
    emotionEnabled: true,
    characterPackId: 'reimu',
    characterPackOverride: null,
    privateMemoryEnabled: false,
    hasCustomSettings: false,
  },
];

const state = window.__QQ_GROUPS_SMOKE__ = {
  writes: [],
  reads: [],
  failNext: false,
  mode404: false,
  remount: null,
};

function recomputeGroup(g) {
  g.attentionMode = g.attentionModeOverride || defaultMode;
  g.characterPackId = g.characterPackOverride || 'reimu';
  g.hasCustomSettings = Boolean(
    g.attentionModeOverride !== null ||
    !g.visionEnabled ||
    !g.emotionEnabled ||
    g.characterPackOverride !== null
  );
  return g;
}

const data = markRaw({
  get: async (path, query) => {
    state.reads.push({ path, query: structuredClone(query || {}) });
    if (path === '/control-center/qq-groups') {
      if (state.mode404) throw new Error('请求失败（HTTP 404）');
      return {
        ok: true,
        status: 'available',
        botId: 'personal',
        qqAvailable: true,
        qqEnabled: true,
        groupNamesAvailable: true,
        defaults: {
          attentionMode: defaultMode,
          visionEnabled: true,
          emotionEnabled: true,
          characterPackId: 'reimu',
        },
        availableCharacters: [
          { id: 'reimu', name: '博丽灵梦' },
          { id: 'cecilia', name: '塞西莉亚' },
        ],
        groups: structuredClone(groups.map(recomputeGroup)),
      };
    }
    if (path.endsWith('/napcat/status')) {
      return {
        ok: true,
        enabled: true,
        bot_qq: 900090009,
        master_qq: 10001,
        onebot_http_url: 'http://127.0.0.1:3004',
        napcat_event_url: 'http://127.0.0.1:12002/api/qq/napcat/event',
        onebot_access_token_configured: true,
        webhook_secret_configured: true,
        group_attention_override_count: groups.filter((g) => g.attentionModeOverride !== null).length,
        group_vision_override_count: groups.filter((g) => !g.visionEnabled).length,
        group_emotion_override_count: groups.filter((g) => !g.emotionEnabled).length,
        character_override_count: groups.filter((g) => g.characterPackOverride !== null).length,
        managed_napcat: { enabled: false },
      };
    }
    return { ok: true };
  },
  post: async (path, body) => {
    state.writes.push({ path, body: structuredClone(body || {}) });
    if (state.failNext) {
      state.failNext = false;
      throw new Error('模拟保存失败');
    }
    if (path === '/control-center/qq-groups/defaults') {
      defaultMode = body.attentionMode;
      groups.forEach(recomputeGroup);
      return {
        ok: true,
        status: 'applied',
        defaults: { attentionMode: defaultMode, visionEnabled: true, emotionEnabled: true, characterPackId: 'reimu' },
      };
    }
    const match = path.match(/^\\/control-center\\/qq-groups\\/([1-9][0-9]*)$/);
    if (match) {
      const gid = match[1];
      let target = groups.find((g) => g.groupId === gid);
      if (!target) {
        if (!body.allowManual) throw new Error('unknown_qq_group');
        target = {
          groupId: gid,
          name: '',
          attentionMode: defaultMode,
          attentionModeOverride: null,
          visionEnabled: true,
          emotionEnabled: true,
          characterPackId: 'reimu',
          characterPackOverride: null,
          privateMemoryEnabled: false,
          hasCustomSettings: false,
        };
        groups.push(target);
      }
      if (body.reset) {
        target.attentionModeOverride = null;
        target.visionEnabled = true;
        target.emotionEnabled = true;
        target.characterPackOverride = null;
      } else {
        if ('attentionMode' in body) {
          const val = body.attentionMode;
          target.attentionModeOverride = (!val || val === 'default' || val === defaultMode) ? null : val;
        }
        if ('visionEnabled' in body) target.visionEnabled = Boolean(body.visionEnabled);
        if ('emotionEnabled' in body) target.emotionEnabled = Boolean(body.emotionEnabled);
        if ('characterPackId' in body) {
          const pack = body.characterPackId;
          target.characterPackOverride = (!pack || pack === 'default' || pack === 'reimu') ? null : pack;
        }
      }
      recomputeGroup(target);
      return {
        ok: true,
        status: 'applied',
        defaults: { attentionMode: defaultMode, visionEnabled: true, emotionEnabled: true, characterPackId: 'reimu' },
        group: structuredClone(target),
      };
    }
    return { ok: true };
  },
});

const mountKey = ref(0);
state.remount = () => { mountKey.value++; };
createApp({
  setup: () => () => h('div', { class: 'fixture' }, [
    h(MessagesPage, { key: mountKey.value, data, connected: true }),
  ]),
}).mount('#app');
`;

const server = await createServer({
  server: { host: '127.0.0.1', port: 0 },
  optimizeDeps: { entries: ['src/workbench/settings/pages/MessagesPage.vue'] },
  plugins: [
    {
      name: 'qq-groups-smoke-fixture',
      resolveId(id) {
        if (id === fixtureModuleId) return fixtureModuleId;
        return null;
      },
      load(id) {
        if (id === fixtureModuleId) return fixtureScript;
        return null;
      },
      configureServer(srv) {
        srv.middlewares.use(async (req, res, next) => {
          if (req.url === '/__qq_groups_smoke') {
            const html = await srv.transformIndexHtml('/__qq_groups_smoke', fixtureHtml);
            res.setHeader('Content-Type', 'text/html; charset=utf-8');
            res.end(html);
            return;
          }
          next();
        });
      },
    },
  ],
});

let browser, page;
try {
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  page = await browser.newPage({ viewport: { width: 1280, height: 960 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', (err) => { errors.push(err.message); console.error('PAGEERROR:', err.message); });
  page.on('console', (msg) => { if (msg.type() === 'error') console.error('CONSOLE:', msg.text()); });

  await page.goto(origin + '__qq_groups_smoke', { waitUntil: 'domcontentloaded', timeout: 30000 });

  const section = page.locator('.qq-groups-block');
  await section.getByText('示例测试交流群').waitFor();
  assert.equal(await section.locator('.group-card').count(), 3);

  // 1. Switch global default attention mode to off -> only 900010001 stays proactive.
  const defaultsRadio = section.getByRole('radiogroup', { name: '默认主动搭话模式' });
  await defaultsRadio.getByRole('radio', { name: '仅 @/引用' }).click();
  await section.getByText('默认主动搭话已切到「仅 @/引用」').waitFor();
  assert.equal(await section.getByText('共 3 个群 · 1 个可主动搭话').count(), 1);
  const normalCard = section.locator('.group-card').filter({ hasText: '普通群' });
  assert.equal(await normalCard.getByText('跟随默认·仅 @/引用').count(), 1);

  // 2. Toggle vision, emotion, character and reset on 900010001 (preserving privateMemory badge).
  const customGroup = section.locator('.group-card').filter({ hasText: '示例测试交流群' });
  await customGroup.getByRole('button', { name: '识图 开' }).click();
  await customGroup.getByRole('button', { name: '识图 关' }).waitFor();
  await customGroup.getByRole('button', { name: '表情 开' }).click();
  await customGroup.getByRole('button', { name: '表情 关' }).waitFor();
  await customGroup.getByLabel('示例测试交流群 本群角色').selectOption('cecilia');
  await customGroup.getByText('本群角色已切换为 塞西莉亚').waitFor();
  assert.equal(await customGroup.getByText('接收私聊记忆').count(), 1);

  // 3. Failure state shows alert without faking success.
  await page.evaluate(() => { window.__QQ_GROUPS_SMOKE__.failNext = true; });
  await customGroup.getByRole('button', { name: '识图 关' }).click();
  await customGroup.getByRole('alert').getByText('模拟保存失败').waitFor();
  assert.equal(await customGroup.getByRole('button', { name: '识图 关' }).count(), 1);

  // 4. Filter + Search + Manual group add.
  await section.getByRole('button', { name: /^可主动/ }).click();
  assert.equal(await section.locator('.group-card').count(), 1);
  await section.getByRole('button', { name: /^全部/ }).click();
  await section.getByLabel('搜索 QQ 群').fill('日常');
  assert.equal(await section.locator('.group-card').count(), 1);
  await section.getByLabel('搜索 QQ 群').fill('');

  await section.getByRole('button', { name: '按群号添加' }).click();
  await section.getByLabel('QQ 群号').fill('999888777');
  await section.getByRole('button', { name: '保存群策略' }).click();
  await section.getByText('群 999888777').waitFor();

  // 5. Reset 900010001 keeps privateMemory badge and restores defaults.
  await customGroup.getByRole('button', { name: '恢复默认' }).click();
  await customGroup.getByText('已恢复本群全部默认策略').waitFor();
  assert.equal(await customGroup.getByText('接收私聊记忆').count(), 1);
  assert.equal(await customGroup.getByText('跟随默认·仅 @/引用').count(), 1);

  // 6. Responsive overflow check at 760px and 1280px.
  for (const width of [1280, 760]) {
    await page.setViewportSize({ width, height: 960 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
  }

  // 7. Old backend 404 graceful notice.
  await page.evaluate(() => {
    window.__QQ_GROUPS_SMOKE__.mode404 = true;
    window.__QQ_GROUPS_SMOKE__.remount();
  });
  await section.getByText(/当前运行的后端还没有载入逐群设置接口/).waitFor();

  assert.deepEqual(errors, []);
  console.log('PASS workbench-qq-groups-browser-smoke: defaults, per-group toggles/character/reset, error alert, search/filter, manual add, responsive width, and 404 fallback verified.');
} finally {
  await browser?.close();
  await server.close();
}
