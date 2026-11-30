// Real Vue components, isolated fixture. No native calls, backend, account or model.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const fixture = `<!doctype html><html><body><div id="app"></div><script type="module" src="/__navigation_fixture.js"></script></body></html>`;
const fixtureModule = `
import {createApp,ref,reactive,h} from 'vue';
import Rail from '/src/workbench/ui/NavigationRail.vue';
import Sidebar from '/src/workbench/sessions/SessionSidebar.vue';
import '/src/workbench/ui/workbench.css';
import '/src/workbench/ui/appearance.css';
const sessions=reactive([{id:'character',name:'真实角色',kind:'character',status:'idle',archived:false},{id:'a',name:'alpha工作',kind:'agent',status:'running',archived:false,projectSummary:{available:true,project_id:'p',name:'实际项目'}},{id:'b',name:'第二工作',kind:'agent',status:'completed',archived:false,projectSummary:{available:true,project_id:'p',name:'实际项目'}}]);
createApp({setup(){
  const selected=ref('character'),archived=ref(false),avatar=ref(''),query=ref(''),resources=ref(false),appearance=ref(false),roomsOpen=ref(false),cornerOpen=ref(false),memoryOpen=ref(false),settingsOpen=ref(false),scope=ref('one');
  window.fixture={sessions,selected,archived,avatar,query,scope,events:[]}; const event=name=>window.fixture.events.push(name);
  return ()=>h('main',{class:'workbench'},[
    h(Rail,{resourcesOpen:resources.value,appearanceOpen:appearance.value,roomsOpen:roomsOpen.value,cornerOpen:cornerOpen.value,memoryOpen:memoryOpen.value,settingsOpen:settingsOpen.value,onChat:()=>{roomsOpen.value=false;cornerOpen.value=false;memoryOpen.value=false;settingsOpen.value=false;event('chat');},onRooms:()=>{settingsOpen.value=false;cornerOpen.value=false;memoryOpen.value=false;roomsOpen.value=!roomsOpen.value;event('rooms');},onCorner:()=>{settingsOpen.value=false;roomsOpen.value=false;memoryOpen.value=false;cornerOpen.value=!cornerOpen.value;event('corner');},onMemory:()=>{settingsOpen.value=false;roomsOpen.value=false;cornerOpen.value=false;memoryOpen.value=!memoryOpen.value;event('memory');},onResources:()=>resources.value=!resources.value,onAppearance:()=>appearance.value=!appearance.value,onSettings:()=>{roomsOpen.value=false;cornerOpen.value=false;memoryOpen.value=false;settingsOpen.value=!settingsOpen.value;event('settings');}}),
    h(Sidebar,{sessions,selectedId:selected.value,archived:archived.value,query:query.value,scopeKey:scope.value,characterAvatar:avatar.value,onSelect:id=>selected.value=id,onToggleArchived:()=>archived.value=!archived.value,onCreate:()=>event('create'),onOpenSearch:()=>event('search')}),
    h('section',{class:'workbench-main'},[h('h1','隔离导航组件验收')])
  ]);
}}).mount('#app');`;
const server = await createServer({ cacheDir:'tmp/workbench-navigation/vite-cache', optimizeDeps:{entries:['src/workbench/main.ts']}, server: { host:'127.0.0.1',port:0 }, plugins:[{ name:'navigation-fixture',resolveId(id){if(id==='/__navigation_fixture.js')return '\0navigation-fixture';},load(id){if(id==='\0navigation-fixture')return fixtureModule;},configureServer(s){ s.middlewares.use('/navigation-fixture.html',(_req,res)=>{res.setHeader('Content-Type','text/html; charset=utf-8');res.end(fixture);}); } }] });
let browser;
const out = resolve('tmp/workbench-navigation');
try {
  await server.listen(); await mkdir(out,{recursive:true});
  browser = await chromium.launch({channel:'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:900}}); page.setDefaultTimeout(12000);
  const errors=[];page.on('pageerror',e=>{errors.push(e.message); console.error(e.message);});
  // Warm Vite's real application graph before the fixture's Vue import.
  await page.goto(`${server.resolvedUrls.local[0]}workbench.html?demo=1`,{waitUntil:'domcontentloaded',timeout:60000});
  await page.locator('.session-sidebar').waitFor();
  await page.goto(`${server.resolvedUrls.local[0]}navigation-fixture.html`,{waitUntil:'domcontentloaded',timeout:60000});
  const rail=page.getByRole('navigation',{name:'书桌功能导航'});await rail.waitFor();
  assert.equal(await rail.locator('.rail-button').count(),7);
  const chat=rail.getByRole('button',{name:'对话',exact:true});await chat.click();
  assert.equal(await chat.getAttribute('aria-current'),'page');
  const roomsButton=rail.getByRole('button',{name:'协作',exact:true});
  await roomsButton.click();
  assert.equal(await roomsButton.getAttribute('aria-current'),'page');
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),true);
  await roomsButton.click();
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),false);
  const cornerButton=rail.getByRole('button',{name:'她的角落',exact:true});
  await cornerButton.click();
  assert.equal(await cornerButton.getAttribute('aria-current'),'page');
  assert.equal(await chat.getAttribute('aria-current'),null);
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),true);
  await cornerButton.click();
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),false);
  const memoryButton=rail.getByRole('button',{name:'她的记忆',exact:true});
  await memoryButton.click();
  assert.equal(await memoryButton.getAttribute('aria-current'),'page');
  assert.equal(await chat.getAttribute('aria-current'),null);
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),true);
  await memoryButton.click();
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),false);
  const settingsButton=rail.getByRole('button',{name:'设置',exact:true});
  await settingsButton.click();
  assert.equal(await settingsButton.getAttribute('aria-expanded'),'true');
  assert.equal(await settingsButton.getAttribute('aria-current'),'page');
  assert.equal(await chat.getAttribute('aria-current'),null);
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),true);
  await settingsButton.click();
  assert.equal(await settingsButton.getAttribute('aria-expanded'),'false');
  assert.equal(await rail.getByRole('button',{name:'手边 · 当前会话文件与产物'}).isDisabled(),false);
  assert.deepEqual(await page.evaluate(()=>window.fixture.events),['chat','rooms','rooms','corner','corner','memory','memory','settings','settings']);
  const resource=rail.getByRole('button',{name:'手边 · 当前会话文件与产物'});await resource.click();assert.equal(await resource.getAttribute('aria-pressed'),'true');
  const appearance=rail.getByRole('button',{name:'外观 · 书桌配色与背景'});await appearance.click();assert.equal(await appearance.getAttribute('aria-pressed'),'true');
   assert.equal(await page.locator('.session-row .session-avatar.agent').count(),0);
  assert.equal(await page.locator('.session-row .session-avatar.character').innerText(),'真');
       const firstWork=page.locator('.project-session-children .session-row').first();
       assert.equal(await firstWork.locator('.session-row-name').innerText(),'alpha工作');
       assert.equal(await firstWork.locator('.session-status').innerText(),'正在执行');
       assert.equal(await firstWork.locator('.session-description').innerText(),'工作会话');
       await page.evaluate(()=>{window.fixture.sessions[1].summary='梳理接口契约';});
       assert.equal(await firstWork.locator('.session-description').innerText(),'梳理接口契约');
       await page.evaluate(()=>{window.fixture.sessions[1].summary='';});
       assert.equal(await firstWork.evaluate(el=>getComputedStyle(el).display),'grid');
   assert.equal(await firstWork.evaluate(el=>getComputedStyle(el).padding),'9px 7px');
  await page.locator('.session-row').filter({hasText:'alpha工作'}).click();assert.equal(await page.evaluate(()=>window.fixture.selected.value),'a');
   const group=page.locator('.project-group-toggle').filter({hasText:'实际项目'});await group.click();assert.equal(await group.getAttribute('aria-expanded'),'false');
  await page.evaluate(()=>window.fixture.query.value='alpha');assert.equal(await group.getAttribute('aria-expanded'),'true');
  await page.evaluate(()=>window.fixture.query.value='');assert.equal(await group.getAttribute('aria-expanded'),'false');
  await page.evaluate(()=>window.fixture.scope.value='two');assert.equal(await group.getAttribute('aria-expanded'),'true');
  await page.getByRole('button',{name:'搜索会话',exact:true}).click();await page.getByRole('button',{name:/新建工作会话/}).click();
  await page.getByRole('button',{name:'归档当前会话',exact:true}).click();
  await page.getByRole('button',{name:'取消',exact:true}).click();
  await page.getByRole('button',{name:'已归档会话',exact:true}).click();await page.getByRole('button',{name:'返回会话列表'}).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.fixture.events),['chat','rooms','rooms','corner','corner','memory','memory','settings','settings','search','create']);
  await page.evaluate(()=>window.fixture.avatar.value='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=');
  await page.waitForFunction(()=>document.querySelector('.character-session img')?.naturalWidth>0);assert.equal(await page.locator('.session-avatar.agent img').count(),0);
  await page.evaluate(()=>window.fixture.avatar.value='data:image/png;base64,invalid');await page.waitForFunction(()=>!document.querySelector('.character-session img'));
  assert.equal(await page.locator('.character-session .session-avatar').innerText(),'真');
  assert.equal(await page.locator('.sidebar-character').count(), 0);
  await page.locator('.character-session').click();assert.equal(await page.evaluate(()=>window.fixture.selected.value),'character');
  await page.locator('.session-row').filter({hasText:'alpha工作'}).click();
   assert.match(await firstWork.evaluate(el=>getComputedStyle(el).boxShadow),/inset/);
   for(const theme of ['light','dark']) { await page.evaluate(t=>{document.documentElement.dataset.theme=t;document.documentElement.dataset.palette='character'},theme);await page.screenshot({path:resolve(out,`navigation-${theme}.png`)}); }
  await page.setViewportSize({width:760,height:650});await page.screenshot({path:resolve(out,'navigation-760.png')});
   await page.evaluate(()=>{window.fixture.sessions[1].status='approval';window.fixture.sessions[1].projectSummary.pending=true;});
   await page.waitForFunction(()=>document.querySelector('.session-status.approval'));
   assert.equal(await firstWork.locator('.session-status').innerText(),'等待审批');
   assert.match(await firstWork.locator('.session-description').innerText(),/项目切换下次生效/);
   await page.evaluate(()=>window.fixture.sessions[1].projectSummary=undefined);
   await page.locator('.project-group-toggle').filter({hasText:'项目待确认'}).waitFor();
   await page.evaluate(()=>window.fixture.sessions.splice(0));
   await page.getByText('这里还没有会话。',{exact:true}).waitFor();
   await page.evaluate(()=>window.fixture.query.value='missing');
   await page.getByText('没有找到匹配的会话。',{exact:true}).waitFor();
  assert.deepEqual(errors,[]);console.log('PASS navigation V10: 4 rail actions with in-desk settings toggle, name/status/project grid without agent avatars, real selection/group/search/archive/buddy events, native-free initial fallback, supplied image/load-failure recovery, light/dark screenshots.');
} finally { await browser?.close();await server.close(); }
