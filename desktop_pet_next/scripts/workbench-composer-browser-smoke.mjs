// Real Vue/App/transport with explicitly injected, isolated deferred HTTP replies.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';

const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const server = await createServer({ server: { host: '127.0.0.1', port: 0 } });
let browser;
try {
  await server.listen();
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 950 } });
  page.setDefaultTimeout(9000);
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    const data = window.__COMPOSER_FIXTURE__ = { character: 'cecilia', requests: [], pending: [], file: 0, stops: 0 };
    const json = value => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });
    window.__WORKBENCH_TEST_HOST__ = {
      load: async () => ({ backendUrl: 'http://fixture.invalid', instanceId: 'composer', boundBotId: 'one', profileUserId: 'owner', sessionId: 'desktop', characterPackId: data.character }),
      settings: async () => {}, file: async () => {},
      choose: async () => { const id = ++data.file; return { items: [{ attachment_id: 'file-' + id, title: `附件${id}.md` }] }; },
      listenDrops: async callback => { data.drop = callback; return () => { data.drop = null; }; },
      importPaths: async (_state, agent, paths) => ({items:paths.map(path=>({attachment_id:'native-'+path,title:'原生拖入.png'}))}),
      fetch: async (input, init) => {
        const url = new URL(input), path = url.pathname.split('/workbench')[1], agent = url.searchParams.get('agent_id') || '';
        if (path === '/attachments') {
          const files=init.body.getAll('files');
          data.uploads ??= []; data.uploads.push({agent,names:files.map(file=>file.name)});
          if (files.some(file=>file.name==='fail.png')) return json({ok:false,reason:'上传失败测试'});
          if (files.some(file=>file.name==='slow.png')) await new Promise(resolve=>{data.finishUpload=resolve;});
          return json({ok:true,items:files.map(file=>({attachment_id:'paste-'+file.name,title:file.name}))});
        }
        const body = init?.body ? JSON.parse(init.body) : undefined;
        if (path === '/messages') {
          const request = { agent, body, character: url.searchParams.get('character_pack_id') };
          data.requests.push(request);
          return new Promise((resolve, reject) => data.pending.push({ resolve: () => resolve(json({ ok: true, run_id: 'accepted-' + data.requests.length })), reject: message => reject(Error(message)) }));
        }
        if (path === '/sessions') return json({ ok: true, character: { name: '角色A' }, sessions: [{ agent_id: 'b', label: '工作B', archived: false, status: 'running' }], next_cursor: 0 });
        if (path === '/state') return json({ status: 'running', job_id: 'run-' + agent, execution_epoch:1, state_revision:1, recovery:{} });
        if (path === '/events') return json({ events: [], cursor: 0, previous_cursor: null, has_more: false });
        if (path === '/history') return json({ messages: [], has_more: false, next_before_seq: null });
        if (path === '/goal') return json({ ok: true, goal: null, execution: { available: true, armed: false } });
        if (path === '/questions') return json({ ok: true, questions: [] });
        if (path === '/stop') { data.stops++; return json({ ok: true }); }
        throw Error('unexpected fixture endpoint: ' + path);
      },
    };
  });
  await page.goto(server.resolvedUrls.local[0] + 'workbench.html?test=1');
  const draft = page.getByRole('textbox', { name: '消息内容' });
  const send = page.getByRole('button', { name: '发送消息', exact: true });
  const select = async name => { await page.getByRole('button', { name: new RegExp('^' + name) }).click(); await page.locator('header').getByRole('heading', { name, exact: true }).waitFor(); };
  const requests = () => page.evaluate(() => window.__COMPOSER_FIXTURE__.requests);
  const settle = (index, error = '') => page.evaluate(({ index, error }) => { const p = window.__COMPOSER_FIXTURE__.pending[index]; error ? p.reject(error) : p.resolve(); }, { index, error });
  const waitRequests = count => page.waitForFunction(count => window.__COMPOSER_FIXTURE__.pending.length === count, count);
  const waitText = value => page.waitForFunction(value => document.querySelector('textarea[aria-label="消息内容"]').value === value, value);

  await draft.fill('A 慢发送'); await send.click(); await waitRequests(1);
  await draft.press('Enter'); assert.equal((await requests()).length, 1, 'duplicate Enter stays guarded');
  await select('工作B'); await draft.fill('B 独立发送'); assert.equal(await send.isEnabled(), true);
  await send.click(); await waitRequests(2);
  await select('角色A'); assert.equal(await send.isDisabled(), true, 'returning to A retains A pending');
  await settle(1); await page.waitForTimeout(80);
  assert.equal(await send.isDisabled(), true, 'B receipt cannot release A');
  await draft.fill('A 新草稿'); await settle(0); await page.waitForFunction(() => !document.querySelector('.send-button').disabled);
  assert.equal(await draft.inputValue(), 'A 新草稿', 'accepted old text does not clear edits');
  await select('工作B'); assert.equal(await draft.inputValue(), '', 'background accepted B clears only B');

  await select('角色A'); await send.click(); await waitRequests(3);
  await select('工作B'); await draft.fill('B 保留草稿'); await settle(2, 'A_delayed_failure');
  await page.waitForTimeout(100);
  assert.equal(await page.getByText('Error: A_delayed_failure', { exact: true }).count(), 0, 'late failure does not leak into B notice');
  assert.equal(await draft.inputValue(), 'B 保留草稿');
  await select('角色A'); await page.getByRole('status').filter({ hasText: 'A_delayed_failure' }).waitFor();
  assert.equal(await draft.inputValue(), 'A 新草稿'); await send.click(); await waitRequests(4);
  const sent = await requests(); assert.equal(sent[2].body.request_id, sent[3].body.request_id, 'unknown outcome retry preserves request id');
  await settle(3); await waitText('');

  await page.getByRole('button', { name: '添加附件' }).click();
  await page.getByText('附件1.md', { exact: true }).waitFor();
  assert.equal(await send.isDisabled(), true); assert.equal(await send.getAttribute('title'), '请填写消息后发送附件');
  await page.getByText('请填写消息后发送附件。', { exact: true }).waitFor();
  await draft.press('Enter'); assert.equal((await requests()).length, 4);
  assert.equal(await page.evaluate(() => window.__COMPOSER_FIXTURE__.stops), 0, 'attachment-only never dispatches stop');
  await page.getByRole('button', { name: '停止当前运行', exact: true }).click();
  await page.waitForFunction(() => window.__COMPOSER_FIXTURE__.stops === 1);
  await draft.fill('附件文字'); await send.click(); await waitRequests(5);
  await page.getByRole('button', { name: '添加附件' }).click(); await page.getByText('附件2.md', { exact: true }).waitFor();
  await settle(4); await page.getByText('附件1.md', { exact: true }).waitFor({ state: 'detached' });
  assert.equal(await draft.inputValue(), '附件文字', 'new files retain the accompanying draft');
  await page.getByText('附件2.md', { exact: true }).waitFor();
  await send.click(); await waitRequests(6); await settle(5); await waitText('');
  assert.equal(await page.locator('.attachment-chip').count(), 0);
  await page.getByRole('status').filter({ hasText: '已向原运行发送停止请求' }).waitFor();

  await draft.fill('旧身份请求'); await send.click(); await waitRequests(7);
  await page.evaluate(() => { window.__COMPOSER_FIXTURE__.character = 'other'; window.dispatchEvent(new Event('focus')); });
  await waitText(''); await draft.fill('新身份请求'); assert.equal(await send.isEnabled(), true);
  await send.click(); await waitRequests(8); await settle(6, 'old_scope_failure');
  await page.waitForTimeout(100);
  assert.equal(await page.getByText('Error: old_scope_failure', { exact: true }).count(), 0);
  assert.equal(await send.isDisabled(), true, 'old scope completion cannot release new scope');
  await settle(7); await waitText('');
  // Re-entering the old scope retains its failed draft, not the new scope's result.
  await page.evaluate(() => { window.__COMPOSER_FIXTURE__.character = 'cecilia'; window.dispatchEvent(new Event('focus')); });
  await waitText('旧身份请求');
  await page.reload(); await waitText('旧身份请求');
  assert.equal(await send.isEnabled(), true, 'a reopened page does not invent an in-flight local lock');
  await draft.evaluate(el => {
    const clipboardData=new DataTransfer(); clipboardData.setData('text/plain','普通文字');
    const event=new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true});
    el.dispatchEvent(event); if(event.defaultPrevented) throw Error('normal text paste prevented');
  });
  await draft.evaluate(el => { const clipboardData=new DataTransfer();clipboardData.items.add(new File(['pixels'],'clipboard.png',{type:'image/png'}));el.dispatchEvent(new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true})); });
  await page.getByRole('button',{name:'移除附件 clipboard.png',exact:true}).waitFor();
  await page.locator('main').evaluate(el => { const dataTransfer=new DataTransfer();dataTransfer.items.add(new File(['notes'],'drop.txt',{type:'text/plain'}));el.dispatchEvent(new DragEvent('dragenter',{dataTransfer,bubbles:true,cancelable:true})); });
  await page.getByText('松开以上传文件或图片到当前会话',{exact:true}).waitFor();
  await page.locator('main').evaluate(el => { const dataTransfer=new DataTransfer();dataTransfer.items.add(new File(['notes'],'drop.txt',{type:'text/plain'}));el.dispatchEvent(new DragEvent('drop',{dataTransfer,bubbles:true,cancelable:true})); });
  await page.getByRole('button',{name:'移除附件 drop.txt',exact:true}).waitFor();
  await page.evaluate(()=>window.__COMPOSER_FIXTURE__.drop({type:'drop',paths:['C:/native.png']}));
  await page.getByRole('button',{name:'移除附件 原生拖入.png',exact:true}).waitFor();
  await draft.evaluate(el => { const clipboardData=new DataTransfer();clipboardData.items.add(new File(['bad'],'fail.png',{type:'image/png'}));el.dispatchEvent(new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true})); });
  await page.getByText('Error: 上传失败测试',{exact:true}).waitFor();
  assert.equal(await draft.inputValue(),'旧身份请求','uploads preserve text draft');
  await page.getByRole('button',{name:'移除附件 clipboard.png',exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'移除附件 clipboard.png',exact:true}).count(),0);
  await draft.evaluate(el => { const clipboardData=new DataTransfer();clipboardData.items.add(new File(['slow'],'slow.png',{type:'image/png'}));el.dispatchEvent(new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true})); });
  await page.getByText('正在上传附件…',{exact:true}).waitFor();
  assert.equal(await send.isDisabled(),true,'cannot send before attachment receipt');
  await select('工作B');
  await page.evaluate(()=>window.__COMPOSER_FIXTURE__.finishUpload());
  await page.getByText('正在上传附件…',{exact:true}).waitFor({state:'hidden'});
  assert.equal(await page.getByRole('button',{name:'移除附件 slow.png',exact:true}).count(),0,'late upload must not leak into B');
  await select('角色A'); await page.getByRole('button',{name:'移除附件 slow.png',exact:true}).waitFor();
  await mkdir(resolve('tmp/workbench-composer'), { recursive: true });
  await page.screenshot({ path: resolve('tmp/workbench-composer/composer.png'), fullPage: true });
  assert.deepEqual(errors, []);
  console.log('Workbench composer browser smoke passed: independent slow sends, duplicate guards, scope switch, text paste, clipboard image multipart, DOM drop, injected native drop, upload failure, removal, attachment-only and explicit stop.');
} finally {
  await browser?.close();
  await server.close();
}
