// Actual App -> live-state -> HTTP transport -> ModelSelector; no production network.
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {createServer} from 'vite';
const {chromium} = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({server:{host:'127.0.0.1',port:0}});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:1440,height:950}});
  page.setDefaultTimeout(10000);
  const errors=[]; page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    const state=window.__MODEL_INTEGRATION__={requests:[],saved:'',revision:0,failOptions:false};
    const json = (data,status=200) => new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json'}});
    window.__WORKBENCH_TEST_HOST__={
      load:async()=>({backendUrl:'http://fixture.invalid',instanceId:'model-test',boundBotId:'one',profileUserId:'owner',sessionId:'desktop',characterPackId:'cecilia'}),
      settings:async()=>{},file:async()=>{},choose:async()=>({items:[]}),
      fetch:async(input,init)=>{
        const url=new URL(input),path=url.pathname.split('/workbench')[1],agent=url.searchParams.get('agent_id')||'';
        const body=init?.body?JSON.parse(String(init.body)):undefined;
        state.requests.push({path,agent,body});
        const snapshot=()=>({ok:true,agent_id:agent,revision:state.revision,override_model:state.saved,default_model:'provider-default',effective_model:state.saved||'provider-default',route_mode:'inherit',applies_to:'new_runs'});
        if(path==='/sessions')return json({ok:true,character:{name:'角色A'},sessions:[{agent_id:'a',label:'模型验收会话',archived:false,status:'running'}],next_cursor:null});
        if(path==='/state')return json({status:'running',job_id:'run-'+agent,execution_epoch:1,state_revision:1,recovery:{}});
        if(path==='/events')return json({events:[],cursor:0,previous_cursor:null,has_more:false});
        if(path==='/history')return json({messages:[],has_more:false,next_before_seq:null});
        if(path==='/goal')return json({ok:true,goal:null,execution:{available:true,armed:false}});
        if(path==='/questions')return json({ok:true,questions:[]});
        if(path==='/model/options')return state.failOptions?json({detail:'workbench_models_fetch_failed'},400):json({ok:true,models:['provider-default','provider-alternative'],candidate_ref:'fixture-ticket'});
        if(path==='/model'){
          if(body){
            if(body.expected_revision!==state.revision)return json({ok:false,reason:'workbench_model_revision_conflict'});
            if(body.model&&body.candidate_ref!=='fixture-ticket')return json({detail:'workbench_model_candidates_expired'},400);
            state.saved=body.model;state.revision++;
          }
          return json(snapshot());
        }
        throw Error('Unexpected isolated endpoint '+path);
      }
    };
  });
  await page.goto(server.resolvedUrls.local[0]+'workbench.html?test=1', {waitUntil:'domcontentloaded',timeout:30000});
  await page.getByRole('button',{name:/^模型验收会话/}).click();
  await page.locator('header').getByRole('heading',{name:'模型验收会话',exact:true}).waitFor();
  await page.getByRole('button',{name:'模型与切换设置'}).click();
  await page.getByRole('button',{name:'provider-alternative',exact:true}).click();
  await page.waitForFunction(()=>!document.querySelector('.model-popover'));
  assert.match(await page.locator('.model-trigger').innerText(),/provider-alternative/);
  await page.getByRole('button',{name:'模型与切换设置'}).click();
  await page.getByRole('button',{name:'provider-alternative',exact:true}).waitFor();
  // A live poll must not replace the stable injected adapter or close this menu.
  await page.waitForTimeout(3000);
  assert.equal(await page.getByRole('region',{name:'模型选择'}).count(),1);
  assert.equal(await page.getByRole('button',{name:'provider-alternative',exact:true}).getAttribute('aria-pressed'),'true');
  const writes=await page.evaluate(()=>window.__MODEL_INTEGRATION__.requests.filter(r=>r.path==='/model'&&r.body));
  assert.equal(writes.length,1);
  assert.deepEqual(writes[0].body,{real_user_id:'owner',user_id:'desktop',character_pack_id:'cecilia',agent_id:'a',model:'provider-alternative',expected_revision:0,candidate_ref:'fixture-ticket'});
  await page.keyboard.press('Escape');
  await page.evaluate(()=>window.__MODEL_INTEGRATION__.failOptions=true);
  await page.getByRole('button',{name:'模型与切换设置'}).click();
  await page.getByRole('alert').filter({hasText:'workbench_models_fetch_failed'}).waitFor();
  assert.match(await page.locator('.model-trigger').innerText(),/provider-alternative/);
  await page.getByRole('button',{name:/跟随默认 动态继承/}).click();
  await page.waitForFunction(()=>!document.querySelector('.model-popover'));
  assert.match(await page.locator('.model-trigger').innerText(),/跟随默认/);
  const out=resolve('tmp/workbench-model-integration');await mkdir(out,{recursive:true});
  await page.screenshot({path:resolve(out,'model-integrated-light.png')});
  await page.keyboard.press('Escape');
  await page.locator('.character-session').filter({hasText:'角色A'}).click();
  await page.getByRole('button',{name:'模型与切换设置'}).click();
  assert.equal(await page.getByRole('button',{name:'打开模型配置…'}).count(),1);
  assert.equal(await page.getByRole('combobox',{name:'下次新运行模型'}).count(),0);
  assert.deepEqual(errors,[]);
  console.log('PASS actual App model integration: lazy read, provider options, scoped CAS save, stable live polling, failed list preserves choice, clear without candidate, role shared entry; fixture only.');
} finally { await browser?.close(); await server.close(); }
