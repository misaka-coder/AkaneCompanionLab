// Full workbench shell with local demo files. No user sessions, paths or model calls.
import assert from 'node:assert/strict';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({server:{host:'127.0.0.1',port:0}});
let browser;
try {
  await server.listen();
  browser = await chromium.launch({channel:process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless:true});
  const page = await browser.newPage({viewport:{width:1400,height:850},reducedMotion:'reduce'});
  const errors=[]; page.on('pageerror',e=>errors.push(String(e)));
  await page.goto(server.resolvedUrls.local[0]+'workbench.html?demo=1');
  const files=page.getByTitle('会话文件',{exact:true}), list=page.locator('.resource-file-list');
  const dialog=page.getByRole('dialog',{name:'图片放大预览'});
  const chatImage=page.getByRole('button',{name:'场景预览.svg',exact:true});
  await chatImage.click(); await dialog.waitFor(); await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  assert.equal(await list.count(),0);
  await files.click(); await list.waitFor(); assert.equal(await dialog.count(),0);
  await page.addStyleTag({content:'.resource-file-list{max-height:100px;flex:none}'});
  const pick=list.getByRole('button',{name:/开发说明\.md/}); await pick.scrollIntoViewIfNeeded();
  const top=await list.evaluate(el=>el.scrollTop); assert.ok(top>0);
  await pick.click(); await page.locator('.resource-heading').filter({hasText:'开发说明.md'}).waitFor();
  await page.keyboard.press('Escape'); await list.waitFor();
  assert.equal(await list.evaluate(el=>el.scrollTop),top);
  assert.equal(await pick.evaluate(el=>document.activeElement===el),true);
  await list.getByRole('button',{name:/场景预览\.svg/}).click(); await dialog.waitFor();
  await page.getByRole('button',{name:'关闭图片预览'}).click(); await list.waitFor();
  await list.getByRole('button',{name:/index\.html/}).click();
  await page.getByTitle('静态作品示例').waitFor(); await files.click(); await list.waitFor();
  assert.equal(await page.locator('.resource-panel iframe').count(),0);
  await files.click(); await list.waitFor({state:'hidden'}); await files.click(); await list.waitFor();
  assert.deepEqual(errors,[]); console.log('PASS: chat image → chat; toolbar always opens files; A → list at same scroll/focus → B; list image close returns to files.');
} finally {await browser?.close(); await server.close();}
