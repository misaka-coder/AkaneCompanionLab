// Real MessageStep -> Thumbnail + ResourcePanel + live-state/API/reader; isolated host.
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
import { createServer } from 'vite';
import { mkdir } from 'node:fs/promises';
const modulePath=process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright';
const {chromium}=await import(modulePath.startsWith('file:') || !modulePath.includes(':') ? modulePath : pathToFileURL(modulePath).href);
const entry=`import {createApp,defineComponent,h,ref,nextTick} from 'vue';
import {createLiveState} from '/src/workbench/app/live-state.ts';
import MessageStep from '/src/workbench/conversation/MessageStep.vue';
import ResourcePanel from '/src/workbench/resources/ResourcePanel.vue';
import '/src/workbench/ui/workbench.css';
import '/src/workbench/ui/appearance.css';
const data={requests:[],created:[],revoked:[],hashBad:false,slow:false,cancelled:0,metadataPending:true,metadataWaiters:[],instance:'thumbnail-test'};
const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);
URL.createObjectURL=blob=>{const url=create(blob);data.created.push(url);return url};
URL.revokeObjectURL=url=>{data.revoked.push(url);revoke(url)};
const bytes=new TextEncoder().encode('<svg xmlns="http://www.w3.org/2000/svg" width="480" height="260"><rect width="480" height="260" fill="#a3c0a4"/><circle cx="240" cy="130" r="90" fill="#e7cd99"/></svg>');
const identity={backendUrl:'http://fixture',instanceId:data.instance,boundBotId:'test',profileUserId:'owner',sessionId:'desk',characterPackId:'test'};
const json=value=>new Response(JSON.stringify(value));
const host={load:async()=>({...identity}),settings:async()=>{},choose:async()=>({items:[]}),file:async()=>{},fetch:async(input,init)=>{
 const url=new URL(input),path=url.pathname.split('/workbench')[1],agent=url.searchParams.get('agent_id')||'';data.requests.push({path,agent});
 if(path==='/sessions')return json({character:{name:'test'},sessions:[{agent_id:'other',label:'other',status:'idle'}],next_cursor:0});
  if(path==='/events'){const after=Number(url.searchParams.get('after')||0);return json({events:['gen_near','file_plain','gen_far'].map((handle,index)=>({sequence:index+1,type:'file_ready',run_id:'test',at:1,content_length:0,data:{handle}})).filter(row=>row.sequence>after),has_more:false,cursor:3});}
 if(path==='/history')return json({messages:[],has_more:false});
 if(path.startsWith('/resources/')){
    const handle=path.split('/')[2];
    if(!path.endsWith('/content')) {
      if(data.metadataPending) await new Promise(resolve=>data.metadataWaiters.push(resolve));
      return json(handle==='file_plain' ? {name:'report.txt',mime_type:'text/plain',size:11,text:'Actual file',item_type:'attachment'} : {name:handle==='gen_near'?'near.svg':'far.svg',mime_type:'image/svg+xml',size:bytes.length,item_type:'generated'});
    }
   const hash=[...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(x=>x.toString(16).padStart(2,'0')).join('');
   const headers={'Content-Type':'image/svg+xml','X-Akane-Artifact-Instance':data.instance,'X-Akane-Artifact-Size':String(bytes.length),'X-Akane-Artifact-Mime':'image/svg+xml','X-Akane-Artifact-Sha256':data.hashBad?'0'.repeat(64):hash};
   return new Response(data.slow?new ReadableStream({cancel(){data.cancelled++}}):bytes,{headers});
 }
 return json({ok:true,questions:[],goal:null,status:'idle'});
}};
createApp(defineComponent({components:{MessageStep,ResourcePanel},setup(){
 const live=createLiveState(host),show=ref(true),panel=ref(false),resource=ref();
  const base=id=>({id,name:id,path:id,kind:'code',content:'',description:'',imageCandidate:false});
 async function open(id){resource.value=live.resources.value.find(r=>r.id===id);panel.value=true;await live.openResource(id)}
 function close(){panel.value=false;live.releasePreviews()}
  async function reset(slow=false,bad=false){close();show.value=false;await nextTick();live.selectedId.value=live.selectedId.value==='character'?'other':'character';await nextTick();data.slow=slow;data.hashBad=bad;live.state.resources[live.selectedId.value]=['gen_near','file_plain','gen_far'].map(base);show.value=true;}
 void live.connect();
  window.fixture={data,live,reset,open,close,unmount:()=>{show.value=false;live.dispose()}};
  const message=(id,role)=>h(MessageStep,{message:{id,role,speaker:'test',time:'',text:'',resources:[id]},resources:live.resources.value,detailed:false,acquireThumbnail:live.acquireThumbnail,onResource:open});
  return ()=>h('div',[h('h1','图片材料'),...(show.value && live.connected.value && live.resources.value.length ? [message('gen_near','user'),message('file_plain','assistant'),h('div',{style:'height:1800px'},'离屏材料不得提前读取'),message('gen_far','assistant')] : []),panel.value ? h(ResourcePanel,{resources:live.resources.value,selectedId:resource.value?.id,onClose:close}) : null]);
}})).mount('#app');`;
const server=await createServer({cacheDir:'node_modules/.vite-thumbnail-test',server:{host:'127.0.0.1',port:0},plugins:[{
 name:'thumbnail-test',resolveId(id){if(id==='/__thumbnail-test.js')return id;},load(id){if(id==='/__thumbnail-test.js')return entry;},configureServer(s){s.middlewares.use(async(req,res,next)=>{
 if(req.url==='/__thumbnail-test.html'){res.setHeader('Content-Type','text/html');res.end('<!doctype html><html><head><meta charset="UTF-8"></head><body><div id="app"></div><script type="module" src="/__thumbnail-test.js"></script></body></html>');return;}next();
 });}
}]});
let browser;
try{
  await server.listen();browser=await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});const page=await browser.newPage({viewport:{width:1100,height:800}});page.setDefaultTimeout(12000);
 const errors=[];page.on('pageerror',error=>errors.push(String(error)));
 await page.goto(server.resolvedUrls.local[0]+'__thumbnail-test.html',{timeout:30000});
 await page.addStyleTag({content:'html,body,#app {height:auto;overflow:auto} body {padding:30px}'});
  await page.getByText('正在读取附件信息…').first().waitFor();
  assert.equal(await page.locator('[data-message-id="gen_near"] .thumbnail-name').innerText(),'附件','opaque handle is not a display filename while metadata loads');
  await page.waitForFunction(()=>fixture.data.metadataWaiters.length===2);
  assert.equal(await page.evaluate(()=>fixture.data.created.length),0,'unknown handle remains loading, not a guessed image');
  await page.evaluate(()=>{fixture.data.metadataPending=false;fixture.data.metadataWaiters.splice(0).forEach(resolve=>resolve())});
 await page.locator('.artifact-thumbnail img').first().waitFor().catch(async error=>{console.error(errors,await page.locator('body').innerText(),await page.evaluate(()=>({requests:window.fixture?.data.requests,connected:window.fixture?.live.connected.value,error:window.fixture?.live.error.value})));throw error;});
  assert.equal(await page.evaluate(()=>fixture.data.requests.filter(r=>r.path.startsWith('/resources/gen_far')).length),0,'offscreen image stays cold');
  await page.getByRole('button',{name:'查看附件 report.txt',exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>fixture.data.requests.filter(r=>r.path==='/resources/file_plain/content').length),0,'ordinary files never request image bytes');
  assert.equal(await page.evaluate(()=>fixture.live.resources.value.find(r=>r.id==='file_plain').loaded),undefined,'metadata discovery does not claim content was opened');
 assert.equal(await page.evaluate(()=>fixture.data.created.length),1);
 await page.evaluate(()=>{document.documentElement.dataset.theme='dark';document.documentElement.dataset.palette='sage'});
 const color=await page.locator('.artifact-thumbnail').first().evaluate(el=>getComputedStyle(el).backgroundColor);
 assert.ok(color.match(/\d+/g).slice(0,3).every(channel=>Number(channel)<80),'dark thumbnail uses actual surface token');
 await mkdir('tmp/workbench-thumbnails',{recursive:true});await page.screenshot({path:'tmp/workbench-thumbnails/dark.png'});
 await page.getByRole('button',{name:'查看图片 near.svg',exact:true}).click();await page.waitForFunction(()=>document.querySelector('.iv-image')?.naturalWidth===480).catch(async error=>{console.error(errors,await page.locator('body').innerText(),await page.evaluate(()=>fixture.live.resources.value));throw error;});
 assert.equal(await page.evaluate(()=>fixture.data.created.length),1,'modal reuses thumbnail producer');
 await page.keyboard.press('Escape');assert.equal(await page.evaluate(()=>fixture.data.revoked.length),0,'close does not revoke visible thumbnail');
  await page.getByRole('button',{name:'查看附件 report.txt',exact:true}).click();
  await page.getByText('Actual file',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>fixture.data.requests.filter(r=>r.path==='/resources/file_plain').length),1,'opening a regular file reuses metadata without skipping its text');
  await page.getByRole('button',{name:'关闭资源面板',exact:true}).click();
  // Opening the regular-file panel may scroll the fixture: target stable identity,
  // not a name that correctly changes as the attachment enters the viewport.
  await page.locator('[data-message-id="gen_far"] .thumbnail-open').scrollIntoViewIfNeeded();await page.getByRole('img',{name:'far.svg',exact:true}).waitFor();
 assert.equal(await page.evaluate(()=>fixture.data.created.length),2);
 await page.evaluate(()=>{window.scrollTo(0,0);return fixture.reset(false,true)});
 await page.getByText(/preview_integrity_mismatch/).waitFor();
 assert.equal(await page.evaluate(()=>fixture.data.created.length),2,'hash failure creates no URL');
 assert.equal(await page.evaluate(()=>fixture.data.revoked.length),2,'scope change revokes every prior URL');
 await page.evaluate(()=>fixture.data.hashBad=false);await page.getByRole('button',{name:'重试缩略图 near.svg'}).click();await page.locator('.artifact-thumbnail img').first().waitFor();
  await page.evaluate(()=>fixture.reset(true,false));await page.waitForFunction(()=>fixture.data.requests.filter(r=>r.path==='/resources/gen_near/content').length>=4);
 await page.evaluate(()=>window.scrollTo(0,1800));await page.waitForFunction(()=>fixture.data.cancelled>=1);
 await page.evaluate(()=>fixture.unmount());await page.waitForFunction(()=>fixture.data.cancelled>=2);
 assert.equal(await page.evaluate(()=>document.querySelectorAll('.artifact-thumbnail img').length),0);
 assert.equal(await page.evaluate(()=>fixture.data.created.length),3,'cancelled producers never publish URLs');
 assert.equal(await page.evaluate(()=>fixture.data.revoked.length),3,'disposal releases remaining bytes');
  assert.deepEqual(errors,[]);console.log('PASS attachments: opaque handles proactively resolve through MessageStep, loading/real names, non-image metadata-only, near-viewport gating, verified hash+retry, shared modal lease, offscreen abort, scope/dispose revocation');
}finally{await browser?.close();await server.close();}
