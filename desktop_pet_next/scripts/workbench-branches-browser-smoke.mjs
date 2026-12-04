// Real App/editor/HTTP transport in isolated Edge. Hold the mutation open until
// we can inspect the waiting UI; no real agent, model or memory is accessed.
import assert from 'node:assert/strict';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({server:{host:'127.0.0.1',port:0,hmr:false,watch:null}});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:1350,height:900}});
  const errors=[]; page.on('pageerror', error=>errors.push(error.message));
  await page.addInitScript(()=>{
    const f = window.__branchFixture = {bodies:[],sessions:[],fail:true};
    const json = data => Response.json(data);
    window.__WORKBENCH_TEST_HOST__ = {
      load: async()=>({backendUrl:'http://fixture.invalid',instanceId:'branch-smoke',boundBotId:'one',profileUserId:'owner',sessionId:'desktop',characterPackId:'cecilia'}),
      settings:async()=>{},file:async()=>{},choose:async()=>({items:[]}),
      fetch:async(input,init)=>{
        const url=new URL(input), path=url.pathname.split('/workbench')[1];
        if (path==='/sessions') return json({ok:true,character:{name:'角色'},sessions:f.sessions,next_cursor:0});
        if (path==='/state') return json({status:'idle',recovery:{}});
        if (path==='/events') {
          const events=url.searchParams.get('agent_id') || Number(url.searchParams.get('after')) ? [] : [
            {type:'input',sequence:7,at:1,run_id:'r',content_length:0,data:{text:'原消息',initial_input:true}},
            {type:'model_start',sequence:8,at:2,run_id:'r',content_length:0,data:{}},
            {type:'final',sequence:9,at:3,run_id:'r',content_length:0,data:{text:'已持久记录的回复',status:'completed',fork_after_available:true}},
          ];
          return json({ok:true,events,has_more:false,cursor:9,previous_cursor:7});
        }
        if (path==='/history') {
          const pure=url.searchParams.get('agent_id')==='pure' && url.searchParams.get('view')==='fork_prefix';
          return json({messages:pure?[{seq_no:1,role:'user',content:'原消息',timestamp:1},
            {seq_no:2,role:'assistant',content:'已持久记录的回复',timestamp:2}]:[],has_more:false,next_before_seq:null});
        }
        if (path==='/questions') return json({ok:true,questions:[]});
        if (path==='/goal') return json({ok:true,goal:null});
        if (path==='/branches') {
          f.bodies.push(JSON.parse(init.body));
          await new Promise(resolve=>{f.release=resolve;});
          if (f.bodies.at(-1).mode==='fork_after') {
            const branch={mode:'fork_after',source_agent_id:'',event_id:'event:9',prefix_history_available:true};
            f.sessions.push({agent_id:'pure',label:'节点分支',archived:false,status:'idle',branch});
            return json({ok:true,agent_id:'pure',branch,duplicate:false});
          }
          if (f.fail) { f.fail=false; throw Error('connection_lost_before_receipt'); }
          f.sessions=[{agent_id:'new',label:'修改后的对话',archived:false,status:'idle'}];
          return json({ok:true,agent_id:'new',run_id:'submitted'});
        }
        throw Error('unexpected fixture endpoint: '+path);
      },
    };
  });
  await page.goto(server.resolvedUrls.local[0]+'workbench.html?test=1');
  const original=page.getByText('原消息',{exact:true}); await original.hover();
  await page.getByRole('button',{name:'编辑消息',exact:true}).click();
  const draft=page.getByLabel('编辑消息内容'); await draft.fill('保留我的修改');
  await page.getByRole('button',{name:'保存并发送',exact:true}).click();
  await page.getByRole('status').filter({hasText:'正在创建分支并提交修改'}).waitFor();
  assert.equal(await draft.getAttribute('readonly'),'');
  assert.ok(await page.getByRole('button',{name:'正在提交…'}).isDisabled());
  await page.locator('.message-editor').evaluate(form=>form.requestSubmit());
  // Keep the UI under a genuinely slow response and check it still owns the draft.
  await page.waitForTimeout(1600);
  assert.equal(await page.evaluate(()=>window.__branchFixture.bodies.length),1);
  await page.evaluate(()=>window.__branchFixture.release());
  await page.getByRole('alert').filter({hasText:'connection_lost_before_receipt'}).waitFor();
  assert.equal(await draft.inputValue(),'保留我的修改');
  await page.getByRole('button',{name:'保存并发送'}).click();
  await page.waitForFunction(()=>window.__branchFixture.bodies.length===2);
  await page.evaluate(()=>window.__branchFixture.release());
  await page.locator('header').getByRole('heading',{name:'修改后的对话',exact:true}).waitFor();
  const [first,retry]=await page.evaluate(()=>window.__branchFixture.bodies);
  assert.equal(first.request_id,retry.request_id); assert.equal(retry.event_id,'event:7');
  assert.equal(retry.text,'保留我的修改');
  await page.locator('.session-row').filter({hasText:'角色'}).first().click();
  await page.getByText('已持久记录的回复',{exact:true}).hover();
  const fork=page.getByRole('button',{name:'从这里分支',exact:true});
  assert.equal(await fork.count(),1); // old input had no capability bit
  await fork.click(); await page.getByRole('status').filter({hasText:'正在创建分支…'}).waitFor();
  assert.ok(await fork.isDisabled());
  await page.evaluate(()=>window.__branchFixture.release());
  await page.locator('header').getByRole('heading',{name:'节点分支',exact:true}).waitFor();
  await original.waitFor();
  await page.getByText('已持久记录的回复',{exact:true}).waitFor();
  assert.equal(await page.getByText('这是一个新的工作会话',{exact:false}).count(),0);
  await page.getByRole('button',{name:'分支来源',exact:true}).click();
  await original.waitFor();
  const body=await page.evaluate(()=>window.__branchFixture.bodies.at(-1));
  assert.equal(body.mode,'fork_after'); assert.equal(body.event_id,'event:9');
  assert.equal('text' in body,false); assert.deepEqual(errors,[]);
  console.log('PASS: slow edit resend, preserved draft + same-key retry, checkpoint-only pure fork of merged final, origin navigation');
} finally { await browser?.close(); await server.close(); }
