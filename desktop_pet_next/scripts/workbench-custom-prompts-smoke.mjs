// Real workbench + isolated in-memory host: no Tauri, real profile, backend or model.
import assert from 'node:assert/strict';
import {createServer} from 'vite';
const {chromium} = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({optimizeDeps:{entries:['src/workbench/main.ts']},server:{host:'127.0.0.1',port:0}});
let browser;
try {
  await server.listen(); browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:1240,height:860}}), errors = [];
  page.setDefaultTimeout(10000); page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    const rows = {templates:[], scopes:new Map(), id:0, tr:0}; window.promptWrites=[]; window.messageCount=0;
    window.__WORKBENCH_TEST_HOST__ = {
      load:async()=>({backendUrl:'http://fixture.invalid',instanceId:'test',boundBotId:'bot',profileUserId:'master',sessionId:'desk',characterPackId:'cecilia'}),
      settings:async()=>{},choose:async()=>({items:[]}),file:async()=>{},
      fetch:async(input,init)=>{
        const u=new URL(input), path=u.pathname.split('/workbench')[1], agent=u.searchParams.get('agent_id'), b=init?.body && JSON.parse(init.body);
        const json=(v,s=200)=>new Response(JSON.stringify(v),{status:s,headers:{'Content-Type':'application/json'}});
        if (path==='/sessions') return json({ok:true, character:{name:'角色会话'},sessions:[{agent_id:'a',label:'方案伙伴',archived:false,status:'idle'}],next_cursor:0});
        if (path==='/events') return json({events:[],has_more:false,cursor:0,previous_cursor:null});
        if (path==='/history') return json({messages:[],has_more:false,next_before_seq:null});
        if (path==='/state') return json({ok:true,status:'idle'});
        if (path==='/messages') window.messageCount++;
        if (path!=='/custom-prompts') return json({ok:true,questions:[],goal:null});
        if (!rows.scopes.has(agent)) rows.scopes.set(agent,{active:[], ar:0});
        const scope=rows.scopes.get(agent);
        if (!b) return json({ok:true,templates:rows.templates,active:scope.active,templates_revision:rows.tr,active_revision:scope.ar});
        window.promptWrites.push([agent,b.action]); const template=['save_template','delete_template'].includes(b.action);
        if(b.expected_revision!==(template?rows.tr:scope.ar)) return json({detail:'custom_prompt_revision_conflict'},409);
        const item={id:b.id || String(++rows.id),title:b.title,text:b.text,keep_on_compaction:b.keep_on_compaction,revision:template?++rows.tr:++scope.ar};
        if(b.action==='save_template') rows.templates.push(item);
        if(b.action==='delete_template') rows.templates=rows.templates.filter(r=>r.id!==b.id);
        if(b.action==='apply') scope.active.push(item);
        if(b.action==='update') scope.active=scope.active.map(r=>r.id===b.id?item:r);
        if(b.action==='end') scope.active=scope.active.filter(r=>r.id!==b.id);
        return json({ok:true});
      }
    };
  });
  await page.goto(server.resolvedUrls.local[0]+'workbench.html?test=1',{waitUntil:'domcontentloaded',timeout:60000});
  const btn = (n) => page.getByRole('button',{name:n,exact:true}), message=page.getByRole('textbox',{name:'消息内容'}),
    text=page.getByRole('textbox',{name:'提示内容'}), keep=page.getByRole('checkbox',{name:'二级记忆压缩后仍保留这条提示'});
  await message.fill('这是原始消息草稿'); await btn('自定义提示').click();
  await text.waitFor(); assert.equal(await message.evaluate(m=>document.activeElement===m),true);
  assert.equal(await keep.isChecked(), false); await keep.press('Enter'); await page.getByRole('textbox',{name:'提示名称'}).press('Enter');
  await text.fill('先核对需求'); await btn('存为常用').click();
  await page.getByText('已存为常用，未改变本会话提示。').waitFor(); await page.getByText('这个会话还没有启用提示。').waitFor();
  await page.locator('.prompt-panel summary').click(); await btn('选用').click(); assert.equal(await text.inputValue(),'先核对需求');
  await keep.check(); await btn('应用到本会话').click(); await btn('修改').click(); assert.equal(await keep.isChecked(),true);
  await text.fill('仅讨论前核对'); await keep.uncheck(); await btn('保存修改').click(); await page.getByText('二级压缩时结束',{exact:true}).waitFor();
  await btn('删除').click(); await btn('确认删除').click(); await page.getByText('已删除常用模板，不影响已应用的提示。').waitFor();
  await btn('修改').click(); assert.equal(await text.inputValue(),'仅讨论前核对'); await text.fill('未保存的编辑');
  const group=page.locator('.project-group-toggle').first();
  if(await group.getAttribute('aria-expanded')==='false') await group.click();
  await page.getByRole('button',{name:/^方案伙伴/}).click(); assert.equal(await text.count(),0);
  await btn('自定义提示').click(); await page.getByText('这个会话还没有启用提示。').waitFor(); assert.equal(await text.inputValue(),''); await btn('关闭提示面板').click();
  await page.locator('button.character-session').click(); assert.equal(await message.inputValue(),'这是原始消息草稿');
  await page.setViewportSize({width:480,height:780});
  const sidebar=btn('切换会话侧栏'); if(await sidebar.isVisible() && await sidebar.getAttribute('aria-expanded')==='true') await sidebar.click();
  await btn('自定义提示').click(); await btn('结束').click(); await page.getByText('这个会话还没有启用提示。').waitFor();
  const box=await page.locator('.prompt-panel').boundingBox(); assert.ok(box && box.x>=0 && box.y>=0 && box.x+box.width<=481);
  await page.keyboard.press('Escape'); assert.equal(await text.count(),0);
  assert.deepEqual(await page.evaluate(()=>window.promptWrites),['save_template','apply','update','delete_template','end'].map(a=>['',a]));
  assert.equal(await page.evaluate(()=>window.messageCount),0); assert.deepEqual(errors,[]);
  console.log('PASS: custom prompts in real Vue workbench · focus & draft · template / apply / update / end · scopes · narrow layout · no messages');
} finally { await browser?.close(); await server.close(); }
