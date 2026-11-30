// Actual Vue shell, no backend or personal browser. Domain/live transport have separate fixture suites.
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {createServer} from 'vite';
const {chromium}=await import(process.env.AKANE_PLAYWRIGHT_MODULE||'playwright');
const server=await createServer({server:{host:'127.0.0.1',port:0}});
let browser;
const out=resolve('tmp/her-desk-migration');
try{
 await mkdir(out,{recursive:true});await server.listen();
 browser=await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL||'msedge',headless:true});
 const page=await browser.newPage({viewport:{width:1600,height:1000},reducedMotion:'reduce'});
 const errors=[];page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(8000);
 const origin=server.resolvedUrls.local[0];
 await page.goto(origin+'workbench.html');assert.equal(await page.getByRole('link',{name:'打开可点击原型'}).count(),0);
 await page.goto(origin+'workbench.html?demo=1');await page.getByRole('heading',{name:'樱花街角',exact:true}).waitFor();
 for(const theme of ['light','dark'])for(const [id,name] of [['character','暖米金'],['sage','雾白鼠尾草'],['blue','月白雾蓝'],['rose','浅砂灰玫瑰']]){
  await page.getByRole('button',{name:'外观设置',exact:true}).click();
  await page.getByLabel('日夜模式').selectOption(theme);
  await page.getByRole('button',{name,exact:true}).click();
  await page.getByRole('button',{name:'完成',exact:true}).click();
  assert.equal(await page.locator('html').getAttribute('data-palette'),id);
  assert.equal(await page.locator('html').getAttribute('data-theme'),theme);
  assert.equal(await page.locator('.rich-text').first().evaluate(e=>getComputedStyle(e).fontSize),'15px');
  assert.equal(await page.locator('.composer-toolbar .model-control').count(),1);
  await page.screenshot({path:resolve(out,`${theme}-${id}.png`)});
 }
 await page.keyboard.press('Control+k');await page.getByRole('dialog',{name:'搜索工作台'}).waitFor();
 for(let i=0;i<5;i++)await page.keyboard.press('Tab');
 assert.equal(await page.locator('.desk-search-result').first().evaluate(e=>document.activeElement===e),true);
 await page.keyboard.press('ArrowDown');await page.keyboard.press('Enter');
 await page.getByRole('heading',{name:'樱花街角',exact:true}).waitFor();
 await page.keyboard.press('Control+k');
 const search=page.getByLabel('搜索会话或当前文件');await search.fill('搜索工具');await page.keyboard.press('Enter');
 await page.getByRole('heading',{name:'搜索工具接入',exact:true}).waitFor();
 await page.keyboard.press('Control+k');await search.fill('<img src=x onerror=alert(1)>');
 await page.getByText('没有找到匹配项。',{exact:true}).waitFor();assert.equal(await page.locator('.desk-search-dialog img').count(),0);
 await page.keyboard.press('Escape');assert.equal(await page.locator('dialog[open]').count(),0);
 await page.keyboard.press('Control+k');assert.equal(await search.inputValue(),'');await search.fill('樱花');await page.keyboard.press('Enter');
 await page.getByRole('heading',{name:'樱花街角',exact:true}).waitFor();
 await page.keyboard.press('Control+k');await page.getByRole('button',{name:'当前文件',exact:true}).click();await search.fill('场景预览');await page.keyboard.press('Enter');
 await page.locator('.image-viewer').waitFor();await page.keyboard.press('Escape');
 assert.equal(await page.locator('.image-viewer').count(),0);
 await page.locator('.tool-entry summary').first().click();
 const detail=page.locator('.tool-entry[open] .tool-details').first();
 assert.ok(await detail.evaluate(e=>e.clientHeight<=220));
 for(const width of [1100,900,760,600]){
  await page.setViewportSize({width,height:900});
  if(width<=700)await page.getByRole('button',{name:'切换会话侧栏'}).click();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:resolve(out,`width-${width}.png`)});
  await page.keyboard.press('Control+k');await search.fill('日常');await page.keyboard.press('Enter');
  await page.getByRole('heading',{name:'日常对话',exact:true}).waitFor();
  await page.keyboard.press('Control+k');await search.fill('樱花');await page.keyboard.press('Enter');
 }
 assert.deepEqual(errors,[]);console.log('PASS her-desk actual Vue shell: 8 palette/theme views, 15px body, lower model metadata, modal search/empty/XSS/keyboard/file navigation, bounded tools, 600-1600px, no duplicate public demo link or page errors.');
}finally{await browser?.close();await server.close()}
