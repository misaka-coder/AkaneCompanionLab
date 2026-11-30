// Real Vue/controller + explicit development fixture. No production backend/model.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({server:{host:'127.0.0.1',port:0}});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1400,height:980}}), errors=[];
  page.setDefaultTimeout(9000);page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{
    if(window.top!==window)return;
    const data=window.__RECOVERY_FIXTURE__={requests:[],controlDelay:0,conflict:false,snapshots:{
      '':{ok:true,status:'queued',run_id:'role-original',execution_epoch:0,state_revision:'opaque-role',
        recovery:{stage:'queued',reason:'service_cooldown',actual_attempts:null,continuable:false,stoppable:true,continue_block_reason:'original_queue_owned'},maintenance:{}},
      a:{ok:true,status:'failed',run_id:'agent-original',execution_epoch:3,state_revision:8,
        recovery:{stage:'manual_required',reason:'retry_exhausted',last_failure:{kind:'rate_limit',message:'安全失败摘要'},actual_attempts:2,continuable:true,stoppable:true},
        maintenance:{state:'needs_attention',history_preserved:true,committed:false,actual_attempts:0,last_reason:'summary_incomplete'}}
    }};
    window.__WORKBENCH_TEST_HOST__={
      load:async()=>({backendUrl:'http://fixture.invalid',instanceId:'fixture',boundBotId:'bot',profileUserId:'owner',sessionId:'desktop',characterPackId:'cecilia'}),
      settings:async()=>{},choose:async()=>({items:[]}),file:async()=>{},
      fetch:async(input,init)=>{
        const url=new URL(input),path=url.pathname.split('/workbench')[1],agent=url.searchParams.get('agent_id') || '';
        const body=init?.body?JSON.parse(init.body):null;data.requests.push({path,agent,body});
        const json=(v,status=200)=>new Response(JSON.stringify(v),{status,headers:{'Content-Type':'application/json'}});
        if(path==='/sessions')return json({ok:true,character:{name:'角色'},sessions:[{agent_id:'a',label:'恢复工作会话',archived:false,status:'failed'}],next_cursor:0});
        if(path==='/state')return json(data.snapshots[agent]);
        if(path==='/events')return json({ok:true,events:[],has_more:false});
        if(path==='/goal')return json({ok:true,goal:null,execution:{available:true,armed:false,status:'unarmed'}});
        if(path==='/questions')return json({ok:true,questions:[]});
        if(path==='/history')return json({ok:true,messages:[],has_more:false});
        if(path==='/stop' || path==='/continue'){
          if(data.controlDelay)await new Promise(r=>setTimeout(r,data.controlDelay));
          if(data.conflict){data.snapshots[agent].state_revision++;return json({detail:'revision_conflict'},409);}
          return json({ok:true,status:'accepted'},202); // deliberately no execution transition
        }
        throw Error('Unexpected fixture endpoint '+path);
      }
    };
  });
  await page.goto(server.resolvedUrls.local[0]+'workbench.html?test=1');
  const bar=page.getByRole('status',{name:'运行恢复状态'});
  await page.getByRole('heading',{name:'角色',exact:true}).waitFor();
  assert.equal(await bar.count(),0,'conversation has no persistent recovery or maintenance panel');
  await page.getByRole('tab',{name:'轨迹',exact:true}).click();
  await bar.getByText('已排队',{exact:true}).waitFor();
  assert.equal(await bar.getByText('等待服务恢复',{exact:true}).count(),0,'cooldown reason cannot invent a waiting stage');
  assert.equal(await bar.getByRole('button',{name:'继续原运行'}).count(),0);
  await bar.getByRole('button',{name:'停止原运行'}).click();
  await page.waitForFunction(()=>window.__RECOVERY_FIXTURE__.requests.some(r=>r.path==='/stop'));
  const stop=await page.evaluate(()=>window.__RECOVERY_FIXTURE__.requests.find(r=>r.path==='/stop'));
  assert.equal(stop.body.run_id,'role-original');assert.equal(stop.body.expected_revision,'opaque-role');assert.equal(stop.body.expected_execution_epoch,0);
  await page.locator('.session-row').filter({hasText:'恢复工作会话'}).click();
  assert.equal(await bar.count(),0,'switching sessions returns to the uncluttered conversation');
  await page.getByRole('tab',{name:'轨迹',exact:true}).click();
  await bar.getByText('需要手动处理',{exact:true}).waitFor();
  await bar.getByText('原始历史已保留。',{exact:true}).waitFor();
  await page.getByRole('textbox',{name:'消息内容'}).fill('保留的下一轮草稿');
  await page.evaluate(()=>window.__RECOVERY_FIXTURE__.controlDelay=350);
  const resume=bar.getByRole('button',{name:'继续原运行'});
  await resume.click();assert.equal(await resume.isDisabled(),true);
  await page.waitForFunction(()=>window.__RECOVERY_FIXTURE__.requests.filter(r=>r.path==='/continue').length===1);
  await page.waitForTimeout(450);
  await bar.getByText('需要手动处理',{exact:true}).waitFor(); // receipt did not become running
  assert.equal(await page.getByRole('textbox',{name:'消息内容'}).inputValue(),'保留的下一轮草稿');
  await page.evaluate(()=>{window.__RECOVERY_FIXTURE__.controlDelay=0;window.__RECOVERY_FIXTURE__.conflict=true;});
  await resume.click();await bar.getByText(/revision_conflict/).waitFor();
  const controls=await page.evaluate(()=>window.__RECOVERY_FIXTURE__.requests.filter(r=>r.path==='/continue'));
  assert.equal(controls.length,2);assert.equal(controls[0].body.request_id,controls[1].body.request_id);
  assert.equal(controls[0].body.run_id,'agent-original');assert.equal(controls[0].body.expected_execution_epoch,3);assert.equal(controls[0].body.expected_revision,8);
  assert.equal(await page.evaluate(()=>window.__RECOVERY_FIXTURE__.requests.some(r=>r.path==='/messages')),false);
  await page.evaluate(()=>{
    const s=window.__RECOVERY_FIXTURE__.snapshots.a;s.recovery={stage:'waiting_service',reason:'service_cooldown',actual_attempts:0,next_retry_at:Date.now()/1000+60,stoppable:true,continuable:false};
    s.maintenance={state:'compacted',committed:false,history_preserved:true};s.state_revision++;
  });
  await bar.getByText('等待服务恢复',{exact:true}).waitFor();
  await bar.getByText(/压缩状态待确认/).waitFor();
  await bar.getByText(/不保证自动执行/).waitFor();
  assert.equal(await bar.getByText('摘要已完整提交。',{exact:true}).count(),0);
  await mkdir(resolve('tmp/workbench-recovery'),{recursive:true});
  await page.setViewportSize({width:1024,height:720});
  const bounds=await page.getByRole('textbox',{name:'消息内容'}).boundingBox();
  assert.ok(bounds && bounds.y>=0 && bounds.y+bounds.height<=720,'recovery details cannot push composer out of the viewport');
  await page.screenshot({path:resolve('tmp/workbench-recovery/waiting.png'),fullPage:true});
  assert.equal(await bar.evaluate(node=>!!node.closest('.conversation-scroll')),true,'diagnostics scroll with the trace');
  await page.getByRole('tab',{name:'对话',exact:true}).click();
  assert.equal(await bar.count(),0);
  await page.screenshot({path:resolve('tmp/workbench-recovery/conversation.png'),fullPage:true});
  await page.getByRole('tab',{name:'轨迹',exact:true}).click();
  await page.evaluate(()=>{const s=window.__RECOVERY_FIXTURE__.snapshots.a;s.maintenance.committed=true;s.state_revision++;});
  await bar.getByText('摘要已完整提交。',{exact:true}).waitFor();
  await page.evaluate(()=>{const s=window.__RECOVERY_FIXTURE__.snapshots.a;s.recovery={stage:'retrying',actual_attempts:1,stoppable:true,continuable:false};s.state_revision++;});
  await bar.getByText('正在短重试',{exact:true}).waitFor();
  await page.evaluate(()=>{const s=window.__RECOVERY_FIXTURE__.snapshots.a;s.recovery={};s.maintenance={};s.status='idle';s.state_revision++;});
  await bar.getByText('正在短重试',{exact:true}).waitFor({state:'detached'});
  await page.reload();await page.getByRole('heading',{name:'角色',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.__RECOVERY_FIXTURE__.requests.some(r=>r.path==='/continue')),false,'re-entry never replays continue automatically');
  assert.deepEqual(errors,[]);
  console.log('Recovery browser smoke passed: role opaque stop, cooldown not waiting, manual continue/CAS, duplicate lock, accepted not recovered, no input replay, maintenance commit gating, retrying/clear and re-entry.');
} finally {
  await browser?.close();await server.close();
}
