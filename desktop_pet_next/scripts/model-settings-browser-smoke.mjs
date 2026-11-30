// Actual ModelPage + PresetEditor SFCs, isolated in-memory settings port.
// No production backend, model, native window, credential store, or personal Chrome.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({ server: { host: '127.0.0.1', port: 0 } });
const output = resolve('tmp/model-settings-smoke');
const fixtureHtml = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>模型设置隔离验收</title></head>
<body><div id="app"></div><script type="module">
import {createApp, h, ref, markRaw} from '/node_modules/.vite/deps/vue.js';
import ModelPage from '/src/workbench/settings/pages/ModelPage.vue';
import '/src/workbench/ui/workbench.css';
const snapshot = {
  ok:true,status:'configured',providerId:'openai_compatible',protocol:'openai',baseUrl:'https://relay.example/v1',hasApiKey:true,
  chatModel:'main-saved',useForVision:true,standaloneVision:true,visionModel:'vision-saved',
  visionBaseUrl:'https://vision.example/v1',visionApiProtocol:'openai',hasVisionApiKey:true,
  chatThinkingMode:'enabled',chatReasoningEffort:'high',chatMaxOutputTokens:0,timeoutSeconds:120,
  subagent:{mode:'shared_service',model:'child-saved',thinkingMode:'enabled',reasoningEffort:'high',maxOutputTokens:0,timeoutSeconds:120},
  providers:[
    {id:'openai_compatible',label:'兼容服务',protocol:'openai',baseUrl:'',apiKeyRequired:true},
    {id:'anthropic',label:'Anthropic',protocol:'anthropic',baseUrl:'https://api.anthropic.com',apiKeyRequired:true}
  ],
  presets:[{id:'preset-a',name:'现存预设',scope:'bundle',providerId:'anthropic',protocol:'anthropic',baseUrl:'https://preset.example/v1',hasApiKey:true,
    chatModel:'preset-main',useForVision:false,visionModel:'',standaloneVision:false,chatThinkingMode:'enabled',chatReasoningEffort:'high',chatMaxOutputTokens:0,timeoutSeconds:120,
    subagent:{mode:'independent',providerId:'anthropic',protocol:'anthropic',baseUrl:'https://child.example/v1',hasApiKey:true,model:'child',configured:true}}
  ]
};
const state = window.__MODEL_SETTINGS__ = {snapshot,writes:[],probes:[],reads:0,hold:false,failNext:false,empty:false,release:null};
const data=markRaw({
  get:async()=>{state.reads++;return structuredClone(snapshot)},
  post:async(path,body)=>{
    if(path.endsWith('/models')){
      state.probes.push(structuredClone(body));
      return {ok:true,models:state.empty?[]:[body.target==='subagent'?'child-candidate':body.target==='vision'?'vision-candidate':'main-candidate']};
    }
    state.writes.push({path,body:structuredClone(body)});
    if(state.hold)await new Promise(resolve=>{state.release=resolve});
    if(state.failNext){state.failNext=false;return {ok:false,reason:'invalid_config'}}
    if(path.endsWith('/presets-save')){
      const target=snapshot.presets.find(item=>item.id===body.presetId);
      if(target){
        const storedChildKey=target.subagent?.hasApiKey;
        Object.assign(target,body);
        if(target.subagent)target.subagent.hasApiKey=target.subagent.mode==='independent'&&storedChildKey;
      }
      return {ok:true,status:'saved',presetId:target?.id,message:'预设已保存'};
    }else if(body.presetId){
      const target=snapshot.presets.find(item=>item.id===body.presetId);
      for(const [key,value] of Object.entries(target))if(!['id','name','scope','presets','presetId','presetName'].includes(key))snapshot[key]=structuredClone(value);
    }else Object.assign(snapshot,body);
    return {ok:true,status:'configured',message:'已保存'};
  }
});
const visible=ref(true);state.setVisible=value=>{visible.value=value};
createApp({setup:()=>()=>h('div',{class:'fixture'},[visible.value?h(ModelPage,{data,connected:true}):h('p','临时离开模型页')])}).mount('#app');
</script><style>.fixture{height:100%;overflow:auto;padding:24px;--panel-strong:var(--surface);--warn:var(--warning)}</style></body></html>`;
let browser, page;
try {
  await mkdir(output, { recursive: true });
  await server.listen();
  const origin = server.resolvedUrls.local[0];
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  page = await browser.newPage({ viewport: { width: 1280, height: 1000 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(10000);
  const errors = [], outside = [];
  page.on('pageerror', error => { errors.push(error.message); console.error('Fixture page error:', error.message); });
  page.on('requestfailed', request => console.error('Fixture request failed:', request.url(), request.failure()?.errorText));
  page.on('request', request => { if (!request.url().startsWith(origin) && !request.url().startsWith('data:')) outside.push(request.url()); });
  await page.route(origin + '__model_settings_fixture', route => route.fulfill({ contentType: 'text/html; charset=utf-8', body: fixtureHtml }));
  await page.goto(origin + '__model_settings_fixture', { waitUntil: 'domcontentloaded', timeout: 30000 });
  const main = page.locator('.block').filter({ has: page.getByRole('heading', { name: /^主模型/ }) });
  const vision = page.locator('.block').filter({ has: page.getByRole('heading', { name: /^视觉模型/ }) });
  const generation = page.locator('.block').filter({ has: page.getByRole('heading', { name: /^思考与预算/ }) });
  const child = page.locator('.block').filter({ has: page.getByRole('heading', { name: /^子代理/ }) });
  const mainName = main.getByLabel('模型名', { exact: true });
  const visionName = vision.getByLabel('模型名', { exact: true });
  await mainName.waitFor();
  assert.equal(await mainName.inputValue(), 'main-saved');
  assert.equal(await page.locator('.summary-cell').filter({ has: page.locator('.summary-label', { hasText: /^子代理$/ }) }).locator('.summary-value').innerText(), 'child-saved');
  assert.equal(await page.getByRole('button', { name: '保存主模型', exact: true }).count(), 0);
  assert.equal(await page.getByRole('button', { name: '保存视觉模型', exact: true }).count(), 0);

  // Child selection uses its own target and saves immediately without changing main/vision.
  await child.getByRole('button', { name: '读取子代理候选', exact: true }).click();
  await page.getByRole('button', { name: '使用这个模型', exact: true }).click();
  await page.locator('.candidate-list').waitFor({ state: 'detached' });
  const childWrite = await page.evaluate(() => window.__MODEL_SETTINGS__.writes.at(-1).body);
  assert.equal(childWrite.subagent.mode, 'shared_service');
  assert.equal(childWrite.subagent.model, 'child-candidate');
  assert.equal(childWrite.subagent.reasoningEffort, 'high');
  assert.equal('chatModel' in childWrite, false);
  assert.equal(await mainName.inputValue(), 'main-saved');

  await mainName.fill('pending-main');
  await mainName.press('Tab');
  await page.waitForFunction(() => window.__MODEL_SETTINGS__.snapshot.chatModel === 'pending-main');
  await generation.getByLabel(/^思考强度/).selectOption('xhigh');
  await main.getByRole('button', { name: '修改服务商与密钥', exact: true }).click();
  await main.getByLabel('接口地址', { exact: true }).fill('https://pending.example/v1');
  await main.getByLabel(/^协议/).selectOption('responses');
  await main.getByLabel(/^服务商/).selectOption('anthropic');
  await main.getByLabel(/^服务商/).selectOption('openai_compatible');
  assert.equal(await main.getByLabel('接口地址', { exact: true }).inputValue(), 'https://pending.example/v1');
  assert.equal(await main.getByLabel(/^协议/).inputValue(), 'responses');
  assert.equal(await main.getByLabel('主模型名', { exact: true }).inputValue(), 'pending-main');
  await visionName.fill('new-vision');
  await visionName.press('Tab');
  await page.waitForFunction(() => window.__MODEL_SETTINGS__.snapshot.visionModel === 'new-vision');
  assert.equal(await mainName.inputValue(), 'pending-main');
  assert.equal(await generation.getByLabel(/^思考强度/).inputValue(), 'xhigh');
  assert.equal(await main.getByLabel('接口地址', { exact: true }).inputValue(), 'https://pending.example/v1');
  await main.getByRole('button', { name: '收起连接配置', exact: true }).click();
  await main.getByRole('button', { name: '修改服务商与密钥', exact: true }).click();
  assert.equal(await main.getByLabel('接口地址', { exact: true }).inputValue(), 'https://pending.example/v1');
  await page.waitForFunction(() => window.__MODEL_SETTINGS__.snapshot.chatModel === 'pending-main');
  assert.equal(await main.getByLabel('接口地址', { exact: true }).inputValue(), 'https://pending.example/v1');

  await main.getByRole('button', { name: '读取候选', exact: true }).click();
  await page.getByRole('button', { name: '使用这个模型', exact: true }).waitFor();
  const beforeCandidate = await page.evaluate(() => window.__MODEL_SETTINGS__.writes.length);
  await page.evaluate(() => { window.__MODEL_SETTINGS__.hold = true; });
  await page.getByRole('button', { name: '使用这个模型', exact: true }).evaluate(button => { button.click(); button.click(); });
  await page.getByRole('button', { name: '保存中…', exact: true }).waitFor();
  assert.equal(await mainName.isDisabled(), true);
  assert.equal(await page.getByRole('button', { name: '重新读取', exact: true }).isDisabled(), true);
  assert.equal(await page.evaluate(() => window.__MODEL_SETTINGS__.writes.length), beforeCandidate + 1);
  await page.evaluate(() => { window.__MODEL_SETTINGS__.hold = false; window.__MODEL_SETTINGS__.release(); });
  await page.locator('.candidate-list').waitFor({ state: 'detached' });
  assert.equal(await mainName.inputValue(), 'main-candidate');
  assert.equal(await main.getByLabel('接口地址', { exact: true }).inputValue(), 'https://pending.example/v1');
  assert.equal(await generation.getByLabel(/^思考强度/).inputValue(), 'xhigh');

  await vision.getByRole('button', { name: '读取候选', exact: true }).click();
  await page.evaluate(() => { window.__MODEL_SETTINGS__.failNext = true; });
  await page.getByRole('button', { name: '使用这个模型', exact: true }).click();
  await page.getByRole('alert').filter({ hasText: '后端拒绝' }).waitFor();
  assert.equal(await visionName.inputValue(), 'vision-candidate');
  assert.equal(await page.getByRole('button', { name: '使用这个模型', exact: true }).isEnabled(), true);
  await page.getByRole('button', { name: '使用这个模型', exact: true }).click();
  await page.locator('.candidate-list').waitFor({ state: 'detached' });

  // Every dirty form, including expanded connection controls, is submitted once.
  await main.getByLabel('接口地址', { exact: true }).fill('https://relay.example/v1');
  await vision.getByRole('button', { name: '修改视觉开关与服务', exact: true }).click();
  await vision.getByLabel(/^视觉协议/).selectOption('responses');
  await page.getByRole('button', { name: '全部保存并生效', exact: true }).click();
  await page.locator('.unsaved-bar').waitFor({ state: 'detached' });
  const combined = await page.evaluate(() => window.__MODEL_SETTINGS__.writes.at(-1).body);
  assert.equal(combined.protocol, 'responses'); assert.equal(combined.visionApiProtocol, 'responses');
  assert.equal(combined.chatReasoningEffort, 'xhigh');
  assert.equal('apiKey' in combined, false); assert.equal('visionApiKey' in combined, false);
  await page.locator('.fixture').evaluate(element => { element.scrollTop = 0; });
  await page.screenshot({ path: resolve(output, '01-combined-light.png') });

  // Editing keeps the preset's own URL/key; its one Save action also applies it.
  await mainName.fill('pending-after-preset');
  const preset = page.locator('.list-row').filter({ hasText: '现存预设' });
  await preset.getByRole('button', { name: '编辑', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel(/^协议/).selectOption('responses');
  await dialog.getByLabel(/^服务商/).selectOption('openai_compatible');
  assert.equal(await dialog.getByLabel('接口地址', { exact: true }).inputValue(), 'https://preset.example/v1');
  assert.equal(await dialog.getByLabel(/^协议/).inputValue(), 'responses');
  await dialog.getByLabel(/^子代理协议/).selectOption('responses');
  await dialog.getByLabel(/^子代理服务商/).selectOption('openai_compatible');
  assert.equal(await dialog.getByLabel('子代理接口地址', { exact: true }).inputValue(), 'https://child.example/v1');
  await page.screenshot({ path: resolve(output, '02-preset-dialog.png') });
  await dialog.getByRole('button', { name: '保存修改', exact: true }).click();
  await dialog.waitFor({ state: 'detached' });
  await page.waitForFunction(() => window.__MODEL_SETTINGS__.snapshot.chatModel === 'preset-main');
  assert.equal(await mainName.inputValue(), 'preset-main');
  const edited = await page.evaluate(() => window.__MODEL_SETTINGS__.writes.filter(write => write.path.endsWith('/presets-save')).at(-1));
  assert.equal(edited.body.presetId, 'preset-a');
  assert.equal('apiKey' in edited.body, false); assert.equal('apiKey' in edited.body.subagent, false);

  // Preset child list probes the preset; selection edits the draft, Save applies the complete preset.
  await preset.getByRole('button', { name: '编辑', exact: true }).click();
  await dialog.getByLabel(/^子代理怎么用模型/).selectOption('shared_service');
  const writesBeforeProbe = await page.evaluate(() => window.__MODEL_SETTINGS__.writes.length);
  await dialog.getByRole('button', { name: '读取子代理候选', exact: true }).click();
  await dialog.getByRole('button', { name: '选入预设', exact: true }).click();
  assert.equal(await dialog.getByLabel('子模型名', { exact: true }).inputValue(), 'child-candidate');
  assert.equal(await page.evaluate(() => window.__MODEL_SETTINGS__.writes.length), writesBeforeProbe);
  const probe = await page.evaluate(() => window.__MODEL_SETTINGS__.probes.at(-1));
  assert.equal(probe.target, 'subagent'); assert.equal(probe.presetId, 'preset-a');
  assert.equal(probe.baseUrl, 'https://preset.example/v1'); assert.equal(probe.subagent.mode, 'shared_service');
  await page.screenshot({ path: resolve(output, '02b-child-preset.png') });
  await dialog.getByRole('button', { name: '保存修改', exact: true }).click();
  await dialog.waitFor({ state: 'detached' });
  await page.waitForFunction(() => window.__MODEL_SETTINGS__.snapshot.chatModel === 'preset-main');
  const childApplied = await page.evaluate(() => window.__MODEL_SETTINGS__.snapshot.subagent);
  assert.equal(childApplied.mode, 'shared_service'); assert.equal(childApplied.model, 'child-candidate');
  assert.equal(await mainName.inputValue(), 'preset-main');

  await page.evaluate(() => { window.__MODEL_SETTINGS__.empty = true; });
  await main.getByRole('button', { name: '读取候选', exact: true }).click();
  await page.getByText('后端没有返回任何模型名。', { exact: true }).waitFor();
  assert.equal(await mainName.inputValue(), 'preset-main');
  await page.evaluate(() => { window.__MODEL_SETTINGS__.setVisible(false); });
  await page.getByText('临时离开模型页', { exact: true }).waitFor();
  await page.evaluate(() => { window.__MODEL_SETTINGS__.setVisible(true); });
  await mainName.waitFor();
  assert.equal(await mainName.inputValue(), 'preset-main', 're-entry reads persisted truth, not an old form');

  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await page.setViewportSize({ width: 900, height: 950 });
  const overflow = await page.evaluate(() => document.querySelector('.fixture').scrollWidth - document.querySelector('.fixture').clientWidth);
  assert.ok(overflow <= 1, 'no horizontal page overflow at 900px');
  await page.screenshot({ path: resolve(output, '03-dark-900.png') });
  assert.deepEqual(errors, []); assert.deepEqual(outside, []);
  console.log('PASS model settings SFC browser smoke: cross-section and collapsed draft retention, provider/protocol switching, direct candidate save, duplicate/slow/failure retry, combined save, preset editing, empty list, re-entry, light/dark/900px; isolated fixtures only.');
} catch (failure) {
  if (page && !page.isClosed()) {
    console.error('Fixture DOM:', (await page.locator('body').innerText()).slice(0, 5000));
    await page.screenshot({ path: resolve(output, 'failure.png') });
  }
  throw failure;
} finally {
  await browser?.close();
  await server.close();
}
