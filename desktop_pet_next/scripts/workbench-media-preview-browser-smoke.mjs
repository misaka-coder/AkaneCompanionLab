// Real Workbench App, authenticated resource transport and native Edge decoders. Isolated host.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
function pdf() {
  const color = '0 1 0 rg 0 0 200 200 re f';
  let out = '%PDF-1.4\n'; const offsets = [0];
  for (const obj of ['<< /Type /Catalog /Pages 2 0 R >>','<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Resources << >> /Contents 4 0 R >>',
    `<< /Length ${color.length} >>\nstream\n${color}\nendstream`]) {
    offsets.push(out.length); out += `${offsets.length-1} 0 obj\n${obj}\nendobj\n`;
  }
  const xref = out.length;
  return Buffer.from(out + `xref\n0 5\n0000000000 65535 f \n${offsets.slice(1).map(n=>String(n).padStart(10,'0')+' 00000 n \n').join('')}trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
}
function media(source, codec) {return execFileSync('ffmpeg',['-nostdin','-loglevel','error','-f','lavfi','-i',source,'-t','2',...codec,'pipe:1']);}
const bytes = [media('sine=frequency=440:sample_rate=8000',['-c:a','libmp3lame','-f','mp3']),
  media('color=c=blue:size=64x64:rate=12',['-c:v','libvpx','-f','webm']),pdf()];
const types=['audio/mpeg','video/webm','application/pdf','text/csv','application/octet-stream','video/mp4','audio/mpeg','application/pdf'];
const names=['音频.mp3','视频.webm','绿色页面.pdf','清单.csv','未知.bin','过大.mp4','损坏.mp3','伪造.pdf'];
bytes[6]=Buffer.alloc(200); bytes[7]=Buffer.from('<html>not a PDF</html>');
const items=names.map((name,i)=>({handle:'gen_x'+i, name, mime_type:types[i], size: i===5?70*1024**2 : bytes[i]?.length || 42,
  ...(i===3?{table_rows:[['标题','备注'],['A','<script>作为文字显示</script>']]}:{}), ...(i===4?{preview_unavailable:'unsupported_format'}:{}),
  bytes:bytes[i]?.toString('base64'), hash:bytes[i]&&createHash('sha256').update(bytes[i]).digest('hex')}));
const server=await createServer({server:{host:'127.0.0.1',port:0}}); let browser;
try {
  await server.listen(); browser=await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1500,height:960}}); page.setDefaultTimeout(10000);
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(items=>{
    if (window.top!==window) return;
    const d=window.__mediaFixture={contents:[],revoked:[]};
    const revoke=URL.revokeObjectURL.bind(URL); URL.revokeObjectURL=url=>{d.revoked.push(url);revoke(url);};
    window.__WORKBENCH_TEST_HOST__={load:async()=>({backendUrl:'http://fixture.invalid',instanceId:'test',boundBotId:'one',profileUserId:'owner',sessionId:'desktop',characterPackId:'cecilia'}),
      fetch:async(input,init)=>{
        const url=new URL(input), path=url.pathname.split('/workbench')[1];const json=v=>new Response(JSON.stringify(v),{headers:{'Content-Type':'application/json'}});
        if(path==='/sessions')return json({ok:true,character:{name:'角色'},sessions:[],next_cursor:0});
        if(path==='/events')return json({events:Number(url.searchParams.get('after'))>0?[]:[{type:'final',sequence:1,run_id:'r',at:1,data:{text:'文件。',artifacts:items.map(({handle,name})=>({handle,name}))},content_length:0}],has_more:false,cursor:1,previous_cursor:1});
        if(path==='/history')return json({messages:[],has_more:false});
        if(path==='/goal')return json({goal:null}); if(path==='/state')return json({status:'idle',recovery:{}});
        if(path==='/questions')return json({questions:[]}); if(path==='/projects')return json({workspaces:[]});
        if(path.startsWith('/resources/')){
          const [, ,handle,part]=path.split('/');const {bytes,hash,...meta}=items.find(i=>i.handle===handle);
          if(!part)return json(meta);
          d.contents.push(handle);if(!bytes)throw Error('unexpected content read');
          return new Response(Uint8Array.from(atob(bytes),c=>c.charCodeAt(0)),{headers:{'Content-Type':meta.mime_type,'x-akane-artifact-mime':meta.mime_type,'x-akane-artifact-instance':'test','x-akane-artifact-size':String(meta.size),'x-akane-artifact-sha256':hash}});
        }
        throw Error('unexpected endpoint '+path);
      }};
  },items);
  await page.goto(server.resolvedUrls.local[0]+'workbench.html?test=1',{waitUntil:'domcontentloaded',timeout:60000});
  const open=i=>page.getByRole('button',{name:'查看附件 '+names[i],exact:true}).click();
  for(const [i,tag] of [[0,'audio'],[1,'video']]){
    await open(i);const el=page.locator('.attachment-preview '+tag);await el.waitFor();
    await el.evaluate(el=>{window.__mediaFixture.el=el;window.__mediaFixture.url=el.src;el.muted=true;return el.play();});
    await page.waitForFunction(()=>window.__mediaFixture.el.currentTime>.15);
    if(i===1)assert.equal(await el.evaluate(el=>el.videoWidth),64);
    await open(3);await page.getByText('<script>作为文字显示</script>',{exact:true}).waitFor();
    await page.waitForFunction(()=>{const {el,url,revoked}=window.__mediaFixture;return !el.isConnected&&el.paused&&!el.hasAttribute('src')&&revoked.includes(url);});
  }
  await open(2);const obj=page.locator('.pdf-preview canvas');await page.getByText('第 1 / 1 页').waitFor();
  const pixel=await obj.evaluate(c=>Array.from(c.getContext('2d').getImageData(c.width>>1,c.height>>1,1,1).data));
  assert.deepEqual(pixel,[0,255,0,255],'embedded PDF must render green page pixels');
  await open(4);await page.getByText(/没有适用于此格式/).waitFor();assert.equal(await obj.count(),0);
  await open(5);await page.getByText(/超过 64 MiB/).first().waitFor();
  await open(6);await page.getByText(/无法解码此媒体/).waitFor();
  await open(7);await page.getByText(/无法预览此文件/).waitFor();assert.equal(await obj.count(),0);
  assert.deepEqual(await page.evaluate(()=>window.__mediaFixture.contents),['gen_x0','gen_x1','gen_x2','gen_x6','gen_x7']);
  assert.deepEqual(errors,[]);console.log('PASS verified media: actual audio/video progression, dimensions, switch stops/revokes, PDF pixels, safe table, unknown/size/decode/corrupt-PDF fallback');
} finally {await browser?.close();await server.close();}
