// Isolated real SFC browser contract. No backend, desktop, or personal browser.
// Transport integrity/cancellation are separately covered by api/live-state tests.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const harness = `
import { createApp, h, ref, nextTick } from 'vue';
import ResourcePanel from '/src/workbench/resources/ResourcePanel.vue';
import '/src/workbench/ui/workbench.css';
import '/src/workbench/ui/appearance.css';
import '/src/workbench/ui/rich-text.css';
const make = (id='image', extra={}) => ({id,name:id+'.svg',path:'',description:'fixture',kind:'image',content:'',...extra});
const resource=ref(make()), open=ref(false), fileBusy=ref(false), fileError=ref(''), events=[], urls=[];
function blob(w=900,h=720) { const url=URL.createObjectURL(new Blob(['<svg xmlns="http://www.w3.org/2000/svg" width="'+w+'" height="'+h+'"><rect width="100%" height="100%" fill="#e9dcc6"/><circle cx="450" cy="360" r="180" fill="#efbec7"/></svg>'],{type:'image/svg+xml'})); urls.push(url); return url; }
window.testViewer = {events, async fileState(busy,error='') {fileBusy.value=busy;fileError.value=error;await nextTick();}, async set(extra) { resource.value=make(extra.id,extra); await nextTick(); }, async ready(){ resource.value=make('loaded',{url:blob()}); await nextTick(); }, blob, close(){open.value=false}, clean(){urls.forEach(URL.revokeObjectURL)} };
createApp({setup(){return()=>h('main',[
 h('h1','图片查看器隔离验收'), h('button',{id:'origin',onClick:()=>open.value=true},'打开图片'),
 h('button',{id:'outside'},'背景按钮'),
 open.value?h(ResourcePanel,{resources:[resource.value],selectedId:resource.value.id,fileBusy:fileBusy.value,fileError:fileError.value,onClose:()=>{events.push(['close']);open.value=false},onFile:(r,a)=>events.push(['file',r.id,a])}):null
])}}).mount('#app');
`;
const server = await createServer({ cacheDir: 'node_modules/.vite-image-viewer-test', server: { host: '127.0.0.1', port: 0 }, plugins: [{
  name: 'image-viewer-isolated-test',
  resolveId(id) { if (id === '/__image-viewer-test.js') return id; },
  load(id) { if (id === '/__image-viewer-test.js') return harness; },
  configureServer(server) { server.middlewares.use((req,res,next) => {
    if (req.url !== '/__image-viewer-test.html') return next();
    res.setHeader('Content-Type','text/html');
    res.end('<!doctype html><html><head><meta charset="UTF-8"></head><body><div id="app"></div><script type="module" src="/__image-viewer-test.js"></script></body></html>');
  }); },
}] });
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:1200,height:850}});
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(8000);
  await page.goto(server.resolvedUrls.local[0]+'__image-viewer-test.html', { timeout: 30000 });
  const dialog=page.getByRole('dialog',{name:'图片放大预览'});
  await page.locator('#origin').click();
  await dialog.waitFor();
  assert.equal(await page.getByRole('status').textContent(),'正在载入图片…');
  assert.equal(await page.getByLabel('图片缩放').isDisabled(),true);
  assert.equal(await page.evaluate(()=>document.activeElement?.getAttribute('aria-label')),'关闭图片预览');
  await page.keyboard.press('Tab');
  assert.equal(await page.evaluate(()=>document.activeElement?.getAttribute('aria-label')),'打开原文件');
  // Closing while pending emits the original close contract, restores focus.
  await page.keyboard.press('Escape');
  assert.equal(await dialog.count(),0);
  assert.equal(await page.evaluate(()=>document.activeElement?.id),'origin');
  await page.evaluate(()=>window.testViewer.ready());
  await page.locator('#origin').click();
  await page.waitForFunction(()=>document.querySelector('.iv-image')?.naturalWidth===900 && !document.querySelector('.iv-image').hidden);
  assert.equal(await page.getByLabel('图片缩放').inputValue(),'fit');
  await page.getByLabel('图片缩放').selectOption('1');
  assert.equal(await page.locator('.iv-image').evaluate(e=>e.getBoundingClientRect().width),900);
  await page.getByLabel('图片缩放').selectOption('2');
  const stage=await page.locator('.iv-stage').boundingBox();
  await page.mouse.move(stage.x+stage.width/2,stage.y+stage.height/2); await page.mouse.down();
  await page.mouse.move(stage.x+stage.width/2+100,stage.y+stage.height/2+80); await page.mouse.up();
  assert.match(await page.locator('.iv-image').getAttribute('style'),/100px/);
  assert.equal(await dialog.count(),1,'drag must not close modal');
   const dragged=await page.locator('.iv-image').boundingBox();
   const cursor={x:stage.x+stage.width/2+100,y:stage.y+stage.height/2+80};
   await page.mouse.wheel(0,-100);
   await page.waitForFunction(()=>document.querySelector('.iv-image').getBoundingClientRect().width>2000);
   const zoomed=await page.locator('.iv-image').boundingBox();
   assert.ok(Math.abs((cursor.x-dragged.x)/dragged.width-(cursor.x-zoomed.x)/zoomed.width)<.001,'wheel keeps image point under cursor');
   assert.ok(zoomed.height>dragged.height,'actual displayed pixels grow, not just footer percent');
   const beforeHorizontal=await page.locator('.iv-image').boundingBox();
   await page.mouse.wheel(140,0);
   // Wait for the real input event, not a synthetic function call or a footer-only assertion.
   await page.waitForTimeout(150);
   const afterHorizontal=await page.locator('.iv-image').boundingBox();
   console.log('horizontal wheel image bounds:',JSON.stringify({beforeHorizontal,afterHorizontal}));
   assert.equal(afterHorizontal.width,beforeHorizontal.width,'horizontal touchpad movement must not shrink the image');
   assert.ok(Math.abs(afterHorizontal.x-(beforeHorizontal.x-140))<1,'horizontal wheel pans the image only');
   await page.mouse.wheel(0,100);
   await page.waitForFunction(()=>Math.abs(document.querySelector('.iv-image').getBoundingClientRect().width-1800)<1);
   // A Chromium precision-touchpad pinch arrives as Ctrl+wheel. CDP dispatches a
   // real browser input event; this is not a claim of physical WebView2 hardware testing.
   const cdp=await page.context().newCDPSession(page);
   await cdp.send('Input.dispatchMouseEvent',{type:'mouseWheel',x:cursor.x,y:cursor.y,deltaX:0,deltaY:-12,modifiers:2});
   await page.waitForFunction(()=>document.querySelector('.iv-image').getBoundingClientRect().width>2000);
   assert.equal(await page.evaluate(()=>visualViewport.scale),1,'pinch changes image, not page zoom');
   await cdp.detach();
   const pinched=await page.locator('.iv-image').boundingBox();
   await page.getByLabel('放大图片',{exact:true}).click();
   const buttonZoom=await page.locator('.iv-image').boundingBox();
   assert.ok(Math.abs(buttonZoom.width-pinched.width*1.25)<1,'plus button changes displayed dimensions');
   await page.getByLabel('缩小图片',{exact:true}).click();
   assert.ok(Math.abs((await page.locator('.iv-image').boundingBox()).width-pinched.width)<1);
   const scrollBefore=await page.evaluate(()=>({x:scrollX,y:scrollY,scale:visualViewport.scale}));
   await page.locator('.iv-toolbar').hover(); await page.mouse.wheel(160,100);
   await page.waitForTimeout(100);
   assert.deepEqual(await page.evaluate(()=>({x:scrollX,y:scrollY,scale:visualViewport.scale})),scrollBefore,'toolbar wheel stays within modal');
   assert.ok(Math.abs((await page.locator('.iv-image').boundingBox()).width-pinched.width)<1,'toolbar does not zoom image');
  await page.locator('.iv-image').dblclick();
  assert.equal(await page.getByLabel('图片缩放').inputValue(),'fit');
   const fitted=await page.locator('.iv-image').boundingBox();
   const fittedStage=await page.locator('.iv-stage').boundingBox();
   assert.ok(fitted.width<=fittedStage.width-39 && fitted.height<=fittedStage.height-39,'fit is inside the visible stage (one CSS pixel layout rounding tolerance)');
   await page.keyboard.press('Escape');
   assert.equal(await dialog.count(),0);
   await page.locator('#origin').click();
   await page.waitForFunction(()=>!document.querySelector('.iv-image')?.hidden);
   assert.equal(await page.getByLabel('图片缩放').inputValue(),'fit','reopening resets viewport state');
   await page.locator('.iv-image').hover(); await page.mouse.wheel(0,-100);
   await page.waitForFunction(width=>document.querySelector('.iv-image').getBoundingClientRect().width>width,fitted.width+1);
   await page.getByLabel('图片缩放').selectOption('fit');
  await page.getByLabel('保存到桌面',{exact:true}).click();
  assert.deepEqual(await page.evaluate(()=>window.testViewer.events.at(-1)),['file','loaded','save_desktop']);
  await page.evaluate(()=>window.testViewer.fileState(true));
  assert.equal(await page.getByLabel('保存到桌面',{exact:true}).isDisabled(),true);
  assert.equal(await page.getByLabel('打开原文件',{exact:true}).isDisabled(),true);
  await page.evaluate(()=>window.testViewer.fileState(false,'原文件保存失败'));
  assert.equal(await page.getByRole('alert').textContent(),'原文件保存失败');
  await page.evaluate(()=>window.testViewer.fileState(false));
  // A new resource resets zoom immediately and old element events are ignored.
  await page.evaluate(()=>{window.oldImage=document.querySelector('.iv-image'); return window.testViewer.set({id:'pending'});});
  assert.equal(await page.getByLabel('图片缩放').isDisabled(),true);
  await page.evaluate(()=>{window.oldImage.dispatchEvent(new Event('load'));window.oldImage.dispatchEvent(new Event('error'));});
  assert.equal(await page.getByRole('status').textContent(),'正在载入图片…');
  await page.evaluate(()=>window.testViewer.set({id:'failure',error:'preview_hash_mismatch'}));
  assert.equal(await page.getByRole('alert').textContent(),'preview_hash_mismatch');
  assert.equal(await page.locator('.iv-image').count(),0);
  await page.evaluate(()=>window.testViewer.set({id:'unsafe',url:'https://example.invalid/unverified.png'}));
  assert.match(await page.getByRole('alert').textContent(),/未经工作台验证/);
  await page.evaluate(()=>window.testViewer.set({id:'broken',url:URL.createObjectURL(new Blob(['not an image'],{type:'image/png'}))}));
  await page.getByRole('alert').filter({hasText:'图片载入失败'}).waitFor();
  await page.evaluate(()=>window.testViewer.ready());
  await page.waitForFunction(()=>!document.querySelector('.iv-image')?.hidden);
  await mkdir(resolve('tmp/workbench-image-viewer'),{recursive:true});
  await page.screenshot({path:resolve('tmp/workbench-image-viewer/light.png')});
  await page.evaluate(()=>document.documentElement.dataset.theme='dark');
  await page.setViewportSize({width:390,height:700});
  await page.screenshot({path:resolve('tmp/workbench-image-viewer/dark-narrow.png')});
  assert.equal(await dialog.evaluate(e=>e.getBoundingClientRect().width),390);
  assert.equal(await page.getByLabel('关闭图片预览').isVisible(),true);
  await page.locator('.iv-stage').click({position:{x:4,y:4}});
  assert.equal(await dialog.count(),0,'blank click closes');
  // Non-image sidebar and manual sandbox remain available; switching tears it down.
  await page.evaluate(()=>window.testViewer.set({id:'html',kind:'html',content:'<h1>fixture</h1>'}));
  await page.locator('#origin').click();
  await page.getByRole('button',{name:'运行作品预览'}).click();
  assert.equal(await page.locator('.resource-panel iframe').getAttribute('sandbox'),'allow-scripts');
  await page.evaluate(()=>window.testViewer.ready());
  await dialog.waitFor(); assert.equal(await page.locator('iframe').count(),0);
  await page.evaluate(()=>window.testViewer.close());
  assert.equal(await dialog.count(),0);
  await page.evaluate(()=>{window.oldImage.dispatchEvent(new Event('load'));window.testViewer.clean();});
  assert.deepEqual(errors,[]);
  console.log('PASS image viewer: loading/error/unsafe URL, late events, fit/100%/zoom/pan, keyboard/focus, original-file event, narrow dark/light, blank close, HTML teardown');
} finally { await browser?.close(); await server.close(); }
