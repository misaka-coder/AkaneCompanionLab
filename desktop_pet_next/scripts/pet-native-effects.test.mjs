import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { loadPetRuntime, createEnvironment, deferred, tick } from './pet-runtime-harness.mjs';

const runtime = await loadPetRuntime();
after(() => runtime.close());
function fixture(t, options = {}) {
  const env = createEnvironment({ tauri: true, ...options });
  const app = runtime.createPetApplication({ ...env, bundledCharacterAssets: {} });
  t.after(() => app.dispose());
  app.state.hitTestEnabled = false;
  const saves = [];
  Object.defineProperty(app.controllers.persistence, 'scheduleSave', { value: () => saves.push(app.state.hitTestEnabled), configurable: true });
  return { ...env, app, saves };
}
const openEvent = { type: 'browser_open_requested', url: 'https://example.com/', label: 'Example' };

test('hit-test failure preserves state and disk, with a failed per-operation receipt even for a no-op target', async t => {
  const { app, saves } = fixture(t, { invoke: async command => { if (command === 'set_hit_test_enabled') throw new Error('fixture native failure'); } });
  for (const value of [true, false]) {
    const operationId = `failed-${value}`;
    const result = await app.controllers.settings.handleSettingsCommand({ command: 'setHitTestEnabled', value, operationId });
    const after = { ...app.controllers.settings.buildSettingsSnapshot(), settingsCommandResult: result };
    assert.equal(result.ok, false);
    assert.equal(result.status, 'failed');
    assert.match(result.reason, /fixture native failure/);
    assert.equal(app.state.hitTestEnabled, false);
    assert.deepEqual(saves, []);
      assert.equal(after.settingsCommandResult.operationId, operationId);
      assert.equal(after.settingsCommandResult.ok, false);
      assert.equal(after.state.hitTestEnabled, false);
  }
});

test('hit-test waits for native unit/null success, serializes rapid writes, then persists each confirmed value', async t => {
  const first = deferred();
  const writes = [];
  const { app, saves } = fixture(t, { invoke: async (command, args) => {
    if (command === 'set_hit_test_enabled') { writes.push(args.enabled); if (writes.length === 1) await first.promise; return null; }
  } });
  const a = app.controllers.settings.handleSettingsCommand({ command: 'setHitTestEnabled', value: true, operationId: 'first' });
  const b = app.controllers.settings.handleSettingsCommand({ command: 'setHitTestEnabled', value: false, operationId: 'second' });
  await tick();
  assert.deepEqual(writes, [true]);
  assert.equal(app.state.hitTestEnabled, false);
  assert.deepEqual(saves, []);
  first.resolve();
  assert.equal((await a).ok, true);
  assert.equal((await b).ok, true);
  assert.deepEqual(writes, [true, false]);
  assert.deepEqual(saves, [true, false]);
  assert.equal(app.state.hitTestEnabled, false);
});

test('hit-test missing native runtime or disposed window does not publish success', async t => {
  const { app, saves } = fixture(t, { tauri: false });
  assert.equal((await app.controllers.window.setHitTestEnabled(true)).ok, false);
  app.dispose();
  assert.equal((await app.controllers.window.setHitTestEnabled(true)).ok, false);
  assert.deepEqual(saves, []);
});

test('browser same-request duplicate is suppressed while pending and after failure; new request retries same URL', async t => {
  const pending = deferred();
  let calls = 0;
  const { app, elements } = fixture(t, { invoke: async command => {
    if (command === 'open_external_url') { calls++; if (calls === 1) { await pending.promise; throw new Error('failed open'); } return null; }
  } });
  const attachments = app.controllers.attachments;
  const first = attachments.handleBrowserOpenEvent(openEvent, 'turn:1');
  await attachments.handleBrowserOpenEvent({ ...openEvent }, 'turn:1');
  assert.equal(calls, 1);
  pending.resolve();
  await first;
  assert.match(elements.status.textContent, /打开网页失败/);
  attachments.applyPayloadBrowserEvents({ tool_events: [{ ...openEvent }] }, 'turn:1');
  await tick();
  assert.equal(calls, 1);
  await attachments.handleBrowserOpenEvent(openEvent, 'turn:2');
  assert.equal(calls, 2);
  assert.match(elements.status.textContent, /已打开网页/);
});

test('actual streamed and final payload paths share the live turn identity; next turn opens again', async t => {
  const { app, nativeCalls } = fixture(t);
  const { chat } = app.controllers;
  for (let i = 0; i < 2; i++) {
    const token = chat.beginTurn('test');
    async function* stream() {
      yield { ...openEvent };
      yield { type: 'final', payload: { speech: 'done', tool_events: [{ ...openEvent }] } };
    }
    await chat.processThinkStream(stream(), token);
    chat.endTurn(token);
  }
  await tick();
  assert.equal(nativeCalls.filter(x => x.command === 'open_external_url').length, 2);
});

test('browser unknown identity and history do not open; scope changes and plugin delivery identities stay separate', async t => {
  const { app, nativeCalls } = fixture(t);
  const { attachments, bubble } = app.controllers;
  await attachments.handleBrowserOpenEvent(openEvent);
  bubble.renderPayload({ tool_events: [openEvent] }, { source: 'restore', turnToken: 1 });
  assert.equal(nativeCalls.filter(x => x.command === 'open_external_url').length, 0);
  await attachments.handleBrowserOpenEvent(openEvent, 'turn:1');
  app.state.characterPackId = 'other-character';
  await attachments.handleBrowserOpenEvent(openEvent, 'turn:1');
  bubble.renderPayload({ tool_events: [openEvent] }, { browserRequestId: 'delivery:a' });
  bubble.renderPayload({ tool_events: [{ ...openEvent }] }, { browserRequestId: 'delivery:a' });
  bubble.renderPayload({ tool_events: [openEvent] }, { browserRequestId: 'delivery:b' });
  await tick();
  assert.equal(nativeCalls.filter(x => x.command === 'open_external_url').length, 4);
});

test('late browser result cannot replace status after changing scope', async t => {
  const pending = deferred();
  const { app, elements } = fixture(t, { invoke: async command => { if (command === 'open_external_url') { await pending.promise; return null; } } });
  const request = app.controllers.attachments.handleBrowserOpenEvent(openEvent, 'turn:1');
  app.state.sessionId = 'new-session';
  elements.status.textContent = 'new session status';
  pending.resolve();
  await request;
  assert.equal(elements.status.textContent, 'new session status');
});

test('plugin followup bridge uses delivery identity across acknowledgement and redelivery', async t => {
  const { app, nativeHandlers, nativeCalls } = fixture(t);
  await app.controllers.plugins.registerPluginAgentEventBridge();
  const deliver = deliveryId => nativeHandlers.get('akane:plugin-agent-event-frame')({ payload: {
    deliveryId, payload: { tool_events: [{ ...openEvent }] }
  } });
  deliver('followup-a');
  await tick();
  deliver('followup-a'); // The frame was acknowledged; a transport replay is still harmless.
  await tick();
  deliver('followup-b');
  await tick();
  assert.equal(nativeCalls.filter(x => x.command === 'open_external_url').length, 2);
});

test('browser recent-history capacity never prevents a new request opening the same URL', async t => {
  const { app, nativeCalls } = fixture(t);
  for (let i = 1; i <= 520; i++) {
    await app.controllers.attachments.handleBrowserOpenEvent(openEvent, `turn:${i}`);
  }
  await app.controllers.attachments.handleBrowserOpenEvent(openEvent, 'turn:520');
  assert.equal(nativeCalls.filter(x => x.command === 'open_external_url').length, 520);
});
