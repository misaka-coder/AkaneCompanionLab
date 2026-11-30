// Isolated actual MessageStep/ToolActivity/ModelFeedback interaction; no production session.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('tmp/workbench-inline-detail');
const server = await createServer({ cacheDir: `${output}/cache`, optimizeDeps:{entries:['src/workbench/main.ts']},
  server:{host:'127.0.0.1',port:0},plugins:[{name:'inline-detail-fixture',
    resolveId(id){if(id==='/__detail_deps.js')return '\0detail-deps';},
    load(id){if(id==='\0detail-deps')return `export {createApp,h,reactive} from 'vue';
      export {default as MessageStep} from '/src/workbench/conversation/MessageStep.vue';
      import '/src/workbench/ui/workbench.css'; import '/src/workbench/ui/appearance.css';`;},
    configureServer(s){s.middlewares.use('/__detail_fixture',(_req,res)=>{res.setHeader('Content-Type','text/html');res.end('<!doctype html><html data-theme="light"><meta charset="utf-8"><body><div id="fixture"></div><script type="module" src="/@vite/client"></script></body></html>');});}
  }]});
let browser;
try {
  await mkdir(output,{recursive:true}); await server.listen();
  browser=await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL||'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1200,height:850}}),errors=[];
  page.on('pageerror',e=>errors.push(e.message)); await page.goto(`${server.resolvedUrls.local[0]}__detail_fixture`);
  await page.evaluate(async()=>{
    const {createApp,h,reactive,MessageStep}=await import('/__detail_deps.js');
    const diff='diff --git a/file.ts b/file.ts\n--- a/file.ts\n+++ b/file.ts\n@@ -1 +1 @@\n-before\n+after\n';
    window.edit=reactive({id:'edit',role:'assistant',speaker:'Agent',time:'',sequence:7,text:diff,textTotal:diff.length+50,textOffset:diff.length,edit:{operation:'update',path:'src/file.ts',truncated:true}});
    window.body=reactive({id:'body',role:'assistant',speaker:'Agent',time:'',sequence:8,phase:'completed',text:'a'.repeat(1000),textTotal:30000,textOffset:1000});
    window.reads=0; window.bodyReads=0;
    const request={id:'model',role:'assistant',speaker:'Agent',time:'',text:'',phase:'completed',timing:{elapsed_ms:1580,first_response_ms:400,first_reasoning_ms:null,first_text_ms:600},usage:{input_tokens:20,output_tokens:15,cached_tokens:null,reasoning_tokens:null}};
    const tools={id:'tools',role:'assistant',speaker:'Agent',time:'',text:'',tools:[{id:'t1',name:'run_command',target:'python check.py',status:'completed',duration:'1.58 s',input:{},inputText:'{}',output:''},{id:'t2',name:'manage_goal',target:'完成目标',status:'completed',duration:'0.69 s',input:{},inputText:'{}',output:''}]};
    const more=message=>{ if(message===window.body){window.bodyReads++;return;} window.reads++;window.edit.textLoading=true;window.edit.textError=''; };
    window.detailed = reactive({ value: false });
    createApp({render:()=>h('main',{class:'workbench',style:'display:block;height:auto;max-width:900px;margin:auto;padding:20px'},[request,tools,window.body,window.edit].map(message=>h(MessageStep,{message,resources:[],detailed:window.detailed.value,onTextMore:more})))}).mount('#fixture');
  });
  const edit=page.locator('.inline-file-edit');
  // Conversation view hides per-turn model request rows to keep the flow quiet; trace view shows them.
  assert.equal(await page.locator('.request-details').count(), 0, 'conversation mode hides per-turn request details');
  await page.evaluate(() => { window.detailed.value = true; });
  // A paged final answer reads the rest on its own and offers no button.
  await page.waitForFunction(()=>window.bodyReads===1);
  assert.equal(await page.getByRole('button',{name:'继续读取正文'}).count(),0,'a long body needs no read-more button');
  assert.equal(await page.locator('.tool-target').nth(1).innerText(),'manage_goal · 完成目标');
  assert.equal(await edit.locator('button').count(),0,'folded edit exposes no content fetch');
  await edit.locator('summary').first().click();
  // Opening the diff reads the rest by itself: no extra "read more" press.
  await page.waitForFunction(()=>window.reads===1);
  assert.equal(await edit.getByRole('button',{name:'继续读取差异'}).count(),0,'an open diff offers no read-more button');
  await page.evaluate(()=>{window.edit.textLoading=false;window.edit.textError='fixture read failure';});
  assert.match(await edit.getByRole('alert').innerText(),/fixture read failure/);
  await edit.getByRole('button',{name:'重试读取差异'}).click();
  assert.equal(await page.evaluate(()=>window.reads),2);
  await page.evaluate(()=>{window.edit.text+='\n';window.edit.textTotal=window.edit.text.length;window.edit.textOffset=null;window.edit.textLoading=false;window.edit.edit.truncated=false;});
  assert.equal(await edit.locator('.inline-edit-error').count(),0,'a finished read leaves no retry row');
  await edit.locator('summary').first().click();
  assert.equal(await edit.locator('.diff-view').count(),0);
  for(const width of [1200,640]){
    await page.setViewportSize({width,height:850});
    const geometry=await page.evaluate(()=>{
      const box=selector=>document.querySelector(selector).getBoundingClientRect();
      const model=box('.request-details > summary'),tool=box('.tool-entry > summary');
      return {modelBottom:model.bottom,toolTop:tool.top,toolName:box('.tool-name').left,editName:box('.inline-edit-kind').left,toolText:box('.tool-target').left,editText:box('.inline-edit-path').left,overflow:document.documentElement.scrollWidth>innerWidth};
    });
    assert.ok(geometry.modelBottom<=geometry.toolTop,'model request info must not overlap next tool');
    assert.ok(Math.abs(geometry.toolName-geometry.editName)<1,'operation column aligned');
    assert.ok(Math.abs(geometry.toolText-geometry.editText)<1,'summary column aligned');
    assert.equal(geometry.overflow,false);
    await page.screenshot({path:`${output}/${width}.png`,fullPage:true});
  }
  assert.equal(await page.locator('.request-info-icon').count(), 1, 'model request info icon is retained');
  assert.equal(await page.locator('.tool-info').count(), 0, 'tool info icons are removed');
  await page.locator('.request-details > summary').click();
  assert.equal(await page.locator('.request-details[open]').count(),1);
  assert.deepEqual(errors,[]);
  console.log('PASS inline diff collapsed/loading/error/retry/full result; fixed operation columns at 1200/640; model request info does not overlap tools. Screenshots:',output);
}finally{await browser?.close();await server.close();}
