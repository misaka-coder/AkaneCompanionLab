// Real App/SFC/transport, isolated deferred HTTP fixture; never contacts a live backend.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({cacheDir:'tmp/workbench-session-intents/vite-cache', optimizeDeps:{entries:['src/workbench/main.ts']},
  server:{host:'127.0.0.1',port:0,watch:null,hmr:false}});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:1440,height:950}});
  page.setDefaultTimeout(9000);
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    const data = window.__INTENTS_FIXTURE__ = {
      sessions:[{agent_id:'a',label:'工作A',archived:false,status:'idle'},{agent_id:'b',label:'工作B',archived:false,status:'idle'}],
      createBodies:[], created:{}, failCreate:true, goal:null, goalBodies:[], archiveDone:false,
    };
    for (const id of ['main', 'aa111', 'bb222']) {
      data.sessions.push({agent_id:id,label:'gemini',archived:false,status:'idle',summary:'Session registered.',
        project_summary:{available:false,error:'project_selection_unknown'},
        ...(id === 'main' ? {} : {branch:{branch_id:'branch_'+id, source_agent_id:'main', event_id:'event:9',
          mode:'fork_after', status:'ready', created_at:1796083200}})});
    }
    const json = value => new Response(JSON.stringify(value),{headers:{'Content-Type':'application/json'}});
    window.__WORKBENCH_TEST_HOST__ = {
      load:async()=>({backendUrl:'http://fixture.invalid',instanceId:'intents',boundBotId:'one',profileUserId:'owner',sessionId:'desktop',characterPackId:'cecilia'}),
      settings:async()=>{},file:async()=>{},choose:async()=>({items:[]}),
      fetch:async(input,init)=>{
        const path = new URL(input).pathname.split('/workbench')[1];
        const body = init?.body ? JSON.parse(init.body) : undefined;
        if (path === '/sessions' && body) {
          data.createBodies.push(body);
          if (!data.created[body.request_id]) {
            const id = 'created-' + Object.keys(data.created).length;
            data.created[body.request_id] = id;
            data.sessions.push({agent_id:id,label:body.name,archived:false,status:'idle'});
          }
          if (data.failCreate) {
            data.failCreate = false;
            await new Promise(resolve => { data.finishCreate = resolve; });
            throw Error('connection_lost_after_acceptance');
          }
          return json({ok:true,agent_id:data.created[body.request_id]});
        }
        if (path === '/sessions') return json({ok:true,character:{name:'角色'},sessions:data.sessions,next_cursor:0});
        if (path === '/sessions/a/action') return new Promise(resolve => { data.finishArchive = () => {
          data.sessions[0].archived = body.action === 'archive'; data.archiveDone = true; resolve(json({ok:true}));
        }; });
        if (path === '/projects') return json({ok:true,workspaces:[]});
        if (path === '/state') return json({status:'idle',recovery:{}});
        if (path === '/events') return json({events:[],has_more:false,cursor:0,previous_cursor:null});
        if (path === '/history') return json({messages:[],has_more:false,next_before_seq:null});
        if (path === '/questions') return json({ok:true,questions:[]});
        if (path === '/goal') {
          if (body) {
            data.goalBodies.push(body);
            if (body.action === 'create') {
              if ('blocker' in body) throw Error('create must not submit blocker');
              data.goal = {goal_id:'goal-1',revision:1,status:'active',objective:body.objective,completion_criteria:body.completion_criteria,
                progress:body.progress,next_step:body.next_step,blocker:'',checklist:body.checklist};
            } else if (body.action === 'update') data.goal = {...data.goal,...body.changes,revision:data.goal.revision+1};
            else throw Error('unexpected goal action: '+body.action);
          }
          return json({ok:true,goal:data.goal,execution:{available:true,armed:false}});
        }
        throw Error('unexpected fixture endpoint: '+path);
      },
    };
  });
  await page.goto(server.resolvedUrls.local[0] + 'workbench.html?test=1',{waitUntil:'domcontentloaded',timeout:60000});
  const select = async name => {
    const group = page.locator('.project-group-toggle').filter({hasText:'项目待确认'});
    await group.waitFor();
    if (await group.getAttribute('aria-expanded') === 'false') await group.click();
    await page.locator('.session-row').filter({hasText:name}).click();
    await page.locator('header').getByRole('heading',{name,exact:true}).waitFor();
  };
  await select('工作A');
  const geminiRows = page.locator('.session-row').filter({has:page.getByText('gemini',{exact:true})});
  assert.deepEqual(await geminiRows.locator('.session-row-name').allInnerTexts(),['gemini','gemini','gemini']);
  const subtitles = await geminiRows.locator('.session-description').allInnerTexts();
  assert.equal(subtitles[0],'项目待确认 · #main');
  assert.match(subtitles[1],/^分支 #aa111 · .+ · 项目待确认$/);
  assert.match(subtitles[2],/^分支 #bb222 · .+ · 项目待确认$/);
  await geminiRows.filter({hasText:'#bb222'}).click();
  await page.locator('.session-row[aria-current="page"]').filter({hasText:'#bb222'}).waitFor();
  await mkdir('tmp/workbench-session-intents',{recursive:true});
  await page.locator('.session-sidebar').screenshot({path:'tmp/workbench-session-intents/same-name-branches.png'});
  await select('工作A');
  assert.equal(await page.locator('.workbench-header').getByRole('button',{name:/归档|恢复/}).count(),0);
  await page.getByRole('button',{name:'归档当前会话',exact:true}).click();
  await page.getByRole('button',{name:'确认归档',exact:true}).click();
  await page.waitForFunction(()=>typeof window.__INTENTS_FIXTURE__.finishArchive === 'function');
  await select('工作B');
  await page.getByRole('button',{name:'打开资源面板'}).click();
  await page.evaluate(()=>window.__INTENTS_FIXTURE__.finishArchive());
  // Wait for the post-action sidebar refresh before checking navigation and panel ownership.
  await page.waitForFunction(()=>window.__INTENTS_FIXTURE__.archiveDone && ![...document.querySelectorAll('.session-row')].some(el=>el.textContent.includes('工作A')));
  assert.equal(await page.locator('.session-row[aria-current="page"] .session-row-name').innerText(),'工作B');
  assert.equal(await page.getByRole('button',{name:'打开资源面板'}).getAttribute('aria-expanded'),'true');

  const newSession = async () => { await page.getByRole('button',{name:/^新建工作会话/}).click(); await page.getByRole('dialog').waitFor(); };
  const dialog = page.getByRole('dialog');
  await newSession(); await page.getByLabel('会话名称').fill('同一意图');
  await dialog.getByRole('button',{name:'创建会话',exact:true}).click();
  await page.waitForFunction(()=>typeof window.__INTENTS_FIXTURE__.finishCreate === 'function');
  assert.equal(await dialog.getByRole('button',{name:'正在保存',exact:true}).isDisabled(),true);
  await page.getByLabel('会话名称').press('Enter');
  assert.equal(await page.evaluate(()=>window.__INTENTS_FIXTURE__.createBodies.length),1);
  await page.evaluate(()=>window.__INTENTS_FIXTURE__.finishCreate());
  await dialog.getByRole('alert').filter({hasText:'connection_lost_after_acceptance'}).waitFor();
  assert.equal(await page.getByLabel('会话名称').inputValue(),'同一意图');
  await dialog.getByRole('button',{name:'创建会话',exact:true}).click();
  await dialog.waitFor({state:'hidden'});
  let state = await page.evaluate(()=>({bodies:window.__INTENTS_FIXTURE__.createBodies,count:Object.keys(window.__INTENTS_FIXTURE__.created).length}));
  assert.equal(state.bodies.length,2); assert.equal(state.bodies[0].request_id,state.bodies[1].request_id); assert.equal(state.count,1);
  await newSession(); await page.getByLabel('会话名称').fill('同一意图');
  await dialog.getByRole('button',{name:'创建会话',exact:true}).click(); await dialog.waitFor({state:'hidden'});
  state = await page.evaluate(()=>({bodies:window.__INTENTS_FIXTURE__.createBodies,count:Object.keys(window.__INTENTS_FIXTURE__.created).length}));
  assert.notEqual(state.bodies[1].request_id,state.bodies[2].request_id); assert.equal(state.count,2);

  await page.getByRole('button',{name:'目标',exact:true}).click();
  const goal = page.getByRole('region',{name:'目标详情'});
  await goal.getByLabel('目标目标',{exact:true}).fill('核对真实创建契约');
  await goal.locator('summary').filter({hasText:'进度与细节'}).click();
  assert.equal(await goal.getByLabel('目标阻碍',{exact:true}).count(),0);
  await goal.getByLabel('目标当前进展',{exact:true}).fill('准备完成');
  await goal.getByRole('button',{name:'保存目标',exact:true}).click(); await goal.waitFor({state:'hidden'});
  await page.getByRole('button',{name:'目标',exact:true}).click();
  await goal.getByRole('button',{name:'编辑目标',exact:true}).click();
  await goal.locator('summary').filter({hasText:'进度与细节'}).click();
  await goal.getByLabel('目标阻碍',{exact:true}).fill('等待下一项授权');
  await goal.getByRole('button',{name:'保存目标',exact:true}).click(); await goal.waitFor({state:'hidden'});
  const goals = await page.evaluate(()=>window.__INTENTS_FIXTURE__.goalBodies);
  assert.equal(goals[0].action,'create'); assert.equal('blocker' in goals[0],false);
  assert.equal(goals[1].action,'update'); assert.equal(goals[1].changes.blocker,'等待下一项授权');
  assert.deepEqual(errors,[]);
  console.log('PASS session intents: archive stale selection/panel, response-loss retry, fresh same-name intent, create/edit goal contract');
} finally { await browser?.close(); await server.close(); }
