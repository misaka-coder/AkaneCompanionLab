// Exercise the real Vue projection and HTTP boundary with controlled process replies.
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
  page.setDefaultTimeout(10000);
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    const start = { sequence: 1, run_id: 'run-a', type: 'tool_start', at: Date.now() / 1000 - 3,
      content_length: 0, data: { tool_type: 'read_task_output', call_ref: 't1', summary: 'cmd1 · 等待输出' } };
    const state = window.__PROCESS_FIXTURE__ = {
      events: [start], contentReads: 0, activityReads: 0, deferContent: true, deferActivity: false,
      contentPending: [], activityPending: [], failActivity: false, status: 'running', tail: '',
      inputReads: 0, deferInput: true, inputPending: [], extraReads: {}, failInput: true,
    };
    const json = value => new Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });
    window.__WORKBENCH_TEST_HOST__ = {
      load: async () => ({ backendUrl: 'http://fixture.invalid', instanceId: 'process-smoke', boundBotId: 'one',
        profileUserId: 'owner', sessionId: 'desktop', characterPackId: 'cecilia' }),
      settings: async () => {}, choose: async () => ({ items: [] }), file: async () => {},
      fetch: async input => {
        const url = new URL(input), path = url.pathname.split('/workbench')[1], agent = url.searchParams.get('agent_id') || '';
        if (path === '/sessions') return json({ ok: true, character: { name: '角色A' },
          sessions: [{ agent_id: 'b', label: '工作B', archived: false, status: 'idle' }], next_cursor: 0 });
        if (path === '/state') return json({ status: 'running', job_id: 'run-' + agent, execution_epoch: 1, state_revision: 1, recovery: {} });
        if (path === '/events') {
          const rows = agent ? [] : state.events.filter(event => event.sequence > Number(url.searchParams.get('after') || 0));
          return json({ events: rows, cursor: rows.at(-1)?.sequence || 0, previous_cursor: null, has_more: false });
        }
        if (path === '/history') return json({ messages: [], has_more: false, next_before_seq: null });
        if (path === '/goal') return json({ ok: true, goal: null, execution: { available: true, armed: false } });
        if (path === '/questions') return json({ ok: true, questions: [] });
        if (path === '/content/1') {
          state.inputReads++;
          const response = () => json({ ok: true, text: '{"task_ref":"cmd1","wait_seconds":60}', total: 42, next_offset: null });
          return state.deferInput ? new Promise(resolve => state.inputPending.push(() => resolve(response()))) : response();
        }
        if (/^\/content\/[3-6]$/.test(path)) {
          state.extraReads[path] = (state.extraReads[path] || 0) + 1;
          if (path === '/content/5' && state.failInput) throw Error('fixture_input_read_failed');
          const text = path === '/content/3' ? '{}' : path === '/content/6' ? 'fixture tool business failure' : '';
          return json({ ok: true, text, total: text.length, next_offset: null });
        }
        if (path === '/content/2') {
          state.contentReads++;
          const response = () => json({ ok: true, text: '', total: 0, next_offset: null });
          return state.deferContent ? new Promise(resolve => state.contentPending.push(() => resolve(response()))) : response();
        }
        if (path === '/activity/2') {
          state.activityReads++;
          if (state.failActivity) throw Error('fixture_process_read_failed');
          const response = () => json({ ok: true, status: state.status, tail: state.tail,
            next_cursor: state.status === 'running' ? 'cursor2' : null, exit_code: state.status === 'running' ? null : 0,
            progress: { elapsed_seconds: 120, output_bytes: state.tail ? 6 : 0, output_idle_seconds: state.tail ? 0 : 120 } });
          return state.deferActivity ? new Promise(resolve => state.activityPending.push(() => resolve(response()))) : response();
        }
        throw Error('unexpected fixture endpoint: ' + path);
      },
    };
  });
  await page.goto(server.resolvedUrls.local[0] + 'workbench.html?test=1', { timeout: 60000 });
  const entry = page.locator('.tool-entry').first();
  await entry.locator('summary').click();
  await entry.getByText('正在读取调用参数…', { exact: true }).waitFor();
  assert.equal(await entry.locator('.source-code').count(), 0, 'slow input must not flash an invented {}');
  await page.evaluate(() => { const s = window.__PROCESS_FIXTURE__; s.deferInput = false; s.inputPending.splice(0).forEach(resolve => resolve()); });
  await entry.locator('.source-code').filter({ hasText: 'wait_seconds' }).waitFor();
  await page.getByText('正在等待进程输出…', { exact: false }).waitFor();
  assert.match(await entry.innerText(), /本次调用已等待 \d+ 秒/);
  assert.equal(await entry.locator('pre.tool-output').count(), 0, 'pending query has no empty output box');
  assert.equal(await entry.getByRole('button', { name: '复制工具输出', exact: true }).count(), 0);
  await mkdir(resolve('tmp/workbench-process'), { recursive: true });
  await page.screenshot({ path: resolve('tmp/workbench-process/waiting.png'), fullPage: true });

  await page.evaluate(() => window.__PROCESS_FIXTURE__.events.push({ sequence: 2, run_id: 'run-a', type: 'tool_result',
    at: Date.now() / 1000, content_length: 0, data: { tool_type: 'read_task_output', call_ref: 't1', status: 'succeeded',
      duration_ms: 60000, execution: { run_id: 'exec1', status: 'running' } } }));
  await page.getByText('正在读取工具回执…', { exact: true }).waitFor();
  await page.getByText('已捕获输出 0 字节', { exact: true }).waitFor();
  await page.evaluate(() => { const s = window.__PROCESS_FIXTURE__; s.deferContent = false; s.contentPending.splice(0).forEach(resolve => resolve()); });
  await page.getByText('本次工具回执没有文本输出。', { exact: true }).waitFor();
  await page.getByText('进程仍在运行，尚未读取到输出。', { exact: true }).waitFor();
  await entry.locator('summary').click(); await entry.locator('summary').click();
  assert.equal(await page.evaluate(() => window.__PROCESS_FIXTURE__.contentReads), 1, 'empty receipt stays loaded');
  assert.equal(await page.evaluate(() => window.__PROCESS_FIXTURE__.inputReads), 1, 'input detail is reused');

  await page.evaluate(() => { window.__PROCESS_FIXTURE__.failActivity = true; });
  await page.getByRole('alert').filter({ hasText: 'fixture_process_read_failed' }).waitFor();
  const failedCount = await page.evaluate(() => window.__PROCESS_FIXTURE__.activityReads);
  await page.waitForTimeout(850);
  assert.equal(await page.evaluate(() => window.__PROCESS_FIXTURE__.activityReads), failedCount, 'failure stops automatic reads');
  await page.evaluate(() => { const s = window.__PROCESS_FIXTURE__; s.failActivity = false; s.deferActivity = true; });
  await page.getByRole('button', { name: '重试读取进程', exact: true }).click();
  await page.getByRole('button', { name: '重试读取进程', exact: true }).click();
  assert.equal(await page.evaluate(() => window.__PROCESS_FIXTURE__.activityPending.length), 1, 'duplicate retry shares one request');
  const select = async name => {
    await page.locator('.session-row').filter({ hasText: name }).click();
    await page.locator('header').getByRole('heading', { name, exact: true }).waitFor();
  };
  await select('工作B');
  await page.evaluate(() => { const s = window.__PROCESS_FIXTURE__; s.deferActivity = false; s.tail = 'READY\n'; s.status = 'completed'; s.activityPending.splice(0).forEach(resolve => resolve()); });
  assert.equal(await page.locator('.tool-entry').count(), 0, 'late reply cannot appear in the other session');
  await select('角色A');
  assert.equal(await entry.evaluate(e => e.open), false, 're-entered command stays collapsed');
  await entry.locator('summary').click();
  await page.getByRole('button', { name: '重试读取进程', exact: true }).click();
  await page.getByText('进程退出码 0', { exact: true }).waitFor();
  await page.waitForFunction(() => document.querySelector('.process-output')?.textContent.includes('READY'));
  const finalCount = await page.evaluate(() => window.__PROCESS_FIXTURE__.activityReads);
  await page.waitForTimeout(850);
  assert.equal(await page.evaluate(() => window.__PROCESS_FIXTURE__.activityReads), finalCount, 'terminal snapshot stops polling');
  await page.evaluate(() => {
    const s = window.__PROCESS_FIXTURE__;
    for (const [sequence, call_ref, tool_type, summary] of [[3, 't2', 'write_file', 'empty object arguments'], [5, 't3', 'plugin.long.unknown', 'failed fixture invocation']]) {
      s.events.push({ sequence, run_id: 'run-a', type: 'tool_start', at: Date.now() / 1000, content_length: 2, data: { call_ref, tool_type, summary } });
      s.events.push({ sequence: sequence + 1, run_id: 'run-a', type: 'tool_result', at: Date.now() / 1000, content_length: 0,
        data: { call_ref, tool_type, status: sequence === 5 ? 'failed' : 'succeeded', duration_ms: sequence === 5 ? 1234 : undefined } });
    }
  });
  const entries = page.locator('.tool-entry');
  await entries.nth(2).waitFor();
  const empty = entries.nth(1), failed = entries.nth(2);
  assert.equal(await entries.locator('summary .tool-info').count(), 0, 'tool rows have no trailing info icon');
  assert.equal(await entries.locator('summary > svg').count(), 0, 'no trailing chevron');
  await empty.locator('summary').focus();
  await page.keyboard.press('Enter');
  await empty.locator('.source-code').filter({ hasText: '{}' }).waitFor();
  assert.equal(await failed.evaluate(e => e.open), false, 'opening one parallel call leaves the other closed');
  await failed.locator('summary').click();
  await failed.getByText('调用参数读取失败，请重试。', { exact: true }).waitFor();
  assert.equal(await failed.locator('.source-code').count(), 0, 'failed read is not empty arguments');
  assert.equal(await empty.evaluate(e => e.open), true, 'parallel details are independent');
  assert.equal(await failed.locator('summary .tool-status.failed').count(), 1);
  assert.equal(await failed.locator('summary .tool-attention-label').count(), 0, 'no repeated failure suffix');
  await page.evaluate(() => { window.__PROCESS_FIXTURE__.failInput = false; });
  await failed.getByRole('button', { name: '重试读取调用详情', exact: true }).click();
  await failed.getByText('本次参数记录为空。', { exact: true }).waitFor();
  await failed.getByText('fixture tool business failure', { exact: true }).waitFor();
  await failed.locator('summary').click(); await failed.locator('summary').click();
  assert.equal(await page.evaluate(() => window.__PROCESS_FIXTURE__.extraReads['/content/5']), 2, 'loaded empty parameter text is cached after explicit retry');
  for (const width of [1440, 640]) {
    await page.setViewportSize({ width, height: 950 });
    const columns = await entries.locator('summary').evaluateAll(rows => rows.map(row => {
      const box = row.getBoundingClientRect();
      return [...row.children].map(child => Math.round(child.getBoundingClientRect().left - box.left));
    }));
    assert.equal(columns[0].length, 4, 'exactly state/category/summary/duration without an empty icon column');
    assert.deepEqual(columns[1], columns[0], `fixed aligned columns at ${width}px`);
    assert.deepEqual(columns[2], columns[0], `failure/long name cannot shift columns at ${width}px`);
  }
  await page.setViewportSize({ width: 1440, height: 950 });
  await page.screenshot({ path: resolve('tmp/workbench-process/completed.png'), fullPage: true });
  assert.deepEqual(errors, []);
  console.log('Workbench process browser smoke passed: slow/cached/failed/empty arguments, four aligned columns without info icons, keyboard toggle and independent parallel details, pending, delayed receipt, empty output, measured progress, failure, duplicate retry, session switch and re-entry.');
} finally {
  await browser?.close();
  await server.close();
}
