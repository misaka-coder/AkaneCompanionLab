// Actual Vue page, disposable browser, in-memory ports only. No NapCat, account, backend, or messages.
import assert from 'node:assert/strict';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const entry = '/__qq_onboarding_entry.js';
const fixture = `
import { createApp, h } from 'vue';
import MessagesPage from '/src/workbench/settings/pages/MessagesPage.vue';
import '/src/workbench/ui/workbench.css';
const state = window.fixture = {calls: [], probes: 0, legacy: false, fail: false,
  profile: {ok:true, enabled:true, botQq:'', masterQq:'', onebotPort:3003, requiresRestart:false}};
const qqPort = {async run(action, input) {
  state.calls.push({action, input});
  if (action === 'profileStatus' && state.legacy) return {ok:false, reason:'local_qq_profile_not_managed'};
  if (action === 'profileSave' && state.fail) return {ok:false, reason:'local_qq_profile_failed'};
  if (action === 'profileSave') Object.assign(state.profile, input, {enabled:true,requiresRestart:true});
  if (action === 'profileDisable') Object.assign(state.profile,{enabled:false,requiresRestart:true});
  if (action.startsWith('profile')) return {...state.profile, token:'fixture-not-for-display'};
  return {ok:true,installed:true,configured:action==='start',launched:action==='openLogin',backendPort:12100, directory:'synthetic-shell'};
}};
const data = {async get(p) { if(p === '/qq/napcat/status') return {data:{enabled:!!state.profile.botQq, bot_qq:state.profile.botQq,onebot_http_url:'http://127.0.0.1:3003'}}; return {ok:true, groups:[], defaults:{}}; },
  async post(p) { if (p !== '/qq/self-check') throw Error('unexpected write'); state.probes++; return {data:{ok:true, bot_qq:state.profile.botQq, checks:{bridge_enabled:true,url_reachable:true,login_info:true,account_online:true,send_test:'not_tested'}}}; }};
createApp({ render: () => h(MessagesPage,{qqPort, data, connected:true}) }).mount('#app');`;
const server = await createServer({ server:{host:'127.0.0.1',port:0}, optimizeDeps:{ entries:['src/workbench/settings/pages/MessagesPage.vue'] }, plugins:[{
  name:'qq-onboarding-fixture', resolveId: id => id === entry ? entry : null, load: id => id === entry ? fixture : null,
  configureServer(s) { s.middlewares.use((req,res,next) => {
    if(req.url !== '/__qq_onboarding') return next();
    res.setHeader('Content-Type','text/html;charset=utf-8'); res.end('<!doctype html><meta charset="utf-8"><div id="app"></div><script type="module" src="'+entry+'"></script>');
  }); }
}]});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page = await browser.newPage({ viewport:{width:760,height:960} });
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  const button = name => page.getByRole('button',{name,exact:true});
  await page.goto(server.resolvedUrls.local[0]+'__qq_onboarding');
  await page.getByText(/尚未设置机器人 QQ/).waitFor();
  assert.equal(await button('保存并启用').isDisabled(),true);
  assert.equal(await button('扫码登录').isDisabled(),true);
  await button('选择 NapCat 目录').click();
  await page.getByLabel('机器人 QQ 号').fill('12345678');
  await page.getByLabel('主人 QQ 号（可选）').fill('12345678');
  assert.equal(await button('保存并启用').isDisabled(),true);
  await page.getByLabel('主人 QQ 号（可选）').fill('');
  await page.getByLabel('OneBot 本机端口').fill('12100');
  assert.equal(await button('保存并启用').isDisabled(),true);
  await page.getByLabel('OneBot 本机端口').fill('3456');
  await page.evaluate(() => { window.fixture.fail = true; });
  await button('保存并启用').click();
  await page.locator('.note.error[role="alert"]').first().waitFor();
  assert.equal(await button('扫码登录').isDisabled(),true);
  await page.evaluate(() => { window.fixture.fail = false; });
  await button('保存并启用').click();
  await page.getByText(/配置已保存，当前进程未切换/).waitFor();
  assert.equal(await button('扫码登录').isDisabled(),true);
  assert.deepEqual(await page.evaluate(() => window.fixture.calls.filter(c=>c.action==='profileSave').at(-1).input),{botQq:'12345678',masterQq:'',onebotPort:3456});
  await button('重新检查').click();
  assert.equal(await button('扫码登录').isDisabled(),true);
  await page.evaluate(() => {window.fixture.profile.requiresRestart = false;}); // simulate relaunch
  await button('重新检查').click();
  await button('扫码登录').click();
  await page.getByText(/扫那个窗口里的二维码/).waitFor();
  await button('只配置并启动').click();
  await page.getByText(/这份 NapCat 的连接配置和当前 Bot 对得上/).waitFor();
  await page.locator('.summary').getByRole('button',{name:'重新读取'}).click();
  assert.equal(await page.evaluate(() => window.fixture.probes),0);
  await button('运行通道自检').click();
  await page.getByText('自检通过',{exact:true}).waitFor();
  await page.getByText(/真实消息收发：未验证/).waitFor();
  await button('关闭 QQ 桥接').click();
  await page.getByText(/QQ 桥接已设为关闭/).waitFor();
  assert.equal(await button('扫码登录').isDisabled(),true);
  assert.equal(await page.evaluate(() => window.fixture.probes),1);
  assert.equal(await page.getByText('fixture-not-for-display').count(),0);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.evaluate(() => {window.fixture.legacy = true;});
  await button('重新检查').click();
  await button('保存并启用').waitFor({state:'hidden'});
  await button('扫码登录').click();
  assert.deepEqual(errors,[]);
  console.log('PASS portable empty → select → validate → write failure → save → restart required → mock login → configure → explicit self-check → disable; legacy fallback. No real messages.');
} finally { await browser?.close(); await server.close(); }
