// Isolated real ConversationView regression: reader choices own disclosure state.
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { createServer } from 'vite';
const { chromium } = await import(process.env.AKANE_PLAYWRIGHT_MODULE || 'playwright');
const output = resolve('tmp/workbench-disclosure');
const server = await createServer({ cacheDir: `${output}/vite-cache`, optimizeDeps: { entries: ['src/workbench/main.ts'] }, server: { host: '127.0.0.1', port: 0 }, plugins: [{
  name: 'disclosure-smoke',
  resolveId(id) { if (id === '/__disclosure_deps.js') return '\0disclosure-deps'; },
  load(id) { if (id === '\0disclosure-deps') return `
    export { createApp, h, reactive, nextTick } from 'vue';
    export { default as ConversationView } from '/src/workbench/conversation/ConversationView.vue';
    export { createEventProjection } from '/src/workbench/app/projection.ts';
    import '/src/workbench/ui/workbench.css';
    import '/src/workbench/ui/appearance.css';
    import '/src/workbench/ui/rich-text.css';
  `; },
  configureServer(server) { server.middlewares.use('/__disclosure_smoke', (_req, res) => {
    res.setHeader('Content-Type', 'text/html');
    res.end('<!doctype html><html data-theme="light" data-palette="character"><head><meta charset="utf-8"></head><body><div id="fixture"></div><script type="module" src="/@vite/client"></script></body></html>');
  }); },
}] });
let browser;
try {
  await mkdir(output, { recursive: true });
  await server.listen();
  browser = await chromium.launch({ channel: process.env.AKANE_BROWSER_CHANNEL || 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1100, height: 900 }, reducedMotion: 'reduce' });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(`${server.resolvedUrls.local[0]}__disclosure_smoke`, {timeout:60000});
  await page.evaluate(async () => {
    const { createApp, h, reactive } = await import('/__disclosure_deps.js');
    const { ConversationView } = await import('/__disclosure_deps.js');
    const tool = { id: 't1', name: 'run_command', target: 'npm run build', input: { command: 'npm run build' }, output: '', status: 'running', inputSequence: 1, process: { run_id: 'exec1' } };
    const message = { id: 'm1', runId: 'r1', role: 'assistant', speaker: '实际工作会话', text: '开始检查构建。', time: '14:00', phase: 'thinking', reasoning: '供应商思考文本', tools: [tool] };
    const state = reactive({ session: { id: 's1', name: '隔离验收', speaker: '实际工作会话', kind: 'agent', status: 'running', model: '', archived: false }, messages: [message], detailed: false });
    window.fixture = state;
    window.calls = [];
    window.makeMessage = (id, extra = {}) => ({ id, runId: 'r1', role: 'assistant', speaker: '实际工作会话', time: '14:01', text: '新的模型正文 ' + id, phase: 'completed', turnStatus: 'completed', ...extra });
    createApp({ render: () => h('main', { class: 'workbench', style: 'height:100vh;display:flex;flex-direction:column;padding:24px' }, [
      h(ConversationView, { key: state.session.id, session: state.session, messages: state.messages, detailed: state.detailed, resources: [], onTool: tool => window.calls.push(tool.id), onProcess: tool => window.calls.push('process:' + tool.id) }),
    ]) }).mount('#fixture');
  });
  const tool = page.locator('[data-message-id="m1"] .tool-entry').first();
  const reasoning = page.locator('[data-message-id="m1"] .reasoning-block');
  await tool.waitFor();
  assert.equal(await reasoning.evaluate(el => el.open), true, 'thinking auto default');
  assert.equal(await tool.evaluate(el => el.open), false, 'long command never automatically expands');
  await page.evaluate(() => { window.fixture.detailed = true; });
  await page.waitForTimeout(450);
  assert.equal(await tool.evaluate(el => el.open), false, 'trace tab also leaves command output closed');
  assert.deepEqual(await page.evaluate(() => window.calls), [], 'closed command performs no detail reads or polling');
  await page.evaluate(() => { window.fixture.detailed = false; });
  await tool.locator('summary').click();
  await reasoning.locator('summary').click(); // explicit closed wins even when thinking
  await page.evaluate(() => { window.originalStep = document.querySelector('[data-message-id="m1"]'); window.fixture.messages[0].reasoning += '，继续。'; });
  assert.equal(await reasoning.evaluate(el => el.open), false);
  // This was the regression: a moving split reparented m1 and lost its opened tool.
  await page.evaluate(() => {
    for (let i = 2; i <= 7; i++) window.fixture.messages.push(window.makeMessage('m' + i));
    window.fixture.messages[0].phase = 'completed';
    Object.assign(window.fixture.messages[0].tools[0], { status: 'completed', resultSequence: 2, duration: '1.2s', outputLoaded: true, output: 'build output\n'.repeat(40) });
    window.fixture.session.status = 'completed';
  });
  await page.waitForFunction(() => document.querySelectorAll('.step-speaker').length === 7);
  assert.equal(await page.evaluate(() => document.querySelector('[data-message-id="m1"]') === window.originalStep), true, 'stable instance');
  assert.equal(await tool.evaluate(el => el.open), true, 'completed tool stays manually open');
  assert.equal(await reasoning.evaluate(el => el.open), false, 'manual reasoning close wins');
  await reasoning.locator('summary').click();
  await page.evaluate(() => { window.fixture.messages[0].phase = 'streaming'; window.fixture.messages[0].text += ' 新增正文'; });
  assert.equal(await reasoning.evaluate(el => el.open), true, 'manual open survives streaming phase');
  await tool.locator('summary').click();
  await page.evaluate(() => { window.fixture.detailed = true; window.fixture.messages[0].tools[0].status = 'running'; });
  assert.equal(await tool.evaluate(el => el.open), false, 'manual close beats detailed/running defaults');
  // Native summary keyboard activation is also an explicit user choice.
  await tool.locator('summary').focus();
  await page.keyboard.press('Enter');
  assert.equal(await tool.evaluate(el => el.open), true);
  assert.ok(await page.evaluate(() => window.calls.includes('t1')), 'real tool load event kept');
  assert.equal(await tool.locator('.tool-details').evaluate(el => getComputedStyle(el).maxHeight), '220px');
  assert.equal(await tool.locator('.tool-target').evaluate(el => getComputedStyle(el).color), await page.locator('.rich-text').first().evaluate(el => getComputedStyle(el).color), 'summary uses body colour, not muted duration colour');
  // A fresh successful run collapses the process only; final delivery stays outside.
  await page.evaluate(() => {
    window.fixture.session = { ...window.fixture.session, id: 'success', runId: 'success-run', status: 'running' };
    window.fixture.detailed = false;
    window.fixture.messages = [window.makeMessage('success-trace', {runId:'success-run',phase:'streaming',turnStatus:'running',text:'执行过程中的说明'})];
  });
  await page.locator('[data-message-id="success-trace"]').waitFor();
  await page.evaluate(() => {
    Object.assign(window.fixture.messages[0], {phase:'completed',turnStatus:'completed'});
    window.fixture.messages.push(window.makeMessage('success-final', {runId:'success-run',isFinal:true,text:'最终回答留在外面'}));
    window.fixture.session.status = 'completed';
  });
  await page.getByText('最终回答留在外面', {exact:true}).waitFor();
  assert.equal(await page.locator('.run-work-summary').evaluate(e=>e.open), false, 'successful run defaults collapsed');
  assert.equal(await page.locator('[data-message-id="success-trace"]').count(), 0);
  assert.equal(await page.locator('.run-work-summary [data-message-id="success-final"]').count(), 0, 'final body never hidden in trace');
  // Real durable event shapes: old failed/running tool receipts do not own run state.
  await page.evaluate(async () => {
    const { createEventProjection } = await import('/__disclosure_deps.js');
    window.fixture.session = { ...window.fixture.session, id:'events', runId:'events-run', status:'running' };
    window.fold = createEventProjection(window.fixture.session);
    window.seq = 0;
    window.ev = (type,data={}) => ({sequence:++window.seq,type,data,run_id:'events-run',at:1,content_length:0});
    const events=[window.ev('run_start'),window.ev('model_start',{request_id:'actual'}),
      window.ev('model_delta',{request_id:'actual',kind:'text',text:'过程说明必须位于过程内部'}),
      window.ev('model_end',{request_id:'actual',status:'completed'})];
    for(let i=0;i<68;i++) events.push(window.ev('tool_start',{call_ref:'real-'+i,tool_type:'run_command',summary:'check '+i}),
      window.ev('tool_result',{call_ref:'real-'+i,tool_type:'run_command',status:i===0?'failed':'running'}));
    window.fixture.messages=[...window.fold.append(events).messages];
  });
  const actual = page.locator('.run-work-summary');
  assert.equal(await actual.evaluate(e=>e.open), true);
  assert.ok((await actual.locator(':scope > summary').innerText()).includes('68 次工具调用'));
  await actual.locator(':scope > summary').click();
  assert.equal(await actual.evaluate(e=>e.open), false, 'failed tool cannot veto manual collapse');
  await page.evaluate(() => {
    window.fixture.session.status='paused'; window.fixture.session.recovery={stage:'waiting_service'};
    window.fixture.messages=[...window.fold.append([window.ev('final',{text:'独立最终交付',status:'completed'})]).messages];
  });
  await page.getByText('独立最终交付',{exact:true}).waitFor();
  assert.equal(await actual.evaluate(e=>e.open), false, 'recovery/final update preserves manual close');
  await actual.locator(':scope > summary').focus(); await page.keyboard.press('Enter');
  assert.equal(await actual.evaluate(e=>e.open), true, 'outer keyboard toggle remains usable');
  await page.evaluate(() => {
    window.fixture.session.status='completed'; window.fixture.session.recovery=undefined;
    window.fixture.messages=[...window.fold.append([window.ev('run_end',{model_status:'completed'})]).messages];
  });
  assert.equal(await actual.evaluate(e=>e.open), true, 'manual open survives actual completion');
  // New view without reader overrides uses real completion despite stale tool statuses.
  await page.evaluate(() => { window.fixture.session={...window.fixture.session,id:'fresh-events'}; });
  assert.equal(await actual.evaluate(e=>e.open), false, 'completed 68-tool run defaults closed');
  assert.ok(!(await actual.locator(':scope > summary').innerText()).includes('正在执行'));
  assert.equal(await actual.locator(':scope > summary .trace-attention').count(),0,'completed processes do not repeat tool-level warnings');
  assert.equal(await actual.getByText('独立最终交付',{exact:true}).count(),0);
  await actual.locator(':scope > summary').click();
  await actual.getByText('过程说明必须位于过程内部',{exact:true}).waitFor();
  for(const status of ['failed','stopped']) {
    await page.evaluate(status=>{ window.fixture.session={...window.fixture.session,id:'terminal-'+status,status}; },status);
    assert.equal(await actual.evaluate(e=>e.open),false, 'terminal outcome folds without user choice');
    assert.ok((await actual.locator(':scope > summary').innerText()).includes(status==='failed'?'执行失败':'执行已停止'));
    await actual.locator(':scope > summary').click();
    assert.equal(await actual.evaluate(e=>e.open),true);
  }
  // Fresh session with the same message/tool IDs: no stale overrides; old history is lazy.
  await page.evaluate(() => {
    window.fixture.session = { ...window.fixture.session, id: 's2', status: 'completed' };
    window.fixture.detailed = false;
    window.fixture.messages = [1, 2, 3, 4, 5].map(i => window.makeMessage('m' + i, { reasoning: '旧思考', tools: [{ id: 't' + i, name: 'project_inspect', target: 'src/main.ts', input: {}, output: 'read output', status: 'completed', resultSequence: 10 }] }));
  });
  const history = page.locator('.run-work-summary');
  await history.waitFor();
  assert.equal(await page.locator('[data-message-id="m1"]').count(), 0, 'unopened history lazy');
  await history.locator(':scope > summary').click();
  await tool.waitFor();
  assert.equal(await tool.evaluate(el => el.open), false, 'new session clears overrides');
  await tool.locator('summary').click();
  await reasoning.locator('summary').click();
  await page.evaluate(() => { window.fixture.messages.push(window.makeMessage('m6')); });
  assert.equal(await history.evaluate(el => el.open), true, 'history stays open on append');
  assert.equal(await tool.evaluate(el => el.open), true);
  await history.locator(':scope > summary').click();
  assert.equal(await page.locator('[data-message-id="m1"]').count(), 0, 'closed history unmounts polling');
  await history.locator(':scope > summary').click();
  assert.equal(await tool.evaluate(el => el.open), true, 'lazy remount restores explicit tool choice');
  assert.equal(await reasoning.evaluate(el => el.open), true, 'lazy remount restores explicit reasoning choice');
  await page.evaluate(() => {
    window.fixture.messages.push(window.makeMessage('phase', { text: '', phase: 'thinking' }));
    window.fixture.messages.push(window.makeMessage('edit', { text: '-before\n+after', edit: { operation: 'update', path: 'src/main.ts' } }));
  });
  assert.equal(await page.locator('[data-message-id="phase"] .step-speaker').count(), 0, 'no phase-only duplicate avatar');
  const edit = page.locator('.inline-file-edit');
  await edit.locator(':scope > summary').click();
  await page.evaluate(() => { window.fixture.messages.push(window.makeMessage('m9')); });
  assert.equal(await edit.evaluate(el => el.open), true, 'edited diff keeps user selection');
  assert.equal(await edit.locator(':scope > summary').evaluate(el => getComputedStyle(el).borderTopWidth), '0px', 'inline edit is not the old card');
  await page.evaluate(() => { window.fixture.messages[0].timing = { elapsed_ms: 1200 }; });
  const request = page.locator('[data-message-id="m1"] .request-details');
  assert.equal(await request.count(), 0, 'conversation view hides per-turn request details');
  await page.evaluate(() => { window.fixture.detailed = true; });
  await request.locator('summary').click();
  await history.locator(':scope > summary').click();
  await history.locator(':scope > summary').click();
  assert.equal(await request.evaluate(el => el.open), true, 'request details survive lazy remount too');
  await page.evaluate(() => { window.fixture.detailed = false; });
  await page.evaluate(() => {
    window.fixture.messages[0].tools.push(...[
      ['write_file', 'completed', 'src/components/ActualResult.vue'],
      ['run_command', 'failed', 'npm run build'],
      ['akane.image-generation.run.v1', 'queued', '生成预览图'],
    ].map(([name, status, target], i) => ({ id: 'visual-' + i, name, status, target, input: {}, output: '', duration: '1.2s' })));
  });
  for (const theme of ['light', 'dark']) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    await tool.scrollIntoViewIfNeeded();
    await page.screenshot({ path: resolve(output, `${theme}.png`) });
  }
  await page.setViewportSize({ width: 420, height: 850 });
  await tool.scrollIntoViewIfNeeded();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'narrow page no horizontal overflow');
  await page.screenshot({ path: resolve(output, 'narrow.png') });
  // A quiet request keeps its ordinary thinking state until a real failure is observed.
  await page.evaluate(() => {
    window.fixture.session = {...window.fixture.session, id:'quiet', runId:'quiet', status:'running'};
    window.fixture.detailed = true;
    window.fixture.messages = [window.makeMessage('request', {runId:'quiet',phase:'thinking',turnStatus:'running',text:'',reasoning:'部分思考',startedAt:Date.now()/1000-50,lastVisibleDeltaAt:Date.now()/1000-22})];
  });
  await page.locator('.reasoning-block .activity-dot').waitFor();
  assert.equal(await page.getByText(/秒无新增可见输出/).count(), 0);
  await page.evaluate(() => { window.fixture.session.status = 'failed'; });
  assert.equal(await page.locator('.reasoning-block .activity-dot').count(),0);
  await page.evaluate(() => { Object.assign(window.fixture.messages[0], {phase:'failed',failureKind:'read_timeout',timing:{elapsed_ms:39000}}); });
  const failed = page.locator('.model-feedback .model-phase');
  await failed.waitFor();
  assert.match(await failed.innerText(), /请求失败：读取超时.*39\.0s/s);
  await page.evaluate(() => { window.fixture.messages[0].failureKind='stream_interrupted'; });
  assert.match(await failed.innerText(), /响应流中断/);
  await page.evaluate(() => { window.fixture.messages[0].failureKind=undefined; });
  assert.doesNotMatch(await failed.innerText(), /超时|中断/);
  // Replay persisted receipt metadata; a failed file precondition is neither
  // a successful edit nor an invocation error. Raw evidence is one click away.
  await page.evaluate(async () => {
    const {createEventProjection} = await import('/__disclosure_deps.js');
    const state = window.fixture;
    state.session = {...state.session, runId:'receipts', status:'completed'};
    const events = [
      {call_ref:'patch', tool_type:'apply_patch', status:'failed', reason:'hunk_not_applicable', output_source:'capability_result'},
      {call_ref:'read', tool_type:'project_inspect', status:'succeeded'},
    ].map((data, i) => ({sequence:i+1, run_id:'receipts', type:'tool_result', at:1, content_length:42, data}));
    state.messages = createEventProjection(state.session).append(events).messages;
    state.messages[0].tools.forEach((tool, i) => Object.assign(tool, {outputLoaded:true,
      output:i === 0 ? '{"is_error":true,"reason":"hunk_not_applicable"}' : 'error / 错误是文件的原文'}));
  });
  const patchRow = page.locator('.tool-entry[data-status="unchanged"]');
  await patchRow.locator(':scope > summary').click();
  assert.equal(await page.locator('.trace-attention').count(), 0);
  assert.equal(await patchRow.locator('.tool-status').getAttribute('title'), '文件未修改');
  assert.doesNotMatch(await patchRow.innerText(), /is_error|hunk_not_applicable|执行失败/);
  await patchRow.getByText('查看原始回执').click();
  assert.match(await patchRow.locator('.tool-output').innerText(), /hunk_not_applicable/);
  assert.equal(await patchRow.locator('.is-error').count(), 0);
  const readRow = page.locator('.tool-entry[data-status="completed"]');
  await readRow.locator(':scope > summary').click();
  assert.match(await readRow.locator('.tool-output').innerText(), /error \/ 错误/);
  assert.equal(await readRow.locator('.is-error').count(), 0);
  assert.deepEqual(errors, []);
  console.log('PASS disclosure: stable step on append/completion, manual open/close and keyboard, session reset, lazy history/remount, actual tool events, V10 headers/220px/narrow.');
} finally {
  await browser?.close();
  await server.close();
}
