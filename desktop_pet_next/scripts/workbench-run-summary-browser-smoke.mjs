// Actual Vue components and display projection, isolated from live sessions/backends.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('tmp/workbench-run-summary');
const server = await createServer({ cacheDir: `${output}/cache`, optimizeDeps: { entries: ['src/workbench/main.ts'] },
  server: { host: '127.0.0.1', port: 0 }, plugins: [{ name: 'run-summary-fixture',
    resolveId(id) { if (id === '/__run_summary.js') return '\0run-summary'; },
    load(id) { if (id === '\0run-summary') return `export {createApp,h,reactive} from 'vue';
      export {default as ConversationView} from '/src/workbench/conversation/ConversationView.vue';
      import '/src/workbench/ui/workbench.css'; import '/src/workbench/ui/appearance.css'; import '/src/workbench/ui/rich-text.css';`; },
    configureServer(s) { s.middlewares.use('/__run_summary_page', (_req, res) => { res.setHeader('Content-Type', 'text/html');
      res.end('<!doctype html><html data-theme="light" data-palette="sage"><meta charset="utf-8"><body style="margin:0"><div id="fixture"></div><script type="module" src="/@vite/client"></script></body></html>'); }); }
  }] });
let browser;
try {
  await mkdir(output, {recursive:true}); await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless:true});
  const page = await browser.newPage({viewport:{width:1280,height:860},reducedMotion:'reduce'}), errors=[];
  page.on('pageerror', e=>errors.push(e.message)); await page.goto(`${server.resolvedUrls.local[0]}__run_summary_page`);
  await page.evaluate(async()=>{
    const {createApp,h,reactive,ConversationView}=await import('/__run_summary.js');
    const start = Date.now()/1000 - 10;
    const session = reactive({id:'summary',name:'样例',speaker:'伙伴',kind:'agent',status:'running',runId:'r',archived:false,model:''});
    const model = {id:'m',role:'assistant',speaker:'伙伴',time:'16:23',runId:'r',runStartedAt:start,
      phase:'completed',turnStatus:'running',text:'',reasoning:'保留书桌自己的风格，把信息收放整理得轻盈一些。',timing:{elapsed_ms:1600},
      tools:[{id:'t',name:'read_task_output',target:'',status:'completed',duration:'0.2 s',input:{},output:''}]};
    const makeDiff=path=>`--- a/${path}\n+++ b/${path}\n@@ -1 +1 @@\n-before\n+after\n`;
    const edits=Array.from({length:5},(_,i)=>({id:`e${i}`,sequence:i+10,role:'assistant',speaker:'伙伴',time:'16:24',runId:'r',turnStatus:'running',
      runStartedAt:start,text:makeDiff(`src/file${i}.ts`),edit:{path:`src/file${i}.ts`,operation:'update',truncated:false}}));
    edits[0].textTotal=edits[0].text.length+20; edits[0].textOffset=edits[0].text.length; edits[0].edit.truncated=true;
    const final={id:'f',role:'assistant',speaker:'伙伴',time:'16:25',runId:'r',runStartedAt:start,turnStatus:'running',phase:'completed',isFinal:true,text:'这次整理好了，改动明细留在下面，随手点开就能看。'};
    const state=reactive({session,messages:[model,...edits,final],detailed:false,reads:0,failNext:true,stall:false});
    window.fixture=state;
    const more=message=>{
      state.reads++; message.textLoading=true; message.textError='';
      setTimeout(()=>{
        message.textLoading=false;
        if(state.failNext){state.failNext=false;message.textError='样例读取失败';return;}
        if(state.stall)return;
        message.text+=' '; message.textOffset+=1;
        if(state.reads>=3){message.textOffset=null;message.textTotal=message.text.length;message.edit.truncated=false;}
      },20);
    };
    createApp({render:()=>h('main',{class:'workbench',style:'height:100vh;width:100%;max-width:100%;display:flex;flex-direction:column;padding:24px;background:var(--bg)'},[
      h(ConversationView,{session:state.session,messages:state.messages,detailed:state.detailed,resources:[],questions:[],onTextMore:more})])}).mount('#fixture');
  });
  // Start increments, termination freezes. No request row in conversation mode.
  const timer=page.locator('.trace-duration');
  const initial=await timer.innerText();
  await page.waitForFunction(text=>document.querySelector('.trace-duration').textContent!==text,initial);
  assert.equal(await page.locator('.request-details').count(),0);
  assert.equal(await page.locator('.run-edits-note').count(),0,'only finished runs have an edits note');
  await page.evaluate(()=>{const f=window.fixture;f.session.status='completed'; for(const m of f.messages){m.turnStatus='completed';m.runEndedAt=m.runStartedAt+25;}});
  await page.waitForFunction(()=>document.querySelector('.trace-duration').textContent==='用时 25s');
  await page.waitForTimeout(1100); assert.equal(await timer.innerText(),'用时 25s');
  assert.equal(await page.locator('.request-details').count(),0);
  await page.evaluate(()=>{window.fixture.detailed=true;});
  await page.waitForSelector('.request-details');
  await page.locator('.request-details > summary').click();
  const box=await page.locator('.request-popover').boundingBox();
  assert.ok(box && box.x>=0 && box.x+box.width<=1280,'request popover stays within viewport');
  assert.equal(await page.locator('.request-details').evaluate(el=>getComputedStyle(el).opacity),'1');
  await page.locator('.request-details > summary').click();
  await page.evaluate(()=>{window.fixture.detailed=false;});
  // Manual trace state is preserved; open for the quiet screenshot if necessary.
  const history=page.locator('.run-work-summary');
  if(!(await history.evaluate(el=>el.open))) await history.locator(':scope > summary').click();
  assert.equal(await page.locator('.reasoning-preview').count(),1);
  assert.equal(await page.locator('.tool-target').innerText(),'读取任务输出');
  await page.locator('.run-edits-note > summary').click();
  assert.equal(await page.locator('.run-edit-row').count(),4);
  assert.match(await page.locator('.run-edits-totals').innerText(),/已统计\s*\+4\s*-4/,'keep known counts while a legacy preview is incomplete');
  await page.getByRole('button',{name:'还有 1 个文件'}).click();
  assert.equal(await page.locator('.run-edit-row').count(),5);
  const first=page.locator('.run-edit-row').first();
  await first.locator(':scope > summary').click();
  await page.waitForSelector('.run-edit-hint.error');
  await page.waitForTimeout(150); assert.equal(await page.evaluate(()=>window.fixture.reads),1,'failed page does not loop');
  await page.getByRole('button',{name:'重试读取差异'}).click();
  await page.waitForFunction(()=>window.fixture.reads===3 && !window.fixture.messages[1].textLoading);
  assert.equal(await first.locator('.diff-file').count(),1);
  await page.waitForSelector('.run-edits-totals');
  // An unchanged page also cannot loop.
  await page.evaluate(()=>{const f=window.fixture,m=f.messages[1];f.stall=true;m.textOffset=m.text.length;m.textTotal=m.text.length+10;});
  await page.waitForFunction(()=>window.fixture.reads===4 && !window.fixture.messages[1].textLoading);
  await page.waitForTimeout(150); assert.equal(await page.evaluate(()=>window.fixture.reads),4);
  await page.evaluate(()=>{const m=window.fixture.messages[1];m.textOffset=null;m.textTotal=m.text.length;});
  // Four schemes / both brightness modes, plus narrow viewport. Screenshots are isolated fixtures, not live desktop.
  for(const palette of ['sage','character','blue','rose']) for(const theme of ['light','dark']){
    await page.evaluate(({palette,theme})=>{document.documentElement.dataset.palette=palette;document.documentElement.dataset.theme=theme;},{palette,theme});
    await page.waitForTimeout(60);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,`${palette}/${theme} root overflow`);
    if(['sage','character'].includes(palette)) await page.screenshot({path:resolve(output,`${palette}-${theme}.png`)});
  }
  await page.setViewportSize({width:480,height:850});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'narrow root overflow');
  // A historical run without an end event cannot keep counting to the present.
  await page.evaluate(()=>{const f=window.fixture;f.messages.unshift({id:'stale',role:'assistant',speaker:'伙伴',time:'',text:'旧请求',runId:'stale',runStartedAt:100,turnStatus:'running',phase:'failed'});});
  await page.waitForFunction(()=>document.querySelectorAll('.run-work-summary').length===2);
  assert.equal(await page.locator('.run-work-summary').first().locator('.trace-duration').count(),0,'no live wall clock for stale historical run');
  // A new session must not inherit the preceding run's edits.
  await page.evaluate(()=>{const f=window.fixture;f.session={...f.session,id:'new',runId:undefined};f.messages=[{id:'plain',role:'assistant',speaker:'伙伴',time:'',text:'普通聊天'}];});
  await page.waitForFunction(()=>!document.querySelector('.run-edits-note'));
  assert.deepEqual(errors,[]);
  console.log('PASS run-summary: live/frozen clock, quiet/trace switch, opaque request popover, edits disclosure/paging/retry/no-loop, eight theme variants, narrow/session reset.');
} finally { if(browser) await browser.close(); await server.close(); }
