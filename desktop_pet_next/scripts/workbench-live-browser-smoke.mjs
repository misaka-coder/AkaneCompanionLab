// Real Vue page + its real transport/controller. Only the host boundary is
// replaced, explicitly in dev mode; no private backend or model is contacted.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { createServer } from "vite";

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || "playwright");
const server = await createServer({ server: { host: "127.0.0.1", port: 0 } });
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || "msedge",headless:true});
  const page = await browser.newPage({viewport:{width:1560,height:960}});
  page.setDefaultTimeout(9000);
  page.setDefaultNavigationTimeout(30000);
  const errors=[];
  page.on("pageerror",e=>errors.push(e.message));
  await page.addInitScript(()=>{
    if (window.top !== window) return;
    const data = window.__WB_FIXTURE__ = JSON.parse(sessionStorage.getItem("workbench-fixture") || "null") || {sessions:[],events:{"":[]},requests:[],failNext:false,running:{},files:[]};
    data.previewMode = 'valid'; data.previewCancelled = 0; data.previewPending = false;
    data.previewUrls = []; data.revokedUrls = [];
    const createUrl = URL.createObjectURL.bind(URL), revokeUrl = URL.revokeObjectURL.bind(URL);
    URL.createObjectURL = blob => { const url = createUrl(blob); data.previewUrls.push(url); return url; };
    URL.revokeObjectURL = url => { data.revokedUrls.push(url); revokeUrl(url); };
    const svg = new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg" width="480" height="320"><rect width="480" height="320" fill="#ede9fe"/><text x="50" y="150" fill="#5b466c">Workbench image preview</text></svg>');
    window.addEventListener("pagehide",()=>sessionStorage.setItem("workbench-fixture",JSON.stringify(data)));
    data.projectBindings ??= {}; data.runningDirectories ??= {};
    data.goals ??= {}; data.questions ??= {};
    const projects=[{workspace_id:'proj-one',display_name:'示例项目',available:true,state:'active'},
      {workspace_id:'proj-two',display_name:'另一个项目',available:true,state:'active'}];
    const directory=id=>id==='proj-two'?'F:\\Projects\\Next':'F:\\Projects\\Akane';
    let sequence=Math.max(0,...Object.values(data.events).flat().map(e=>e.sequence));
    function record(agent,type,body) {
      (data.events[agent]??=[]).push({sequence:++sequence,run_id:"original-run",type,data:body,at:Date.now()/1000,content_length:0});
    }
    window.__WORKBENCH_TEST_HOST__ = {
      load:async()=>({backendUrl:"http://fixture.invalid",instanceId:"test",boundBotId:"one",profileUserId:"owner",sessionId:"desktop",characterPackId:"cecilia"}),
      settings:async()=>{data.settings=true;},
      choose:async()=>({items:[{attachment_id:"attachment-extra",handle:"file_extra",title:"临时.txt"},{attachment_id:"attachment-real",handle:"file_001",title:"需求.md"}]}),
      file:async(_state,handle,name,action,agent)=>{data.files.push({handle,name,action,agent});
        if(action==='save_as' && !data.confirmSave) return {status:'cancelled'};
        return action==='open' ? {status:'opened'} : {status:'saved',path:'D:/fixture/saved/'+name};},
      revealSaved:async path=>{data.revealed=path;},
      fetch:async(input,init)=>{
        const url = new URL(input), path = url.pathname.split("/workbench")[1], agent=url.searchParams.get("agent_id")||"";
        const body=init?.body?JSON.parse(init.body):null;
        data.requests.push({path,agent,body});
        const json=(value,status=200)=>new Response(JSON.stringify(value),{status,headers:{"Content-Type":"application/json"}});
        if(path==='/goal' && !body)return json({ok:true,goal:data.goals[agent] || null,execution:{available:true,armed:false,status:'unarmed'}});
        if(path==='/goal' && body){
          const current=data.goals[agent];
          if(body.action==='create')data.goals[agent]={goal_id:'goal-'+agent,revision:1,status:'active',objective:body.objective,completion_criteria:body.completion_criteria||'',progress:body.progress||'',next_step:body.next_step||'',blocker:'',checklist:body.checklist||null};
          else {
            if(current?.revision!==body.expected_revision)return json({ok:false,reason:'goal_revision_conflict'},409);
            Object.assign(current,body.action==='update'?body.changes:{status:{pause:'paused',resume:'active',complete:'complete',cancel:'cancelled'}[body.action]}); current.revision++;
          }
          return json({ok:true,goal:data.goals[agent]});
        }
        if(path==='/questions'){
          const rows=(data.questions[agent] || []).filter(q=>q.status==='pending'||q.status==='answered'&&q.answer?.delivery_status!=='accepted');
          const offset=Number(url.searchParams.get('offset')||0), limit=2;
          return json({ok:true,questions:rows.slice(offset,offset+limit),next_offset:offset+limit<rows.length?offset+limit:null});
        }
        if(path==='/questions/answer'){
          if(data.answerFail){data.answerFail=false;throw Error('answer_network_unknown');}
          const question=data.questions[agent].find(q=>q.question_id===body.question_id);
          if(question.status==='pending'){
            if(question.revision!==body.expected_revision)return json({ok:false,reason:'question_revision_conflict'},409);
            question.status='answered';question.revision++;
            question.answer={answer_id:body.answer_id,question_revision:body.expected_revision,selected:body.selected,custom:body.custom,delivery_status:'pending'};
          } else if(question.answer.answer_id!==body.answer_id||question.answer.question_revision!==body.expected_revision){
            return json({ok:false,reason:'question_answer_id_conflict'},409);
          }
          if(data.handoffFail){data.handoffFail=false;question.answer.delivery_status='failed';question.answer.delivery_receipt={reason:'session_queue_stopping'};return json({ok:true,status:'accepted',question});}
          question.answer.delivery_status='accepted';
          const labels=question.options.filter(o=>body.selected.includes(o.option_id)).map(o=>o.label);
          record(agent,'input',{text:[...labels,body.custom].filter(Boolean).join('\n'),input_kind:'question_answer',question_id:question.question_id,question_prompt:question.prompt});
          return json({ok:true,status:'accepted',question});
        }
        if(path==='/branches' && body){
          if(data.branchReject){data.branchReject=false;return json({ok:false,reason:'branch_human_turn_boundary_required'},409);}
          const id='branch-'+(data.sessions.length+1),branch={branch_id:'native',source_agent_id:agent,event_id:body.event_id,mode:'native_prefix',status:'submitted',goal_copy:{status:'unavailable'}};
          data.events[id]=(data.events[agent] || []).filter(e=>e.sequence<Number(body.event_id.split(':')[1]));
          data.sessions.push({agent_id:id,label:'输入分支',archived:false,status:'idle',branch});
          record(id,'input',{text:body.text});return json({ok:true,agent_id:id,branch});
        }
        if(path==="/sessions" && body){
          const id="working-"+(data.sessions.length+1);data.sessions.push({agent_id:id,label:body.name,archived:false,status:"idle"});
          data.projectBindings[id]=body.project_id || '';
          return json({ok:true,agent_id:id});
        }
        if(path==="/sessions")return json({ok:true,character:{name:"塞西莉亚"},sessions:data.sessions.map(row=>{
          const id=data.projectBindings[row.agent_id]; return {...row,project_summary:{available:true,bound:!!id,project_id:id || '',name:projects.find(p=>p.workspace_id===id)?.display_name || '',working_directory:directory(id)}};
        }),next_cursor:0});
        if(path==='/projects' && body){data.projectBindings[agent]=body.project_id || '';return json({ok:true,status:data.running[agent]?'deferred':'bound'});}
        if(path==='/projects')return json({ok:true,workspaces:projects});
        if(path.startsWith("/sessions/")) {
          const row=data.sessions.find(row=>row.agent_id===agent);
          if(body.action==="rename")row.label=body.name;
          else row.archived=body.action==="archive";
          return json({ok:true});
        }
        if(path==="/messages") {
          if(data.failNext){data.failNext=false;throw Error("fixture_network_error");}
          record(agent,"input",{text:body.message});record(agent,"run_start",{model:"fixture-model"});
          record(agent,"model_start",{request_id:"request-one",model:"fixture-model",streaming:true});
          data.running[agent]=true;
          data.runningDirectories[agent]=directory(data.projectBindings[agent]);
          setTimeout(()=>record(agent,"model_delta",{request_id:"request-one",kind:"reasoning",text:"先核对真实的实现和调用关系。"}),150);
          setTimeout(()=>record(agent,"model_delta",{request_id:"request-one",kind:"text",text:"正在检查项目"}),750);
          setTimeout(()=>{
          record(agent,"model_end",{request_id:"request-one",status:"completed",elapsed_ms:1100,first_response_ms:150,first_reasoning_ms:150,first_text_ms:750,
            usage:{input_tokens:1000,output_tokens:200,cached_tokens:850,reasoning_tokens:150}});
          record(agent,"tool_start",{tool_type:"exec_run",call_ref:"tool-one",summary:'{"command":"git status --short","cwd":"F:/isolated-fixture"}'});
          record(agent,"tool_result",{tool_type:"exec_run",call_ref:"tool-one",status:"succeeded",execution:{run_id:"actual-process",status:"running"}});
          record(agent,"assistant_stage_decision",{has_tool_call:true});
          record(agent,"tool_start",{tool_type:"exec_run",call_ref:"tool-two",summary:"npm run build"});
          record(agent,"file_change",{path:"example.py",operation:"update",text:"--- a/example.py\n+++ b/example.py\n@@ -12,2 +12,2 @@\n answer = 41\n-old_value = 1\n+new_value = 2\n"});
          record(agent,"tool_result",{tool_type:"exec_run",call_ref:"tool-two",status:"succeeded"});
          record(agent,"model_start",{request_id:"request-two",model:"fixture-model",streaming:true});
          },1200);
          setTimeout(()=>{
          record(agent,"model_delta",{request_id:"request-two",kind:"text",text:"检查完成。"});
          record(agent,"model_end",{request_id:"request-two",status:"completed",elapsed_ms:1000,first_response_ms:150,first_reasoning_ms:null,first_text_ms:150,
            usage:{input_tokens:800,output_tokens:100,cached_tokens:null,reasoning_tokens:null}});
          record(agent,"speech_segment",{text:"检查完成。"});
          record(agent,"final",{text:'检查完成。\n\n```python\nanswer = 42\n```\n\n<script>window.hostLeaked = true</script>',artifacts:[{handle:"gen_preview",name:"预览.svg"},{handle:"gen_html",name:"作品.html"}]});
          },2400);
          return json({ok:true,run_id:"original-run"},202);
        }
        if(path==="/events"){
          const rows=data.events[agent]||[],before=url.searchParams.get('before'),latest=url.searchParams.has('latest');
          const matches=before?rows.filter(e=>e.sequence<Number(before)):latest?rows:rows.filter(e=>e.sequence>Number(url.searchParams.get('after')||0));
          const events=before||latest?matches.slice(-100):matches.slice(0,100);
          return json({ok:true,events,has_more:matches.length>100,cursor:events.at(-1)?.sequence||0,previous_cursor:events[0]?.sequence||null});
        }
        if(path==="/state"){
          const calls=(data.events[agent]||[]).filter(e=>e.type==='model_end').map(e=>e.data.usage).filter(Boolean);
          return json({ok:true,status:data.running[agent]?"running":"idle",job_id:data.running[agent]?"original-run":"",execution_epoch:1,state_revision:1,recovery:{},
            project_context:{available:true,project_id:data.projectBindings[agent] || '',name:'项目',working_directory:directory(data.projectBindings[agent]),
              bound:!!data.projectBindings[agent],running_directory:data.running[agent]?data.runningDirectories[agent]:null,
              pending:!!data.running[agent] && data.runningDirectories[agent]!==directory(data.projectBindings[agent])},
            usage:{requests:calls.length,input_reported:calls.length,output_reported:calls.length,cache_reported:calls.filter(c=>c.cached_tokens!=null).length,
              input_tokens:calls.reduce((s,c)=>s+c.input_tokens,0),output_tokens:calls.reduce((s,c)=>s+c.output_tokens,0),cached_tokens:calls.length?850:null,cache_input_tokens:calls.length?1000:null,cache_ratio:calls.length?.85:null}});
        }
        if(path==="/stop"){data.running[agent]=false;record(agent,"turn_stopped",{reason:"fixture stopped original run"});return json({ok:true});}
        if(path.startsWith("/content/"))return json({ok:true,text:path.endsWith("3")?'{}':'真实的工具输出\nexit_code: 0',total:24,next_offset:null});
        if(path.startsWith("/activity/")){
          if(data.streamProcess){
            data.processReads=(data.processReads||0)+1;
            return json({ok:true,status:data.endProcess?'completed':'running',
              tail:data.processReads===1?'line of live command output\n'.repeat(80):`command chunk ${data.processReads}\n`,
              next_cursor:'cursor-'+data.processReads});
          }
          return json({ok:true,status:"completed",exit_code:0,tail:"后续真实进程输出",next_cursor:"tail-2"});
        }
        if(path==="/resources/gen_preview/content") {
          if(init.redirect !== 'error' || init.maxRedirections !== 0 || !init.signal) throw Error('artifact_fetch_options_lost');
          const hash = [...new Uint8Array(await crypto.subtle.digest('SHA-256', svg))].map(x=>x.toString(16).padStart(2,'0')).join('');
          const headers = {'Content-Type':'image/svg+xml','X-Akane-Artifact-Mime':'image/svg+xml',
            'X-Akane-Artifact-Instance':'test','X-Akane-Artifact-Size':String(svg.length),
            'X-Akane-Artifact-Sha256':data.previewMode === 'bad-hash' ? '0'.repeat(64) : hash};
          if(data.previewMode === 'slow') return new Response(new ReadableStream({
            start(){data.previewPending=true;}, cancel(){data.previewCancelled++;data.previewPending=false;}
          }),{headers});
          return new Response(svg,{headers});
        }
        if(path==="/resources/gen_preview")return json({ok:true,name:"预览.svg",mime_type:"image/svg+xml",size:svg.length,item_type:"generated"});
        if(path==="/resources/gen_html")return json({ok:true,name:"作品.html",mime_type:"text/html",size:200,item_type:"generated",text:'<h1>隔离作品</h1><script>try { parent.document.body.dataset.leaked="yes" } catch(e) { document.body.dataset.isolated="yes" }</script>'});
        if(path==="/diff")return json({ok:true,source:"current_worktree",text:"diff --git a/real.py b/real.py\n@@ -1 +1 @@\n-old\n+new",truncated:false});
        if(path==="/history")return json({messages:[],has_more:false,next_before_seq:null});
        throw Error("unhandled fixture endpoint "+path);
      }
    };
  });
  const origin=server.resolvedUrls.local[0];
  await page.goto(origin+"workbench.html?test=1");
  await page.locator("header").getByRole("heading",{name:"塞西莉亚",exact:true}).waitFor();
  await page.emulateMedia({colorScheme:'dark'});
  await page.waitForFunction(()=>document.documentElement.dataset.theme==='dark');
  await page.getByRole('button',{name:'外观设置',exact:true}).click();
  await page.getByLabel('日夜模式').selectOption('light');
  await page.getByRole('button',{name:'关闭外观设置'}).click();
  await page.reload();
  await page.waitForFunction(()=>document.documentElement.dataset.theme==='light');
  await page.getByRole('button',{name:'外观设置',exact:true}).click();
  await page.getByLabel('日夜模式').selectOption('dark');
  await page.getByRole('button',{name:'关闭外观设置'}).click();
  assert.equal(await page.locator(".resource-panel").count(),0);
  await page.getByRole("button",{name:/新建工作会话/}).click();
  await page.getByLabel("会话名称").fill("开发伙伴");
  await page.getByLabel('项目',{exact:true}).selectOption('proj-one');
  await page.getByRole("button",{name:"创建会话",exact:true}).click();
  await page.locator("header").getByRole("heading",{name:"开发伙伴",exact:true}).waitFor();
  assert.equal(await page.locator(".conversation-message").count(),0);
  await page.getByRole('button',{name:'选择会话项目'}).filter({hasText:'F:\\Projects\\Akane'}).waitFor();
  const initialDraft=page.getByRole('textbox',{name:'消息内容'});
  await initialDraft.fill('尚未发送的草稿');
  await page.reload();
  await page.getByRole('button',{name:/^开发伙伴/}).click();
  assert.equal(await initialDraft.inputValue(),'尚未发送的草稿','Draft survives a window reload in the exact Agent');
  await initialDraft.fill('');
  await page.getByRole("button",{name:"添加附件"}).click();
  await page.getByText("需求.md",{exact:true}).waitFor();
  await page.getByRole('button',{name:'移除附件 临时.txt'}).click();
  assert.equal(await page.getByText('临时.txt',{exact:true}).count(),0);
  const draft=page.getByRole("textbox",{name:"消息内容"});
  await draft.fill("请检查项目");
  await page.evaluate(()=>{window.__WB_FIXTURE__.failNext=true;});
  await page.getByRole("button",{name:"发送消息",exact:true}).click();
  await page.getByRole("status").filter({hasText:"fixture_network_error"}).waitFor();
  assert.equal(await draft.inputValue(),"请检查项目");
  await page.getByRole("button",{name:"发送消息",exact:true}).click();
  await page.locator('.reasoning-block summary').filter({hasText:'思考中'}).waitFor();
  await mkdir(resolve("tmp/workbench-live"),{recursive:true});
  // The thinking block opens itself while the model is still reasoning.
  await page.getByText('先核对真实的实现和调用关系。',{exact:true}).waitFor();
  await page.screenshot({path:resolve("tmp/workbench-live/thinking.png")});
  await page.getByText('正在检查项目',{exact:true}).waitFor();
  assert.equal(await page.getByText('answer = 42',{exact:true}).count(),0,'Partial text must precede the final answer');
  await page.getByText("answer = 42",{exact:true}).waitFor();
  await page.getByRole('button',{name:'选择会话项目'}).click();
  await page.getByLabel('项目',{exact:true}).selectOption('proj-two');
  await page.getByRole('button',{name:'保存项目',exact:true}).click();
  await page.getByText('下次生效',{exact:true}).waitFor();
  await page.getByRole('button',{name:'选择会话项目'}).click();
  await page.getByText('当前运行：F:\\Projects\\Akane。更改在下一次运行生效。',{exact:true}).waitFor();
  await page.getByRole('dialog').getByRole('button',{name:'关闭',exact:true}).click();
  await page.evaluate(()=>{window.__COPIED_TEXT__=[];Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.__COPIED_TEXT__.push(text);}}});});
  await page.getByRole('button',{name:'复制代码',exact:true}).click();
  assert.deepEqual(await page.evaluate(()=>window.__COPIED_TEXT__),['answer = 42\n']);
  await page.evaluate(()=>{navigator.clipboard.writeText=async()=>{throw Error('fixture clipboard denied');};});
  await page.getByRole('button',{name:'复制代码',exact:true}).click();
  await page.getByText('复制失败，请手动选择',{exact:true}).waitFor();
  const processGroup = page.locator('.run-work-summary').first();
  if (await processGroup.count() && !await processGroup.evaluate(el => el.open)) await processGroup.locator(':scope > summary').click();
  assert.equal(await page.locator('.conversation-message.assistant .step-speaker').count(),2,'Each actual assistant body has its own signature; tool/edit steps do not');
  assert.equal(await page.locator('.tool-entry').count(),2);
  assert.equal(await page.locator('.tool-target').first().textContent(),'git status --short');
  assert.equal(await page.locator('.inline-file-edit').evaluate(el=>el.open),false);
  await page.locator('.inline-edit-label').click();
  await page.locator('.inline-file-edit .diff-row.added').waitFor();
  assert.equal(await page.locator('.inline-file-edit .diff-row.removed .diff-line-number').first().textContent(),'13');
  assert.equal(await page.locator('.inline-file-edit .diff-row.added .diff-line-number').nth(1).textContent(),'13');
  assert.equal(await page.getByText('消息已受理，切换或关闭工作台不会撤销任务。',{exact:true}).count(),0);
  assert.equal(await page.getByText('Enter 发送 · Shift Enter 换行',{exact:true}).count(),0);
  await page.locator('.usage-summary summary').filter({hasText:'2.1k tokens'}).waitFor();
  await page.locator('.usage-summary summary').click();
  await page.getByTitle('850 / 1,000 输入 token',{exact:true}).waitFor();
  await page.locator('.usage-note').filter({hasText:'缓存覆盖 1/2 次'}).waitFor();
  await page.locator('.usage-summary summary').click();
  await page.getByRole('tab',{name:'轨迹',exact:true}).click();
  await page.getByText('answer = 42',{exact:true}).waitFor();
  await page.getByRole('tab',{name:'对话',exact:true}).click();
  assert.equal(await page.locator(".rich-text").filter({hasText:"检查完成。"}).count(),1);
  assert.equal(await page.evaluate(()=>window.hostLeaked),undefined);
  const sent=await page.evaluate(()=>window.__WB_FIXTURE__.requests.filter(r=>r.path==="/messages"));
  assert.equal(sent[0].body.request_id,sent[1].body.request_id);
  assert.deepEqual(sent[1].body.attachment_ids,["attachment-real"]);
  assert.equal(await page.locator('.tool-entry').first().evaluate(el=>el.open),false,'long command output is closed by default, even with a running process');
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.requests.filter(r=>r.path.startsWith('/activity/')).length),0,'closed process does not poll output');
  await page.locator('.tool-entry').first().locator(':scope > summary').click();
  await page.locator(".tool-entry").first().locator(".tool-output").filter({hasText:"真实的工具输出"}).waitFor();
  await page.getByText("后续真实进程输出",{exact:true}).waitFor();
  assert.equal((await page.evaluate(()=>window.__WB_FIXTURE__.requests.filter(r=>r.path.startsWith('/activity/')).length))>0,true,'Manually opened process follows automatically');
  assert.equal(await page.locator('.code-block .hljs-number').count()>0,true,'Markdown code is highlighted');
  await page.evaluate(()=>{window.__WB_FIXTURE__.streamProcess=true;window.__WB_FIXTURE__.processReads=0;});
  await page.getByRole('button',{name:'刷新进程输出',exact:true}).click();
  await page.waitForFunction(()=>window.__WB_FIXTURE__.processReads>=3);
  await page.waitForFunction(()=>{const p=document.querySelector('.process-output');return p.scrollHeight>p.clientHeight+300 && p.scrollHeight-p.clientHeight-p.scrollTop<5;});
  await page.locator('.process-output').evaluate(el=>{el.scrollTop=0;el.dispatchEvent(new Event('scroll'));});
  const read=await page.evaluate(()=>window.__WB_FIXTURE__.processReads);
  await page.waitForFunction(read=>window.__WB_FIXTURE__.processReads>read+1,read);
  assert.equal(await page.locator('.process-output').evaluate(el=>el.scrollTop),0,'Reading old command output holds its position');
  await page.locator('.tool-entry').first().locator('summary').click();
  const closed=await page.evaluate(()=>window.__WB_FIXTURE__.processReads);
  await page.waitForTimeout(900);
  assert.ok(await page.evaluate(closed=>window.__WB_FIXTURE__.processReads<=closed+1,closed),'Closing the tool stops observation polling');
  await page.evaluate(()=>{window.__WB_FIXTURE__.endProcess=true;});
  await page.locator('.tool-entry').first().locator('summary').click();
  await page.locator('.tool-entry').first().getByText('进程：已完成',{exact:false}).waitFor();
  const done=await page.evaluate(()=>window.__WB_FIXTURE__.processReads);
  await page.waitForTimeout(900);
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.processReads),done,'A terminal process is not polled forever');
  await page.getByRole("button",{name:"查看图片 预览.svg",exact:true}).click();
  await page.waitForFunction(()=>document.querySelector(".iv-image")?.naturalWidth>0);
  // Exercise actual App/CSS integration with browser input, not a direct handler call.
  const liveImage = page.locator('.iv-image'), liveStage = await page.locator('.iv-stage').boundingBox();
  const center = {x:liveStage.x+liveStage.width/2,y:liveStage.y+liveStage.height/2};
  const fitted = await liveImage.boundingBox();
  await page.mouse.move(center.x,center.y);
  await page.mouse.wheel(0,-120);
  await page.waitForFunction(width=>document.querySelector('.iv-image').getBoundingClientRect().width>width+10,fitted.width);
  const enlarged = await liveImage.boundingBox();
  await page.mouse.wheel(0,120);
  await page.waitForFunction(width=>document.querySelector('.iv-image').getBoundingClientRect().width<width-10,enlarged.width);
  await page.getByRole('combobox',{name:'图片缩放'}).selectOption('4');
  const beforePan = await liveImage.boundingBox();
  await page.mouse.move(center.x,center.y);
  await page.mouse.wheel(100,0);
  await page.waitForFunction(x=>document.querySelector('.iv-image').getBoundingClientRect().x<x-90,beforePan.x);
  const afterPan = await liveImage.boundingBox();
  assert.ok(Math.abs(afterPan.width-beforePan.width)<1,'App horizontal wheel pans without zooming');
  await page.mouse.down();
  await page.mouse.move(center.x+60,center.y+35,{steps:4});
  await page.mouse.up();
  const afterDrag = await liveImage.boundingBox();
  assert.ok(Math.abs(afterDrag.x-afterPan.x-60)<1 && Math.abs(afterDrag.y-afterPan.y-35)<1,'App pointer drag moves rendered image');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollLeft),0,'Image input does not move document horizontally');
  await page.getByRole('combobox',{name:'图片缩放'}).selectOption('fit');
  await page.getByRole('button',{name:'另存为…'}).click();
  assert.equal(await page.getByRole('button',{name:'打开所在位置'}).count(),0);
  assert.equal(await page.getByRole('alert').count(),0);
  await page.evaluate(()=>window.__WB_FIXTURE__.confirmSave=true);
  await page.getByRole('button',{name:'另存为…'}).click();
  await page.getByRole('button',{name:'打开所在位置'}).waitFor();
  await page.getByRole('button',{name:'打开所在位置'}).click();
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.revealed),'D:/fixture/saved/预览.svg');
  await page.getByRole("button",{name:"保存到桌面"}).click();
  assert.equal((await page.evaluate(()=>window.__WB_FIXTURE__.files))[0].agent,"working-1");
  await page.getByRole("button",{name:"关闭图片预览"}).click();
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.revokedUrls.includes(window.__WB_FIXTURE__.previewUrls.at(-1))),false,'Closing keeps the visible thumbnail lease alive');
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.revokedUrls.includes(window.__WB_FIXTURE__.previewUrls.at(-1))),true,'Scope switch revokes the shared verified URL');
  await page.evaluate(()=>{window.__WB_FIXTURE__.previewMode='bad-hash';});
  await page.getByRole('button',{name:/^开发伙伴/}).click();
  await page.getByRole("button",{name:"查看图片 预览.svg",exact:true}).click();
  await page.getByRole('alert').filter({hasText:'文件校验不一致'}).waitFor();
  assert.equal(await page.locator('.iv-image').count(),0,'Unverified bytes are not published as a URL');
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.previewUrls.length),1);
  await page.getByRole("button",{name:"关闭图片预览"}).click();
  await page.evaluate(()=>{window.__WB_FIXTURE__.previewMode='valid';});
  await page.getByRole("button",{name:"查看图片 预览.svg",exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.iv-image')?.naturalWidth>0);
  assert.equal(await page.getByRole('alert').count(),0,'Retry clears the previous integrity failure');
  await page.getByRole("button",{name:"关闭图片预览"}).click();
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  await page.evaluate(()=>{window.__WB_FIXTURE__.previewMode='slow';});
  await page.getByRole('button',{name:/^开发伙伴/}).click();
  await page.getByRole("button",{name:"查看图片 预览.svg",exact:true}).click();
  await page.waitForFunction(()=>window.__WB_FIXTURE__.previewPending);
  // The native modal makes the conversation inert. Close before selecting the
  // next resource. The visible thumbnail still pins the stream until scope exit.
  await page.getByRole("button",{name:"关闭图片预览"}).click();
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  await page.waitForFunction(()=>window.__WB_FIXTURE__.previewCancelled===1);
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.previewUrls.length),2,'Switching scopes cannot publish the cancelled image');
  await page.evaluate(()=>{window.__WB_FIXTURE__.previewMode='valid';});
  await page.getByRole('button',{name:/^开发伙伴/}).click();
  await page.getByRole("button",{name:"作品.html",exact:false}).click();
  assert.equal(await page.getByRole('alert').count(),0,'Cancelled image errors do not overwrite the selected resource');
  assert.equal(await page.locator("iframe").count(),0);
  await page.getByRole("button",{name:"运行作品预览"}).click();
  await page.frameLocator("iframe").getByRole("heading",{name:"隔离作品"}).waitFor();
  assert.equal(await page.locator("iframe").getAttribute("sandbox"),"allow-scripts");
  assert.equal(await page.evaluate(()=>document.body.dataset.leaked),undefined);
  await page.getByRole("tab",{name:/文件/}).click();
  await page.locator('.resource-file-list').getByRole('button',{name:/作品.html/}).click();
  assert.equal(await page.locator("iframe").count(),0);
  await page.getByRole("tab",{name:"改动",exact:true}).click();
  await page.getByText("工作区当前改动 · 不代表本任务独占",{exact:true}).waitFor();
  await page.locator(".resource-panel .diff-content .added").waitFor();
  assert.equal(await page.locator('.resource-panel .diff-file').count(),1);
  assert.equal(await page.locator('.resource-panel .added .diff-line-number').nth(1).textContent(),'1');
  await page.locator('.resource-panel').getByRole('button',{name:'折叠全部',exact:true}).click();
  assert.equal(await page.locator('.resource-panel .diff-file[open]').count(),0);
  await page.locator('.resource-panel').getByRole('button',{name:'展开全部',exact:true}).click();
  await page.screenshot({path:resolve("tmp/workbench-live/changes.png")});
  await page.getByRole("button",{name:"关闭资源面板"}).click();
  await page.getByRole("button",{name:"重命名会话"}).click();
  await page.getByLabel("会话名称").fill("开发讨论");
  await page.getByRole("button",{name:"保存名称"}).click();
  await page.getByRole("heading",{name:"开发讨论",exact:true}).waitFor();
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  assert.equal(await page.getByText("answer = 42",{exact:true}).count(),0);
  await page.getByRole("button",{name:/^开发讨论/}).click();
  await page.getByText("answer = 42",{exact:true}).waitFor();
  await page.getByRole("button",{name:"停止当前运行"}).click();
  await page.getByText("fixture stopped original run",{exact:true}).waitFor();
  await page.reload();
  await page.getByRole("button",{name:/^开发讨论/}).click();
  await page.getByText("answer = 42",{exact:true}).waitFor();
  await mkdir(resolve("tmp/workbench-live"),{recursive:true});
  await page.screenshot({path:resolve("tmp/workbench-live/desktop.png")});
  // A system-started run has no initial human input. Its first human follow-up
  // must remain below earlier failed requests, during polling and after reload.
  await page.evaluate(()=>{
    const rows=window.__WB_FIXTURE__.events['working-1'];
    let sequence=Math.max(...Object.values(window.__WB_FIXTURE__.events).flat().map(e=>e.sequence));
    for (const [type,data] of [['model_start',{request_id:'background-request'}],
      ['model_end',{request_id:'background-request',status:'failed',elapsed_ms:36726.9}]])
      rows.push({sequence:++sequence,run_id:'background-run',type,data,at:Date.now()/1000,content_length:0});
  });
  await page.locator('[data-message-id="model:background-request"]').getByRole('status').filter({hasText:'请求失败'}).waitFor();
  const followupId=await page.evaluate(()=>{
    const rows=window.__WB_FIXTURE__.events['working-1'];
    const sequence=Math.max(...Object.values(window.__WB_FIXTURE__.events).flat().map(e=>e.sequence))+1;
    rows.push({sequence,run_id:'background-run',type:'input',at:Date.now()/1000,content_length:0,
      data:{text:'在吗伙伴，继续吧',initial_input:false}});
    return `event:${sequence}`;
  });
  const checkFollowupOrder=async()=>{
    await page.locator('.user-plain-text').filter({hasText:'在吗伙伴，继续吧'}).waitFor();
    const ids=await page.locator('[data-message-id]').evaluateAll(nodes=>nodes.map(n=>n.dataset.messageId));
    assert.ok(ids.indexOf(followupId)>ids.indexOf('model:background-request'), 'Follow-up stays after the failed background request');
    assert.equal(ids.at(-1),followupId,'The accepted human message remains at the bottom');
  };
  await checkFollowupOrder();
  await page.reload();
  await page.getByRole('button',{name:/^开发讨论/}).click();
  await checkFollowupOrder();
  await page.screenshot({path:resolve('tmp/workbench-live/followup-order.png')});
  const plain='# 原样保留 * 星号\n'+'较长的草稿\n'.repeat(12);
  await draft.fill(plain);
  await page.waitForFunction(()=>document.querySelector('.composer textarea').clientHeight>=170);
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  assert.equal(await draft.inputValue(),'');
  await page.getByRole('button',{name:/^开发讨论/}).click();
  assert.equal(await draft.inputValue(),plain);
  await page.evaluate(()=>{
    const data=window.__WB_FIXTURE__,rows=data.events['working-1'];
    rows.push({sequence:Math.max(...rows.map(e=>e.sequence))+1,run_id:'original-run',type:'input',at:Date.now()/1000,content_length:0,data:{text:'# keep * literal'}});
  });
  await page.locator('.user-plain-text').filter({hasText:'# keep * literal'}).waitFor();
  assert.equal(await page.locator('.user-plain-text h1').count(),0);
  await draft.fill('');
  const appendFixture = async text => page.evaluate(text=>{
    const rows=window.__WB_FIXTURE__.events['working-1'];
    rows.push({sequence:Math.max(...rows.map(e=>e.sequence))+1,run_id:'scroll-run',type:'input',at:Date.now()/1000,content_length:0,data:{text}});
  },text);
  await appendFixture('阅读长输出\n'+'line of preserved source\n'.repeat(65));
  await page.locator('.user-plain-text').filter({hasText:'阅读长输出'}).waitFor();
  const longMessage=page.locator('.user-message-shell').filter({hasText:'阅读长输出'});
  assert.ok(await longMessage.locator('.user-plain-text').evaluate(el=>el.clientHeight<=212 && el.scrollHeight>el.clientHeight),'Long human input is folded');
  await longMessage.hover();
  await longMessage.getByRole('button',{name:'编辑消息',exact:true}).click();
  assert.ok((await page.getByLabel('编辑消息内容').inputValue()).includes('line of preserved source'));
  await page.screenshot({path:resolve('tmp/workbench-live/inline-editor.png')});
  await page.locator('.message-editor').getByRole('button',{name:'取消',exact:true}).click();
  await longMessage.getByRole('button',{name:'展开全文',exact:false}).click();
  assert.ok(await longMessage.locator('.user-plain-text').evaluate(el=>el.clientHeight>500),'Expand restores the full original text');
  await page.waitForFunction(()=>{const el=document.querySelector('.conversation-scroll');return el.scrollHeight>el.clientHeight+500;});
  const jump=page.getByRole('button',{name:/^(回到底部|有新内容)$/});
  if (await jump.count()) await jump.click();
  await page.evaluate(()=>{const el=document.querySelector('.conversation-scroll');el.scrollTop=0;el.dispatchEvent(new Event('scroll'));});
  await page.getByRole('button',{name:'回到底部',exact:true}).waitFor();
  await appendFixture('new content while reading');
  await page.getByRole('button',{name:'有新内容',exact:true}).waitFor();
  assert.equal(await page.locator('.conversation-scroll').evaluate(el=>el.scrollTop),0);
  await page.getByRole('button',{name:'有新内容',exact:true}).click();
  await page.waitForFunction(()=>{const el=document.querySelector('.conversation-scroll');return el.scrollHeight-el.scrollTop-el.clientHeight<5;});
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  await page.evaluate(()=>{const data=window.__WB_FIXTURE__;data.sessions.find(s=>s.agent_id==='working-1').status='succeeded';});
  await page.getByRole('button',{name:/^开发讨论/}).getByText('已完成',{exact:true}).waitFor();
  // A real scroll, not a "load older" click. Keep the same visible row anchored.
  await page.evaluate(()=>{
    const d=window.__WB_FIXTURE__,start=Math.max(0,...Object.values(d.events).flat().map(e=>e.sequence));
    d.events['']=Array.from({length:270},(_,i)=>({sequence:start+i+1,run_id:`history-${i}`,type:'input',at:Date.now()/1000,
      content_length:0,data:{text:`历史消息${i+1}：保留连续阅读位置`}}));
  });
  await page.reload();
  await page.locator('.user-plain-text').filter({hasText:'历史消息270：'}).waitFor();
  const saved=await page.locator('.conversation-scroll').evaluate(el=>{
    el.scrollTop=80;
    const top=el.getBoundingClientRect().top;
    const row=[...el.querySelectorAll('[data-message-id]')].find(n=>n.getBoundingClientRect().bottom>=top);
    const saved={id:row.dataset.messageId,offset:row.getBoundingClientRect().top-top};
    el.dispatchEvent(new Event('scroll'));return saved;
  });
  await page.locator('.user-plain-text').filter({hasText:'历史消息71：'}).waitFor();
  const offset=await page.locator('[data-message-id="'+saved.id+'"]').evaluate(el=>el.getBoundingClientRect().top-document.querySelector('.conversation-scroll').getBoundingClientRect().top);
  assert.ok(Math.abs(offset-saved.offset)<3,`History anchor moved by ${offset-saved.offset}px`);
  assert.equal(await page.locator('.user-plain-text').filter({hasText:'历史消息270：'}).count(),1,'Newer history stays in the same scroll');
  await page.locator('.conversation-scroll').evaluate(el=>{el.scrollTop=20;el.dispatchEvent(new Event('scroll'));});
  await page.locator('.user-plain-text').filter({hasText:'历史消息1：'}).waitFor();
  assert.equal(await page.getByRole('button',{name:'加载更早记录',exact:true}).count(),0);
  await page.screenshot({path:resolve('tmp/workbench-live/dark-history.png')});
  // Real collaboration controls, no synthetic client-owned goal/task state.
  await page.getByRole('button',{name:/^开发讨论/}).click();
  await page.getByRole('button',{name:'目标',exact:true}).click();
  await page.getByLabel('目标目标',{exact:true}).fill('完成可验证的目标');
  await page.getByLabel('目标完成标准',{exact:true}).fill('通过真实测试');
  await page.getByRole('button',{name:'保存目标',exact:true}).click();
  await page.locator('.goal-summary').filter({hasText:'完成可验证的目标'}).waitFor();
  await page.getByRole('button',{name:'暂停',exact:true}).click();
  await page.locator('.goal-summary').filter({hasText:'已暂停'}).waitFor();
  await page.getByRole('button',{name:'继续',exact:true}).click();
  await page.locator('.goal-summary').filter({hasText:'进行中'}).waitFor();
  await page.locator('.goal-summary').click();
  await page.getByRole('button',{name:'编辑目标',exact:true}).click();
  await page.getByLabel('目标目标',{exact:true}).fill('保留我的冲突编辑');
  await page.evaluate(()=>{const g=window.__WB_FIXTURE__.goals['working-1'];g.revision++;g.objective='外部新修订';});
  await page.getByRole('button',{name:'保存目标',exact:true}).click();
  await page.getByRole('status').filter({hasText:'goal_revision_conflict'}).waitFor();
  assert.equal(await page.getByLabel('目标目标',{exact:true}).inputValue(),'保留我的冲突编辑','CAS conflict preserves editor values');
  await page.getByRole('button',{name:'取消编辑',exact:true}).click();
  await page.locator('.goal-summary').click();
  await page.getByRole('button',{name:'编辑目标',exact:true}).click();
  await page.getByLabel('目标目标',{exact:true}).fill('旧目标草稿不可覆盖新目标');
  await page.evaluate(()=>{const g=window.__WB_FIXTURE__.goals['working-1'];window.__WB_FIXTURE__.goals['working-1']={...g,goal_id:'replacement',objective:'同修订号的新目标'};});
  await page.getByText('当前目标已替换，旧草稿不能用于新目标；请取消后重新编辑。',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'保存目标',exact:true}).isDisabled(),true,'A different goal with the same revision cannot consume the old editor');
  await page.getByRole('button',{name:'取消编辑',exact:true}).click();
  await page.locator('.goal-summary').click();
  await page.getByRole('button',{name:'标为完成',exact:true}).click();
  await page.locator('.goal-summary').waitFor({state:'hidden'});
  assert.equal(await page.getByRole('button',{name:'编辑目标',exact:true}).count(),0,'Terminal goals cannot be reopened');
  await page.evaluate(()=>{const g=window.__WB_FIXTURE__.goals['working-1'];g.status='cancelled';g.revision++;});
  await page.waitForTimeout(1700);
  assert.equal(await page.locator('.goal-summary').count(),0,'Cancelled goals leave the composer');
  await page.evaluate(()=>{window.__WB_FIXTURE__.goals['working-1']={...window.__WB_FIXTURE__.goals['working-1'],goal_id:'blocked-goal',status:'blocked',revision:1};});
  await page.locator('.goal-summary').filter({hasText:'有阻碍'}).waitFor();

  await page.evaluate(()=>{window.__WB_FIXTURE__.questions['working-1']=[
    {question_id:'single',revision:1,status:'pending',prompt:'选择单个方案',kind:'single',options:[{option_id:'a',label:'方案A'},{option_id:'b',label:'方案B'}],allow_custom:true},
    {question_id:'multiple',revision:1,status:'pending',prompt:'选择多个范围',kind:'multiple',options:[{option_id:'x',label:'前端'},{option_id:'y',label:'后端'}],allow_custom:false},
    {question_id:'text',revision:1,status:'pending',prompt:'填写验收说明',kind:'text',options:[],allow_custom:true}];});
  const single=page.locator('[data-question-id="single"]');
  await single.getByText('选择单个方案',{exact:true}).waitFor();
  assert.equal(await single.getByRole('button',{name:'提交回答'}).isDisabled(),true);
  await single.getByLabel('方案A',{exact:true}).check();
  await page.evaluate(()=>{window.__WB_FIXTURE__.answerFail=true;});
  await single.getByRole('button',{name:'提交回答'}).click();
  await page.getByRole('status').filter({hasText:'answer_network_unknown'}).waitFor();
  await single.getByRole('button',{name:'提交回答'}).click();
  await single.waitFor({state:'detached'});
  await page.locator('.user-plain-text').filter({hasText:'方案A'}).waitFor();
  assert.equal(await page.evaluate(()=>{const r=window.__WB_FIXTURE__.requests.filter(r=>r.path==='/questions/answer'&&r.body.question_id==='single');return r[0].body.answer_id===r[1].body.answer_id;}),true);
  const multiple=page.locator('[data-question-id="multiple"]');
  await multiple.getByLabel('前端',{exact:true}).check();await multiple.getByLabel('后端',{exact:true}).check();
  await multiple.getByRole('button',{name:'提交回答'}).click();await multiple.waitFor({state:'detached'});
  const textCard=page.locator('[data-question-id="text"]');
  await textCard.getByLabel('回答：填写验收说明').fill('只验收隔离fixture，不自动授权外部操作');
  await page.evaluate(()=>{window.__WB_FIXTURE__.handoffFail=true;});
  await textCard.getByRole('button',{name:'提交回答'}).click();
  await textCard.getByRole('status').filter({hasText:'回答已保存，交接失败'}).waitFor();
  await page.locator('.character-session').filter({hasText:'塞西莉亚'}).click();
  await page.getByRole('button',{name:/^开发讨论/}).click();
  await textCard.getByText('只验收隔离fixture，不自动授权外部操作',{exact:true}).waitFor();
  assert.equal(await textCard.locator('textarea').count(),0,'Saved answers cannot be edited into a different retry');
  await textCard.getByRole('button',{name:'重试交接已保存回答'}).click();await textCard.waitFor({state:'detached'});
  assert.equal(await page.evaluate(()=>{const r=window.__WB_FIXTURE__.requests.filter(r=>r.path==='/questions/answer'&&r.body.question_id==='text');return r.length===2&&JSON.stringify(r[0].body)===JSON.stringify(r[1].body);}),true);
  await page.locator('.user-plain-text').filter({hasText:'只验收隔离fixture，不自动授权外部操作'}).waitFor();
  await page.screenshot({path:resolve('tmp/workbench-live/collaboration.png')});
  const originalInput=page.locator('.conversation-message.user').filter({hasText:'请检查项目'}).first();
  await originalInput.hover();
  await originalInput.getByRole('button',{name:'编辑消息',exact:true}).click();
  await page.getByLabel('编辑消息内容',{exact:true}).fill('从新输入路线继续');
  await page.evaluate(()=>{window.__WB_FIXTURE__.branchReject=true;});
  await page.getByRole('button',{name:'保存并发送',exact:true}).click();
  await page.getByText('此输入暂时无法重新开始。',{exact:true}).waitFor();
  await page.getByRole('button',{name:'保存并发送',exact:true}).click();
  await page.locator('header').getByRole('heading',{name:'输入分支',exact:true}).waitFor();
  await page.getByRole('button',{name:'编辑前的对话',exact:true}).waitFor();
  assert.equal(await page.locator('.user-plain-text').textContent(),'从新输入路线继续');
  await page.getByRole('button',{name:/^开发讨论/}).click();
  assert.ok(await page.locator('.user-plain-text').filter({hasText:'请检查项目'}).count(),'Original route is preserved');
  await page.setViewportSize({width:800,height:700});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.deepEqual(errors,[]);
  assert.equal(await page.evaluate(()=>window.__WB_FIXTURE__.previewUrls.every(url=>window.__WB_FIXTURE__.revokedUrls.includes(url))),true,'Every preview URL is revoked');
  console.log("workbench live browser smoke passed (real page, isolated host boundary)");
} finally {
  await browser?.close();
  await server.close();
}
